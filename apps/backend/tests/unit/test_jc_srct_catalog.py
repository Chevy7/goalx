"""批 1（srct-identity-repair）：JC↔全赛事目录身份面 v2 测试。

v2 与 v1 桥（test_jc_srct_identity）的本质差（spec §一）：

- universe = day_catalog（raw 日页无 CorpusScope 过滤），联赛覆盖 JC 全部
  121 联赛（v1 只 15 项 scope），JC 联赛名→目录标签经 ``JC_LEAGUE_TO_CATALOG``
  改名词表（瑞超→瑞典超 实证根因；多目标=源T 按洲/半季拆分）；
- 确认条件=双侧直接证据：tier1/2 直链 strict=1；tier3/4 派生链须独立佐证
  （结算比分相符）才 strict=1，否则候选（历史状态保留、严格消费禁入）；
- 变体收获只收双侧全名精确的直链（spec story 7：自动推导出的别名不能
  反过来证明自身——v1 从 tier3 收获再喂 tier4 的循环路径切断）。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest

from goalx_backend import db
from goalx_backend.data import jc_srct_identity as ib
from goalx_backend.data.corpus_store import CorpusStore

# ---------------------------------------------------------------------------
# 脚手架：内存 duckdb 假 day_catalog（单文件数据集无 season 列，v2 装载时
# 从开球派生）+ tmp CorpusStore bronze jc/sp_history + 内存研究库（v8 三表）。


def make_duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE day_catalog (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR, first_day VARCHAR, appearances INTEGER
        )
        """
    )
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
    is_cancel: int = 0,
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
                    "isCancel": is_cancel,
                    "oddsHistory": {
                        "matchId": int(match_id),
                        "homeTeamAllName": home,
                        "homeTeamAbbName": home,
                        "awayTeamAllName": away,
                        "awayTeamAbbName": away,
                        "homeTeamId": home_id,
                        "awayTeamId": away_id,
                        "leagueAbbName": league,
                        "leagueAllName": league,
                        "leagueId": "1",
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
) -> tuple[dict, sqlite3.Connection]:
    rconn = db.connect_research(":memory:")
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con, **kwargs)
    return report, rconn


def v2row(conn: sqlite3.Connection, match_id: str) -> sqlite3.Row:
    got = conn.execute(
        "SELECT * FROM jc_srct_catalog WHERE jc_match_id = ?", (match_id,)
    ).fetchone()
    assert got is not None
    return got


# ---------------------------------------------------------------------------
# 迁移与词表


def test_research_v8_tables_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.migrate_research(conn)
    db.migrate_research(conn)
    names = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "jc_srct_catalog",
        "jc_srct_catalog_variants",
        "jc_srct_catalog_state",
    } <= names


def test_league_catalog_overrides_evidence_backed() -> None:
    """改名词表钉关键实证：瑞超→瑞典超（2623 根因）、日职→日职联（三钉）、
    多目标（墨超=秋/春/附）；女足标签绝不进瑞超映射（story 3 反例）。"""
    assert ib.JC_LEAGUE_TO_CATALOG["瑞超"] == ("瑞典超",)
    assert ib.JC_LEAGUE_TO_CATALOG["日职"] == ("日职联",)
    assert set(ib.JC_LEAGUE_TO_CATALOG["墨超"]) == {"墨西联秋", "墨西联春", "墨西联附"}
    assert "瑞典女超" not in ib.JC_LEAGUE_TO_CATALOG["瑞超"]
    for targets in ib.JC_LEAGUE_TO_CATALOG.values():
        assert targets
        assert all(t for t in targets)


def test_league_targets_passthrough_and_override() -> None:
    assert ib.league_targets("英超") == ("英超",)  # 直名原样
    assert ib.league_targets("瑞超") == ("瑞典超",)


def test_league_vocab_identity_label_guard() -> None:
    """词表自伤探测器常驻（批 1 事故+2026-11-22 澳超/欧协联/欧超杯漏网）：
    显式词条取代 identity 缺省映射（key 自身），key 是源真标签的词条缺
    key 即把源侧平名行挤出联赛门。真标签集=生产面冻结快照（linked 且
    league_jc==league_srct 行数>0 的键，2026-11-22 census）；**新词表批
    落地前须重跑同标签 census 增补快照**（llm-map 词表差法）——快照外
    的键不可判是本测试已知盲区。
    """
    known_source_labels = {
        "亚冠精英",
        "德乙",
        "智利甲",
        "欧协联",
        "欧超杯",
        "比甲",
        "法乙",
        "澳超",
        "英甲",
        "荷乙",
        "荷甲",
        "解放者杯",
    }
    for key, targets in ib.JC_LEAGUE_TO_CATALOG.items():
        if key in known_source_labels:
            assert key in targets, (
                f"词表自伤：{key} 是源真标签但词条缺身份标签 {targets}"
                "（显式条目会取代 identity 缺省映射）"
            )


# ---------------------------------------------------------------------------
# v2 面基线：全联赛进入 + 瑞典超恢复 + 多目标门


def test_v2_links_allsvenskan_after_rename(tmp_path: Path) -> None:
    """批 1 核心修复：瑞超 JC 场经改名词表接上瑞典超目录行（v1 league_absent）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900001",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=4,
        away_goals=1,
    )
    seed_jc(
        store,
        "800001",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
        score="4:1",
    )

    report, rconn = build(store, duck_con)
    row = v2row(rconn, "800001")

    assert row["status"] == "linked"
    assert row["sid"] == "900001"
    assert row["tier"] == "tier1"
    assert row["strict"] == 1
    assert row["league_srct"] == "瑞典超"
    assert report["linked"] >= 1


def test_v2_league_free_unmapped_label_is_unverified(tmp_path: Path) -> None:
    """联赛门零命中、全域双名唯一、比分也相符，但 (竞彩标签, 源T 标签) 对不在
    赛事族登记表（v10 跨标签门）：不落链，ambiguous + cross_label_unverified，
    候选与证据入 meta——女超标签绝不因前缀进瑞超映射，比分相符也不再自证。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900002",
        home="哈马比女足",
        away="马尔默女足",
        kickoff="2026-05-17 19:00:00",
        league="瑞典女超",
    )
    seed_jc(
        store,
        "800002",
        home="哈马比女足",
        away="马尔默女足",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
        score="2:1",
    )

    _, rconn = build(store, duck_con)
    row = v2row(rconn, "800002")
    meta = json.loads(str(row["meta"]))

    assert (row["status"], row["sid"], row["strict"]) == ("ambiguous", None, None)
    assert row["cause"] == ib.CAUSE_CROSS_LABEL_UNVERIFIED
    assert meta["candidates"] == ["900002"]
    assert meta["cross_label"][0]["reason"] == "unregistered"
    assert "league_free" not in meta
    rconn.close()


def test_v2_league_free_with_contradicting_score_is_candidate(tmp_path: Path) -> None:
    """登记表内的 league_free 兜底以登记表+阶段证据作独立佐证（v10），但独立
    赛果与链矛盾（结算比分不符）→ strict=0 候选（spec：跨赛事兜底须验直接或
    独立佐证，矛盾不放行）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2364878",
        home="比利时",
        away="瑞典",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
        home_goals=2,
        away_goals=1,
    )
    seed_jc(  # JC 结算比分 1:2 ≠源T 2:1 → 独立赛果与链矛盾
        store,
        "1021302",
        home="比利时",
        away="瑞典",
        league="欧预赛",
        home_id=1,
        away_id=2,
        dates=["2023-10-16"],
        score="1:2",
    )

    _, rconn = build(store, duck_con)
    row = v2row(rconn, "1021302")
    meta = json.loads(str(row["meta"]))

    assert row["status"] == "linked"
    assert meta.get("league_free") is True
    assert meta.get("league_family") == "qualifier"
    assert (row["score_check"], row["strict"]) == ("mismatch", 0)
    rconn.close()


def test_v2_out_of_scope_league_enters_face(tmp_path: Path) -> None:
    """日职 JC 场进 v2 面（v1 out_of_scope 不进桥）；多目标墨超同样落链。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2701852",
        home="清水鼓动",
        away="鹿岛鹿角",
        kickoff="2025-08-31 17:30:00",
        league="日职联",
        home_goals=1,
        away_goals=1,
    )
    seed_catalog(
        duck_con,
        "900003",
        home="蓝十字",
        away="老虎大学",
        kickoff="2025-08-20 09:00:00",
        league="墨西联秋",
    )
    seed_jc(
        store,
        "2033323",
        home="清水鼓动",
        away="鹿岛鹿角",
        league="日职",
        home_id=11,
        away_id=12,
        dates=["2025-08-31"],
        score="1:1",
    )
    seed_jc(
        store,
        "800003",
        home="蓝十字",
        away="老虎大学",
        league="墨超",
        home_id=13,
        away_id=14,
        dates=["2025-08-20"],
        score="2:1",
    )

    report, rconn = build(store, duck_con)
    jrow = v2row(rconn, "2033323")
    mrow = v2row(rconn, "800003")

    assert report["jc_rows"]["out_of_scope"] == 0  # v2 全联赛进面
    assert jrow["sid"] == "2701852"  # 审计钉的日职三钉之一
    assert mrow["sid"] == "900003"
    assert jrow["strict"] == 1


# ---------------------------------------------------------------------------
# strict 旗：派生链须独立佐证


def test_v2_tier3_strict_requires_score_agreement(tmp_path: Path) -> None:
    """tier3 单侧推导：比分相符（独立佐证）→ strict=1；缺佐证 → strict=0
    （历史状态保留、严格消费禁入——spec「严格使用资格要重验」）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900010",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(  # 比分相符 → 独立佐证在
        store,
        "800010",
        home="埃尔夫斯堡",
        away="尤尔加登",
        league="瑞超",
        home_id=21,
        away_id=22,
        dates=["2026-04-18"],
        score="2:0",
    )
    seed_catalog(
        duck_con,
        "900011",
        home="索尔纳",
        away="米亚尔比",
        kickoff="2026-04-19 21:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(  # JC 结算比分 0:0 ≠源T 1:1 → 无佐证（mismatch 同样不佐证）
        store,
        "800011",
        home="索尔纳",
        away="哈尔姆斯塔德",
        league="瑞超",
        home_id=23,
        away_id=24,
        dates=["2026-04-19"],
        score="0:0",
    )

    _, rconn = build(store, duck_con)
    r10 = v2row(rconn, "800010")
    r11 = v2row(rconn, "800011")

    assert r10["tier"] == "tier3"
    assert r10["strict"] == 1
    assert r11["tier"] == "tier3"
    assert r11["strict"] == 0


def test_score_check_orientation_decided_by_team_identity(tmp_path: Path) -> None:
    """续修批 2：主客方向由球队身份判定，比分只核对该方向——

    - 真换向（JC 售向与源T 互倒，人工强制链）换向比分自洽 → ok+旗；
    - 同向身份 × 反向比分 = 分歧（mismatch+score_reversed，复核来源），
      不再用比分反推换向；
    - 双向均不合 → 真分歧（不带旗）；
    - 身份对不上方向（强制链名字无变体关系）→ orientation_unknown，
      从依赖方向的模型输入中隔离。
    """
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900701",
        home="甲队",
        away="乙队",
        kickoff="2026-04-18 21:00:00",
        league="英超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(  # 同向售向，记 0:2（体彩镜像发布的源侧错误形态）
        store,
        "800701",
        home="甲队",
        away="乙队",
        league="英超",
        home_id=71,
        away_id=72,
        dates=["2026-04-18"],
        score="0:2",
    )
    seed_jc(  # 售向互倒（乙队主）记 0:2 = 源 2:0 换向自洽——v9 起反向探针自动成链
        # （下方另叠人工强制链，行形态走人工口径，终态同为 ok+旗）
        store,
        "800703",
        home="乙队",
        away="甲队",
        league="英超",
        home_id=72,
        away_id=71,
        dates=["2026-04-18"],
        score="0:2",
    )
    seed_catalog(
        duck_con,
        "900702",
        home="丙队",
        away="丁队",
        kickoff="2026-04-18 21:00:00",
        league="英超",
        home_goals=3,
        away_goals=0,
    )
    seed_jc(  # JC 1:0 与源 3:0 双向均不合 → 真分歧
        store,
        "800702",
        home="丙队",
        away="丁队",
        league="英超",
        home_id=73,
        away_id=74,
        dates=["2026-04-18"],
        score="1:0",
    )
    seed_jc(  # 名字与源T 对不上（无变体关系）：方向无法判定
        store,
        "800704",
        home="戊队",
        away="己队",
        league="英超",
        home_id=75,
        away_id=76,
        dates=["2026-04-18"],
        score="1:3",
    )
    rconn = db.connect_research(":memory:")
    for subject, sid in (("800703", "900701"), ("800704", "900702")):
        ib.record_adjudication(
            rconn,
            subject=subject,
            kind="catalog_link",
            decision="force_link",
            sid=sid,
            reason="对阵+日期窗+结算比分唯一命中",
            evidence_ref="day_catalog",
            decided_by="chevy",
            decided_at="2026-11-22T01:23:00+00:00",
        )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)

    diverged = v2row(rconn, "800701")  # 同向身份 × 反向比分
    assert diverged["score_check"] == "mismatch"
    assert "orientation_swap" not in json.loads(str(diverged["meta"]))
    assert json.loads(str(diverged["meta"]))["score_reversed"] is True
    swapped = v2row(rconn, "800703")  # 真换向
    assert swapped["score_check"] == "ok"
    assert json.loads(str(swapped["meta"]))["orientation_swap"] is True
    true_conflict = v2row(rconn, "800702")
    assert true_conflict["score_check"] == "mismatch"
    assert "orientation_swap" not in json.loads(str(true_conflict["meta"]))
    unknown = v2row(rconn, "800704")  # 换向比分自洽但身份对不上方向
    assert unknown["score_check"] == "mismatch"
    assert json.loads(str(unknown["meta"]))["orientation_unknown"] is True
    rconn.close()


def test_v2_tier4_replay_strict_requires_corroboration(tmp_path: Path) -> None:
    """story 7 防线=strict 闸而非收获闸：tier3 学的变体对可以喂 tier4 回放
    （链接保留、历史状态不缩水），但循环证据未经结算比分独立佐证永不进
    严格消费。场 B 比分相符→strict=1；场 C 比分缺→strict=0 候选。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 场 A：JC 客名「尤尔加登」≠源T「哥德堡盖斯」，主队锚推导 → tier3
    seed_catalog(
        duck_con,
        "900020",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "800020",
        home="埃尔夫斯堡",
        away="尤尔加登",
        league="瑞超",
        home_id=31,
        away_id=32,
        dates=["2026-04-18"],
        score="2:0",
    )
    # 场 B：同 away_team_id=32，同窗同主队诱饵逼死 tier3——变体回放是唯一
    # 路径；比分 0:3 相符 → 独立佐证在
    seed_catalog(
        duck_con,
        "900021",
        home="北雪平",
        away="哥德堡盖斯",
        kickoff="2026-05-02 21:00:00",
        league="瑞典超",
        home_goals=0,
        away_goals=3,
    )
    seed_catalog(
        duck_con,
        "900022",
        home="北雪平",
        away="瓦尔贝里",
        kickoff="2026-05-03 20:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800021",
        home="北雪平",
        away="尤尔加登",
        league="瑞超",
        home_id=33,
        away_id=32,
        dates=["2026-05-02"],
        score="0:3",
    )
    # 场 C：同构回放但 JC 结算比分与源T 不符 → 无佐证
    seed_catalog(
        duck_con,
        "900023",
        home="哈马比",
        away="哥德堡盖斯",
        kickoff="2026-05-09 21:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=1,
    )
    seed_catalog(
        duck_con,
        "900024",
        home="哈马比",
        away="米亚尔比",
        kickoff="2026-05-10 21:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800023",
        home="哈马比",
        away="尤尔加登",
        league="瑞超",
        home_id=34,
        away_id=32,
        dates=["2026-05-09"],
        score="0:0",
    )

    report, rconn = build(store, duck_con)
    rb = v2row(rconn, "800021")
    rc = v2row(rconn, "800023")

    assert v2row(rconn, "800020")["tier"] == "tier3"
    assert rb["tier"] == "tier4"  # 变体回放链保留（v1 同构）
    assert rb["strict"] == 1  # 比分相符=独立佐证
    assert rc["tier"] == "tier4"
    assert rc["strict"] == 0  # 无佐证=候选，严格消费禁入
    assert report["variants"] >= 1  # tier3 收获的变体对入词典件（审计面）


def test_v2_direct_link_variants_empty_structural(tmp_path: Path) -> None:
    """直链（tier1）双侧全名精确=名字全等，结构上无可收获变体——v2 词典件
    只有未来放开新证据来源才可能非零，本测试钉住当前结构事实。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900030",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800030",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        league="瑞超",
        home_id=41,
        away_id=42,
        dates=["2026-04-18"],
        score="2:0",
    )
    report, rconn = build(store, duck_con)

    assert report["variants"] == 0
    assert v2row(rconn, "800030")["tier"] == "tier1"


# ---------------------------------------------------------------------------
# 增量与账


def test_v2_noop_on_same_inputs(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900040",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800040",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    rconn = db.connect_research(":memory:")
    first = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T00:00:00+00:00"
    )
    second = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T01:00:00+00:00"
    )

    assert first["mode"] == "build"
    assert second["mode"] == "noop"
    assert second["linked"] == first["linked"]


@pytest.mark.parametrize("force", [False, True])
def test_v2_universe_empty_keeps_old_face(
    tmp_path: Path, research_dump, force: bool
) -> None:
    """票 09：day_catalog 读得出但为空 + 旧面非空 → degraded 零动作不清面
    （与 Bronze 护栏对称——空 universe 的全量重建会把真面整体刷成
    league_absent 挂因）；``force`` 不越过护栏（期末复算走 force=True）。"""
    store, duck_con = _seed_one_match(tmp_path)
    rconn = db.connect_research(":memory:")
    ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T00:00:00+00:00"
    )
    assert v2row(rconn, "800001")["sid"] == "900001"
    before = research_dump(rconn)
    # 桥在、视图在，日页目录却读成空（桥指向空库 / 目录数据集刚被清）
    duck_con.execute("DELETE FROM day_catalog")
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00", force=force
    )
    assert rerun == {
        "face_version": ib.FACE_VERSION_V2,
        "mode": "degraded",
        "degraded": ib.DEGRADED_UNIVERSE_EMPTY,
        "built_at": "2026-11-22T00:00:00+00:00",
    }
    assert research_dump(rconn) == before  # 面原样保留，水位行也没动


def test_v2_universe_empty_first_run_still_builds(tmp_path: Path) -> None:
    """对照：首跑（旧面空）遇全集读空照常建面、不降级（与 Bronze 护栏的首跑
    语义一致）——面如实体现为逐场 league_absent 挂因。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()  # 桥在，目录为空
    seed_jc(
        store,
        "800070",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    report, rconn = build(store, duck_con, now="2026-11-21T00:00:00+00:00")
    assert report["mode"] == "build"
    assert "degraded" not in report
    row = v2row(rconn, "800070")
    assert (row["status"], row["cause"], row["sid"]) == (
        "miss",
        ib.CAUSE_LEAGUE_ABSENT,
        None,
    )
    assert (report["universe_rows"], report["universe_scoped_rows"]) == (0, 0)


@pytest.mark.parametrize(
    ("shape", "reason"),
    [
        ("universe_empty", ib.DEGRADED_UNIVERSE_EMPTY),
        ("bronze_missing", ib.DEGRADED_BRONZE_MISSING),
        ("jc_face_empty", ib.DEGRADED_JC_FACE_EMPTY),
    ],
)
def test_v2_first_run_rechecks_the_empty_old_face_under_the_write_lock(
    tmp_path: Path, interleaved_materialize, zero_jc_bronze, shape: str, reason: str
) -> None:
    """三轴审查 C（v2 同构，交错见 test_jc_srct_identity 的 v1 版）：已提交旧面为空、
    A 的非空面未提交时，B 拿空输入走首跑分支——修前等 A 提交后拿到写锁，DELETE
    后重建，A 刚建好的真面被清、B 返回 mode: build；修后写事务内复查到旧面已非空
    即回滚、按 degraded 返回。三道护栏的读空形态各验一遍。"""
    t_a, t_b = "2026-11-21T00:00:00+00:00", "2026-11-21T00:30:00+00:00"
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900001",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=4,
        away_goals=1,
    )
    store = CorpusStore(tmp_path / "a")  # A 的输入：主场 + 目录，都健康
    store.ensure_tree()
    seed_jc(
        store,
        "800001",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
        score="4:1",
    )
    duck_b, store_b = duck_con, store
    if shape == "universe_empty":
        duck_b = make_duck()  # 桥在、视图在，目录却读成空
    elif shape == "bronze_missing":
        store_b = CorpusStore(tmp_path / "b-no-bronze")  # Bronze 文件缺席
    else:  # jc_face_empty：Bronze 在位却读成空面
        store_b = CorpusStore(tmp_path / "b-empty-bronze")
        store_b.ensure_tree()
        zero_jc_bronze(store_b)
    conn_a = db.connect_research(tmp_path / "research.db")
    conn_b = db.connect_research(tmp_path / "research.db")
    try:
        conn_a.execute("BEGIN IMMEDIATE")  # A 先拿到写锁
        built = ib.materialize_jc_srct_catalog(conn_a, store, duck_con, now=t_a)
        assert (built["mode"], v2row(conn_a, "800001")["sid"]) == ("build", "900001")
        # 前提：非空面只在 A 的事务里——B 读到的仍是已提交的空面
        assert conn_b.execute("SELECT count(*) FROM jc_srct_catalog").fetchone()[0] == 0

        report = interleaved_materialize(
            ib.materialize_jc_srct_catalog,
            conn_a,
            conn_b,
            (store_b, duck_b),
            {"now": t_b},
        )

        assert report == {
            "face_version": ib.FACE_VERSION_V2,
            "mode": "degraded",
            "degraded": reason,
            "built_at": t_b,
        }
        # A 刚建好的真面原样在；B 零写入（回滚前连 DELETE 都没执行），水位行没动
        assert [
            (mid, got[0], got[1]) for mid, got in ib.catalog_rows(conn_a).items()
        ] == [("800001", "900001", "linked")]
        assert conn_b.total_changes == 0
        state = conn_a.execute(
            "SELECT last_run_at, last_build_at FROM jc_srct_catalog_state WHERE id = 1"
        ).fetchone()
        assert (state["last_run_at"], state["last_build_at"]) == (t_a, t_a)
    finally:
        conn_a.close()
        conn_b.close()


def test_v2_healthy_rebuild_never_consults_the_old_face(
    tmp_path: Path, face_has_rows_spy
) -> None:
    """对照：输入健康时护栏与首跑复查都不发生——「旧面是否为空」零次查询，更不
    多出写入。"""
    store, duck_con, rconn = _built_v2_face(tmp_path)
    calls = face_has_rows_spy()

    report = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00", force=True
    )

    assert report["mode"] == "build"
    assert calls == []


def test_v2_first_run_on_an_empty_input_consults_the_old_face_twice(
    tmp_path: Path, face_has_rows_spy
) -> None:
    """对照：首跑（旧面空）遇目录读空——事务外判空一次、拿到写锁后复查一次，
    旧面仍为空才照常建面。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()  # 桥在，目录为空
    seed_jc(
        store,
        "800070",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    rconn = db.connect_research(":memory:")
    calls = face_has_rows_spy()

    report = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T00:00:00+00:00"
    )

    assert report["mode"] == "build"
    assert calls == ["jc_srct_catalog"] * 2


def test_v2_universe_without_hits_still_rebuilds(tmp_path: Path) -> None:
    """对照：护栏只认「读空」——全集非空时（哪怕本场零命中）照常全量重建、
    不降级，旧行按新输入如实改写。"""
    store, duck_con = _seed_one_match(tmp_path)
    rconn = db.connect_research(":memory:")
    ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T00:00:00+00:00"
    )
    assert v2row(rconn, "800001")["sid"] == "900001"
    # 目录换血：本场不在了，只剩一场无关比赛（非空）
    duck_con.execute("DELETE FROM day_catalog")
    seed_catalog(
        duck_con,
        "900099",
        home="北雪平",
        away="佐加顿斯",
        kickoff="2026-06-18 18:00:00",
        league="瑞典超",
    )
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00"
    )
    assert rerun["mode"] == "build"
    assert "degraded" not in rerun
    row = v2row(rconn, "800001")
    assert (row["status"], row["sid"], row["cause"]) == (
        "miss",
        None,
        ib.CAUSE_LEAGUE_DAY_EMPTY,
    )


def test_v2_empty_scoped_universe_is_not_a_read_empty(tmp_path: Path) -> None:
    """对照（票 09 判断）：词表层 ``scoped_universe`` 按目标联赛切出空集
    **不算读空**——全集非空时 league_free 链照样走全量层解析，旧面非空也
    照常重建、不降级。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 源T 标签「欧洲杯」不在 JC 欧预赛的目标标签里 → 词表层为空（登记表内的
    # 对，v10 跨标签门放行——走全量层的 league_free 兜底）
    seed_catalog(
        duck_con,
        "2364877",
        home="比利时",
        away="瑞典",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
    )
    seed_jc(
        store,
        "1021301",
        home="比利时",
        away="瑞典",
        league="欧预赛",
        home_id=1,
        away_id=2,
        dates=["2023-10-16"],
        score="2:1",
    )
    report, rconn = build(store, duck_con, now="2026-11-21T00:00:00+00:00")
    assert (report["universe_rows"], report["universe_scoped_rows"]) == (1, 0)
    assert v2row(rconn, "1021301")["status"] == "linked"
    # 旧面非空 + 词表层仍空 → 全量重建照常（built_at 翻新=真重建，不是 noop）
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00", force=True
    )
    assert rerun["mode"] == "build"
    assert "degraded" not in rerun
    row = v2row(rconn, "1021301")
    assert row["built_at"] == "2026-11-22T00:00:00+00:00"
    assert row["status"] == "linked"
    assert json.loads(str(row["meta"]))["league_free"] is True


# ---------------------------------------------------------------------------
# 票 10：Bronze 在位却读成空面（第三道对称护栏）


#: Bronze 在位却读成空面的两种形态
_EMPTY_FACE_SHAPES = ["zero_bytes", "all_skipped"]


def _make_bronze_read_empty(
    zero_jc_bronze, store: CorpusStore, empty_shape: str
) -> None:
    """把在位的 Bronze 弄成「读成空面」：``zero_bytes``=截成 0 字节（读出零行）；
    ``all_skipped``=截断后只剩不可入面的行（无 oddsHistory；Bronze 有行，v2 面
    仍为空）。"""
    zero_jc_bronze(store)
    if empty_shape == "all_skipped":
        store.append_bronze(
            "jc", "sp_history", [_bronze_row("800009", None, dates=None)]
        )


def _built_v2_face(
    tmp_path: Path,
) -> tuple[CorpusStore, duckdb.DuckDBPyConnection, sqlite3.Connection]:
    """一条真链的旧面（800001 哈马比 vs 马尔默 ↔ 900001）：票 10 护栏测试的共同起点。"""
    store, duck_con = _seed_one_match(tmp_path)
    rconn = db.connect_research(":memory:")
    ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-21T00:00:00+00:00"
    )
    assert v2row(rconn, "800001")["sid"] == "900001"
    return store, duck_con, rconn


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("empty_shape", _EMPTY_FACE_SHAPES)
def test_v2_bronze_empty_face_keeps_old_face(
    tmp_path: Path, research_dump, zero_jc_bronze, force: bool, empty_shape: str
) -> None:
    """票 10：Bronze 文件在位却读成空面 + 旧面非空 → degraded 零动作不清面。

    既有 Bronze 护栏只认锚空串（文件缺席）；0 字节文件的锚 "0:mtime" 是非空
    串，护栏不触发，照常重建会把旧面清成零行、mode 仍是 build。``force`` 不
    越过护栏。「面空」看**读出的面**：Bronze 有行但全不可入面同样算（这种
    重建一样把旧面清成零行）。"""
    store, duck_con, rconn = _built_v2_face(tmp_path)
    before = research_dump(rconn)
    _make_bronze_read_empty(zero_jc_bronze, store, empty_shape)
    assert store.bronze_anchor("jc", "sp_history")  # 锚非空串：既有 Bronze 护栏不触发
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00", force=force
    )
    assert rerun == {
        "face_version": ib.FACE_VERSION_V2,
        "mode": "degraded",
        "degraded": ib.DEGRADED_JC_FACE_EMPTY,
        "built_at": "2026-11-22T00:00:00+00:00",
    }
    assert research_dump(rconn) == before  # 面原样保留，水位行也没动


@pytest.mark.parametrize("empty_shape", _EMPTY_FACE_SHAPES)
def test_v2_bronze_empty_face_first_run_still_builds(
    tmp_path: Path, zero_jc_bronze, empty_shape: str
) -> None:
    """对照：首跑（旧面空）遇 Bronze 读成空面照常建空面、不降级（与另两道
    护栏的首跑语义一致）——面如实为零行，报告按实计入 Bronze 行数。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    _make_bronze_read_empty(zero_jc_bronze, store, empty_shape)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900001",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
    )
    report, rconn = build(store, duck_con, now="2026-11-21T00:00:00+00:00")
    assert report["mode"] == "build"
    assert "degraded" not in report
    assert ib.catalog_rows(rconn) == {}
    bronze_rows = 1 if empty_shape == "all_skipped" else 0
    assert report["jc_rows"] == {
        "bronze_matches": bronze_rows,
        "in_face": 0,
        "out_of_scope": 0,
        "skipped": bronze_rows,
        "uniform_settled": 0,
    }


def test_v2_bronze_nonempty_face_still_rebuilds(tmp_path: Path, zero_jc_bronze) -> None:
    """对照：护栏只认「面空」——Bronze 在位且读出的面非空时，旧面非空也照常
    全量重建、不降级，旧行按新输入如实改写。"""
    store, duck_con, rconn = _built_v2_face(tmp_path)
    # Bronze 换血：旧场不在了，只剩一场新的（面非空）
    seed_catalog(
        duck_con,
        "900099",
        home="北雪平",
        away="佐加顿斯",
        kickoff="2026-06-18 18:00:00",
        league="瑞典超",
    )
    zero_jc_bronze(store)
    seed_jc(
        store,
        "800099",
        home="北雪平",
        away="佐加顿斯",
        league="瑞超",
        home_id=3,
        away_id=4,
        dates=["2026-06-18"],
    )
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00"
    )
    assert rerun["mode"] == "build"
    assert "degraded" not in rerun
    got = v2row(rconn, "800099")
    assert ib.catalog_rows(rconn).keys() == {"800099"}  # 旧行如实让位
    assert (got["sid"], got["built_at"]) == (
        "900099",
        "2026-11-22T00:00:00+00:00",  # 真重建，不是 noop
    )


def test_v2_bronze_empty_face_recovers_when_bronze_returns(
    tmp_path: Path, research_dump, zero_jc_bronze
) -> None:
    """护栏不冻结：空读被拦后库没动，Bronze 恢复可入面的行，下一拍照常重建
    （不是 noop，也不是继续降级）。"""
    store, duck_con, rconn = _built_v2_face(tmp_path)
    before = research_dump(rconn)
    seed_catalog(
        duck_con,
        "900099",
        home="北雪平",
        away="佐加顿斯",
        kickoff="2026-06-18 18:00:00",
        league="瑞典超",
    )
    zero_jc_bronze(store)
    blocked = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00"
    )
    assert blocked["mode"] == "degraded"
    assert research_dump(rconn) == before
    seed_jc(
        store,
        "800099",
        home="北雪平",
        away="佐加顿斯",
        league="瑞超",
        home_id=3,
        away_id=4,
        dates=["2026-06-18"],
    )
    recovered = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-23T00:00:00+00:00"
    )
    assert recovered["mode"] == "build"
    assert "degraded" not in recovered
    got = v2row(rconn, "800099")
    assert ib.catalog_rows(rconn).keys() == {"800099"}
    assert (got["sid"], got["built_at"]) == (
        "900099",
        "2026-11-23T00:00:00+00:00",
    )


@pytest.mark.parametrize(
    ("bronze_state", "reason"),
    [
        ("missing", ib.DEGRADED_BRONZE_MISSING),
        ("zero_bytes", ib.DEGRADED_JC_FACE_EMPTY),
    ],
)
def test_v2_guard_reason_priority(
    tmp_path: Path, research_dump, zero_jc_bronze, bronze_state: str, reason: str
) -> None:
    """三道护栏同时成立时只报最靠前的那条原因（与 docstring 一致）：Bronze 锚
    → JC 面内容 → 全集——v2 的 Bronze 与目录都先读完再判，三道护栏同处一处、
    按此序排。"""
    store, duck_con, rconn = _built_v2_face(tmp_path)
    before = research_dump(rconn)
    if bronze_state == "missing":
        store.bronze_path("jc", "sp_history").unlink()
    else:
        zero_jc_bronze(store)
    duck_con.execute("DELETE FROM day_catalog")  # 目录也读空
    rerun = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-11-22T00:00:00+00:00"
    )
    assert rerun == {
        "face_version": ib.FACE_VERSION_V2,
        "mode": "degraded",
        "degraded": reason,
        "built_at": "2026-11-22T00:00:00+00:00",
    }
    assert research_dump(rconn) == before


def test_v2_kickoffless_catalog_row_counts_league_present(tmp_path: Path) -> None:
    """目录开球缺行进 universe（sid/联赛仍在）：该联赛 miss 挂 league_day_empty
    而非 league_absent（v1 fixture_universe 整行丢弃会误挂 absent）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900050",
        home="浦和红钻",
        away="大阪樱花",
        kickoff="2025-09-14 18:00:00",
        league="日职联",
    )
    duck_con.execute(
        "UPDATE day_catalog SET kickoff = NULL, day = '2025-09-13' WHERE sid = '900050'"
    )
    seed_jc(
        store,
        "800050",
        home="名古屋鲸八",
        away="东京FC",
        league="日职",
        home_id=51,
        away_id=52,
        dates=["2025-09-14"],
    )

    _, rconn = build(store, duck_con)
    row = v2row(rconn, "800050")

    assert row["status"] == "miss"
    assert row["cause"] == ib.CAUSE_LEAGUE_DAY_EMPTY


# ---------------------------------------------------------------------------
# 对平报告：基线 diff / 瑞典超交集 / 2025-08 窗 / 日职三钉 / 旧组交叉账


def _seed_v2_face_row(
    rconn: sqlite3.Connection,
    match_id: str,
    *,
    sid: str | None,
    league_jc: str,
    last_change: str,
    status: str,
    cause: str | None = None,
    tier: str | None = None,
    score_check: str | None = None,
    strict: int | None = None,
    season: str = "2025-26",
) -> None:
    rconn.execute(
        """
        INSERT INTO jc_srct_catalog (
            jc_match_id, sid, league_jc, league_srct, season, home_jc, away_jc,
            home_srct, away_srct, last_change_date, kickoff_date, method, tier,
            status, cause, score_check, strict, meta, built_at)
        VALUES (?, ?, ?, ?, ?, '甲', '乙', '甲', '乙', ?, NULL, 'm',
                ?, ?, ?, ?, ?, '{}', 't')
        """,
        (
            match_id,
            sid,
            league_jc,
            league_jc,
            season,
            last_change,
            tier,
            status,
            cause,
            score_check,
            strict,
        ),
    )
    rconn.commit()


def _baseline(*row: object) -> list[object]:
    return list(row)


def test_reconcile_report_diff_categories() -> None:
    rconn = db.connect_research(":memory:")
    _seed_v2_face_row(
        rconn,
        "1",
        sid="100",
        league_jc="瑞超",
        last_change="2026-05-01",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "2",
        sid="200",
        league_jc="瑞超",
        last_change="2026-05-02",
        status="miss",
        cause="league_day_empty",
    )  # 撤回：基线 linked
    _seed_v2_face_row(
        rconn,
        "3",
        sid="300",
        league_jc="瑞超",
        last_change="2026-05-03",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )  # sid 漂移
    _seed_v2_face_row(
        rconn,
        "4",
        sid="400",
        league_jc="瑞超",
        last_change="2026-05-04",
        status="miss",
        cause="name_unresolved",
    )  # 理由变化
    _seed_v2_face_row(
        rconn,
        "5",
        sid="500",
        league_jc="日职",
        last_change="2025-08-31",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )  # 新增
    baseline = [
        _baseline("1", True, "100", "linked", "tier1", "ok", None),
        _baseline("2", True, "200", "linked", "tier1", "ok", None),
        _baseline("3", True, "299", "linked", "tier1", "ok", None),
        _baseline("4", True, None, "miss", None, None, "name_unresolved"),
        _baseline(
            "6", True, "600", "linked", "tier1", "ok", None
        ),  # face 缺席（bronze 收缩防御）
    ]

    report = ib.catalog_reconcile_report(rconn, baseline_rows=baseline)

    assert report["totals"] == {
        "baseline_ids": 5,
        "face_ids": 5,
        "new_since_baseline": 1,
        "gone_from_face": 1,
    }
    assert report["old_vs_new"]["newly_confirmed"] == 0
    withdrawn = report["old_vs_new"]["withdrawn"]
    assert [w["jc_match_id"] for w in withdrawn] == ["2"]
    assert withdrawn[0]["old_sid"] == "200"
    changed = report["old_vs_new"]["sid_changed"]
    assert [c["jc_match_id"] for c in changed] == ["3"]
    assert changed[0] == {
        "jc_match_id": "3",
        "old_sid": "299",
        "new_sid": "300",
        "old_tier": "tier1",
        "new_tier": "tier1",
    }
    assert report["old_vs_new"]["reason_changed"] == 0  # 4 号 miss→miss 同因
    assert report["old_vs_new"]["unchanged_linked"] == 1


def test_reconcile_report_sweden_and_pins() -> None:
    rconn = db.connect_research(":memory:")
    _seed_v2_face_row(
        rconn,
        "2033323",
        sid="2701852",
        league_jc="日职",
        last_change="2025-08-31",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "2033324",
        sid="2701847",
        league_jc="日职",
        last_change="2025-08-31",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "2033325",
        sid="9999999",
        league_jc="日职",
        last_change="2025-08-31",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )  # 第三钉 sid 不符→报告亮出
    _seed_v2_face_row(
        rconn,
        "10",
        sid="700",
        league_jc="瑞超",
        last_change="2026-05-05",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "11",
        sid="701",
        league_jc="瑞超",
        last_change="2026-05-06",
        status="miss",
        cause="league_day_empty",
    )

    report = ib.catalog_reconcile_report(rconn, baseline_rows=[])

    sweden = report["sweden"]
    assert sweden["jc_ids"] == 2
    assert sweden["linked"] == 1
    assert sweden["distinct_sids"] == 1
    assert sweden["remaining_causes"] == {"league_day_empty": 1}
    pins = report["jleague_pins"]
    assert pins["2033323"]["matches_expected"] is True
    assert pins["2033324"]["matches_expected"] is True
    assert pins["2033325"]["matches_expected"] is False
    assert pins["2033325"]["sid"] == "9999999"


def test_reconcile_report_aug2025_window_reproduction() -> None:
    """2025-08 圈外 124 复现口径：v1 scope 外联赛 + 变价月 2025-08；核心数
    = 双名唯一（tier1/2）且比分相符。"""
    rconn = db.connect_research(":memory:")
    _seed_v2_face_row(
        rconn,
        "21",
        sid="800",
        league_jc="日职",
        last_change="2025-08-02",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )  # 计入 65 口径
    _seed_v2_face_row(
        rconn,
        "22",
        sid="801",
        league_jc="美职",
        last_change="2025-08-03",
        status="linked",
        tier="tier1",
        score_check="mismatch",
        strict=1,
    )  # 双名唯一但比分冲突
    _seed_v2_face_row(
        rconn,
        "23",
        sid="802",
        league_jc="日乙",
        last_change="2025-08-04",
        status="linked",
        tier="tier3",
        score_check="ok",
        strict=1,
    )  # 推导≠审计 65 口径（单列）
    _seed_v2_face_row(
        rconn,
        "24",
        sid=None,
        league_jc="巴甲",
        last_change="2025-08-05",
        status="miss",
        cause="name_unresolved",
    )  # 继续查证
    _seed_v2_face_row(
        rconn,
        "25",
        sid="804",
        league_jc="英超",
        last_change="2025-08-06",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )  # v1 圈内 → 不进窗口分母

    report = ib.catalog_reconcile_report(rconn, baseline_rows=[])

    aug = report["aug2025"]
    assert aug["total"] == 4
    assert aug["both_name_unique_score_ok"] == 1
    assert aug["both_name_unique_score_mismatch"] == 1
    assert aug["derived_not_in_audit_scope"] == 1
    assert aug["not_linked"] == 1


def test_reconcile_report_old_groups_crosstab() -> None:
    rconn = db.connect_research(":memory:")
    # 旧组样例各一：圈内未进桥 34 / league_absent 2053 / day_empty 314 /
    # name_unresolved 338 / linked_mismatch 88 / linked_ok
    _seed_v2_face_row(
        rconn,
        "31",
        sid=None,
        league_jc="英超",
        last_change="2026-05-01",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "32",
        sid=None,
        league_jc="瑞超",
        last_change="2026-05-02",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "33",
        sid=None,
        league_jc="英超",
        last_change="2026-05-03",
        status="miss",
        cause="league_day_empty",
    )
    _seed_v2_face_row(
        rconn,
        "34",
        sid=None,
        league_jc="英超",
        last_change="2026-05-04",
        status="miss",
        cause="name_unresolved",
    )
    _seed_v2_face_row(
        rconn,
        "35",
        sid="810",
        league_jc="英超",
        last_change="2026-05-05",
        status="linked",
        tier="tier1",
        score_check="mismatch",
        strict=1,
    )
    _seed_v2_face_row(
        rconn,
        "36",
        sid="811",
        league_jc="英超",
        last_change="2026-05-06",
        status="linked",
        tier="tier1",
        score_check="ok",
        strict=1,
    )
    baseline = [
        _baseline("31", True, None, None, None, None, None),  # 无桥行+圈内
        _baseline("32", True, None, "miss", None, None, "league_absent"),
        _baseline("33", True, None, "miss", None, None, "league_day_empty"),
        _baseline("34", True, None, "miss", None, None, "name_unresolved"),
        _baseline("35", True, "810", "linked", "tier1", "mismatch", None),
        _baseline("36", True, "811", "linked", "tier1", "ok", None),
    ]

    report = ib.catalog_reconcile_report(rconn, baseline_rows=baseline)

    groups = report["old_groups"]
    assert groups["not_in_bridge_in_scope"]["count"] == 1
    assert groups["not_in_bridge_in_scope"]["new_linked"] == 1
    assert groups["league_absent_2053"]["count"] == 1
    assert groups["league_absent_2053"]["new_linked"] == 1
    assert groups["league_day_empty_314"]["count"] == 1
    assert groups["league_day_empty_314"]["new_miss"] == 1
    assert groups["name_unresolved_338"]["count"] == 1
    assert groups["linked_score_mismatch_88"]["count"] == 1
    assert groups["linked_score_mismatch_88"]["new_linked"] == 1
    assert groups["linked_ok"]["count"] == 1


def test_run_face_consistency_via_mapping(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """运行面前向链 × v2 面共享样本一致性（spec「旧链与新规则」验收面）。
    ADR-0008：match_codes/source_match_links SQL 归 mapping，v2 面经读口。"""
    from goalx_backend.data import mapping

    conn = db
    conn.execute(
        "INSERT INTO competitions (id, name, created_at) VALUES (1, '英超', 't')"
    )
    conn.execute(
        "INSERT INTO teams (id, canonical_name, created_at)"
        " VALUES (1, '甲', 't'), (2, '乙', 't')"
    )
    conn.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id) VALUES (1, 1, '2026-05-01T19:45:00+00:00', 1, 2),"
        " (2, 1, '2026-05-02T19:45:00+00:00', 1, 2)"
    )
    conn.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code,"
        " source_match_id) VALUES (1, 'jingcai', '2026-05-01', '001', '91'),"
        " (2, 'jingcai', '2026-05-02', '002', '92')"
    )
    conn.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES"
        " (1, 'srct', '777', 'primary_key', 'linked', 't', 't'),"
        " (2, 'srct', '888', 'primary_key', 'linked', 't', 't')"
    )
    conn.commit()

    result = mapping.jc_identity_consistency(conn, {"91": "777", "92": "999"})

    assert result["shared"] == 2
    assert result["agree"] == 1
    assert result["conflicts"] == [
        {"jc_match_id": "92", "run_sid": "888", "catalog_sid": "999"}
    ]


def test_v2_fingerprint_uses_pre_read_anchor(tmp_path: Path) -> None:
    """correctness F3：指纹锚须在 bronze 读取**之前**取——读取途中追加时，
    存档锚=旧值→下一轮锚不匹配→重建（宁可多建，不 noop 陈旧面）。"""
    import sqlite3 as _sql

    from goalx_backend.data.corpus_store import CorpusStore as Store

    store = Store(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900060",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800060",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    calls: list[str] = []
    original_read = store.iter_bronze_lines

    def tracking_read(provider: str, dataset: str) -> object:
        calls.append("read")
        return original_read(provider, dataset)

    original_anchor = store.bronze_anchor

    def tracking_anchor(provider: str, dataset: str) -> str:
        calls.append("anchor")
        return original_anchor(provider, dataset)

    store.iter_bronze_lines = tracking_read  # type: ignore[method-assign]
    store.bronze_anchor = tracking_anchor  # type: ignore[method-assign]

    rconn = db.connect_research(":memory:")
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)

    # 锚的首现必须早于 bronze 读的首现（读后取会存未消费的追加→陈旧 noop）
    assert calls.index("anchor") < calls.index("read")
    del _sql


# ---------------------------------------------------------------------------
# 批 5：人工裁决通道（append-only 裁决账 → catalog_link 覆写消费）


def _seed_one_match(tmp_path: Path) -> tuple[CorpusStore, duckdb.DuckDBPyConnection]:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900001",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
    )
    seed_jc(
        store,
        "800001",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    return store, duck_con


def test_force_link_recomputes_target_columns(tmp_path: Path) -> None:
    """票 09 重接回归：force_link 换 sid 后，目标侧列（league/home/away/
    kickoff/score_check）须按**新 sid** 的 universe 行重算——只换 sid 的后置
    覆写会把它们留在旧 sid 的值上（撤链重接 14 mid 全踩此坑，score_check
    陈旧值污染真冲突账；向位换向的 4 例按新 sid 落 mismatch=真账）。"""
    store, duck_con = _seed_one_match(tmp_path)
    # 原链 900001（2:1）× JC 2:1 → score_check=ok；重接目标 900101（2:2）
    # → 按 2:2 重算必变 mismatch（陈旧覆写则会留住 ok）
    seed_catalog(
        duck_con,
        "900101",
        home="北雪平",
        away="佐加顿斯",
        kickoff="2026-05-18 18:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=2,
    )
    _report, rconn = build(store, duck_con)
    before = v2row(rconn, "800001")
    assert before["sid"] == "900001"
    assert before["score_check"] == "ok"

    adj_id = ib.record_adjudication(
        rconn,
        subject="800001",
        kind="catalog_link",
        decision="force_link",
        sid="900101",
        reason="重接真身：对阵+日期窗+结算比分唯一命中",
        evidence_ref="day_catalog sid=900101",
        decided_by="chevy",
        decided_at="2026-11-22T01:23:00+00:00",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800001")
    assert row["sid"] == "900101"
    assert row["home_srct"] == "北雪平"
    assert row["away_srct"] == "佐加顿斯"
    assert row["kickoff_date"] == "2026-05-18"
    assert row["score_check"] == "mismatch"  # 2:1 × 2:2 按新 sid 重算
    assert row["tier"] == "manual"
    assert row["strict"] == 1
    assert json.loads(str(row["meta"]))["adjudication_id"] == adj_id


def test_force_link_out_of_universe_strips_old_sid_facts(tmp_path: Path) -> None:
    """correctness F-A：force_link 钉向 universe 外的 sid 时，行须整体按
    「无该 sid 的 universe 行」呈现——目标侧列空、league_srct 落 JC 标签
    兜底、meta 不残留被撤链路的解析旗（league_free）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # league_free 链（源T 联赛标签与 JC 词表零映射、在赛事族登记表内——v10）：
    # league_free 旗 + league_family + 欧洲杯
    seed_catalog(
        duck_con,
        "2364877",
        home="比利时",
        away="瑞典",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
    )
    seed_jc(
        store,
        "1021301",
        home="比利时",
        away="瑞典",
        league="欧预赛",
        home_id=1,
        away_id=2,
        dates=["2023-10-16"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)
    before = v2row(rconn, "1021301")
    assert before["sid"] == "2364877"
    assert before["league_srct"] == "欧洲杯"
    before_meta = json.loads(str(before["meta"]))
    assert before_meta["league_free"] is True
    assert before_meta["league_family"] == "qualifier"

    ib.record_adjudication(
        rconn,
        subject="1021301",
        kind="catalog_link",
        decision="force_link",
        sid="999999",  # universe 外（错裁/未入库 sid）
        reason="钉链目标缺于 universe——行不得冒充解析目标的事实",
        evidence_ref="correctness F-A",
        decided_by="chevy",
        decided_at="2026-11-22T02:00:00+00:00",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "1021301")
    assert row["status"] == "linked"
    assert row["sid"] == "999999"
    assert row["league_srct"] == "欧洲预选"  # JC 词表目标兜底，非旧 sid 的 欧洲杯
    assert row["home_srct"] is None
    assert row["away_srct"] is None
    assert row["kickoff_date"] is None
    assert row["score_check"] is None
    assert row["tier"] == "manual"
    assert row["strict"] == 1
    assert "league_free" not in json.loads(str(row["meta"]))


def test_adjudication_withdraw_and_force_link(tmp_path: Path) -> None:
    """catalog_link 裁决：withdraw 撤链入 miss；force_link 人工钉 sid 恒 strict。"""
    from goalx_backend.data.identity_repair import adjudication_queue

    store, duck_con = _seed_one_match(tmp_path)
    _report, rconn = build(store, duck_con)
    assert v2row(rconn, "800001")["status"] == "linked"

    # withdraw：linked 行撤为 miss（cause=adjudication_withdrawn，strict NULL）
    adj_id = ib.record_adjudication(
        rconn,
        subject="800001",
        kind="catalog_link",
        decision="withdraw",
        reason="人工复核：双挂首链经单侧推导挂错场",
        evidence_ref="evidence/settlement-batch2.json dual_claims",
        decided_by="chevy",
        decided_at="2026-11-21T12:00:00+00:00",
    )
    report2 = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800001")
    assert row["status"] == "miss"
    assert row["sid"] is None
    assert row["cause"] == "adjudication_withdrawn"
    assert row["strict"] is None
    # correctness F-B：miss 行不得携带已撤链路的目标侧事实
    assert row["home_srct"] is None
    assert row["away_srct"] is None
    assert row["kickoff_date"] is None
    assert row["score_check"] is None
    assert row["method"] is None
    assert row["tier"] is None
    assert json.loads(row["meta"])["adjudication_id"] == adj_id
    assert report2["adjudicated_rows"] == 1

    # 修订（supersedes）：改判 force_link 钉回另一 sid——旧行保留
    adj2 = ib.record_adjudication(
        rconn,
        subject="800001",
        kind="catalog_link",
        decision="force_link",
        sid="900002",
        reason="改判：赛后日页到达证实对阵",
        evidence_ref="day_catalog 2026-05-17",
        decided_by="chevy",
        supersedes=adj_id,
        decided_at="2026-11-21T13:00:00+00:00",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800001")
    assert row["status"] == "linked"
    assert row["sid"] == "900002"
    assert row["tier"] == "manual"
    assert row["method"] == "manual_adjudicated"
    assert row["strict"] == 1  # 人工裁决恒可入严格消费
    # 900002 不在 universe：目标侧列不得冒充解析目标（900001）的事实
    assert row["home_srct"] is None
    assert row["away_srct"] is None
    assert row["kickoff_date"] is None
    assert row["score_check"] is None
    assert json.loads(row["meta"])["adjudication_id"] == adj2
    history = rconn.execute(
        "SELECT count(*) FROM jc_identity_adjudications"
    ).fetchone()[0]
    assert history == 2  # append-only：修订行新落，旧行在
    # 已裁 subject 摘出队列
    queue = adjudication_queue(rconn)
    assert all(c["subject"] != "800001" for c in queue["settlement_conflict_review"])


def test_adjudication_append_only_trigger() -> None:
    """裁决账 append-only：UPDATE/DELETE 触发器 ABORT（v65 同款纪律）。"""
    rconn = db.connect_research(":memory:")
    ib.record_adjudication(
        rconn,
        subject="x",
        kind="settlement_conflict",
        decision="confirm",
        reason="行政判罚与竞彩结算各自为真",
        evidence_ref="audit-corpus",
        decided_by="chevy",
    )
    for sql in ("UPDATE jc_identity_adjudications SET reason='z' WHERE id=1",):
        with pytest.raises(sqlite3.IntegrityError):
            rconn.execute(sql)
    rconn.close()


def test_adjudication_queue_families(tmp_path: Path) -> None:
    """待裁队列：真冲突族 + 双挂族 + 金侧钉死位（未裁全量出证）。"""
    from goalx_backend.data.identity_repair import adjudication_queue

    store, duck_con = _seed_one_match(tmp_path)
    # 双挂：同 sid 两笔 JC 销售
    seed_jc(
        store,
        "800002",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-18"],
    )
    build(store, duck_con)
    rconn = db.connect_research(":memory:")
    rconn.close()
    store2 = store
    _report, rconn2 = build(store2, duck_con)
    queue = adjudication_queue(rconn2)
    assert queue["gold_pending"][0]["subject"] == "1915276"
    assert len(queue["gold_pending"]) == 3
    rconn2.close()


def test_queue_removal_same_family_only(tmp_path: Path) -> None:
    """批 5 correctness F2：裸 subject 跨命名空间摘除=数字撞号丢复核项——
    金侧 sid 裁定不得摘掉同号 JC 场的双挂复核族。"""
    from goalx_backend.data.identity_repair import adjudication_queue

    store, duck_con = _seed_one_match(tmp_path)
    seed_jc(
        store,
        "2233252",  # 与金侧 admin_flag 钉死位同号（撞号反例），同对阵同日=双挂
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    report, rconn = build(store, duck_con)
    assert report["linked"] == 2  # 两笔销售都链上 900001（双挂成立）
    # 金侧 admin_flag 裁定落账（subject=同号 sid）
    ib.record_adjudication(
        rconn,
        subject="2233252",
        kind="admin_flag",
        decision="confirm",
        reason="漏排复核裁定",
        evidence_ref="batch-3-report",
        decided_by="chevy",
    )
    queue = adjudication_queue(rconn)
    # 金侧钉死位摘除；同号 JC 场的双挂族**不**被摘（跨命名空间）
    assert all(g["subject"] != "2233252" for g in queue["gold_pending"])
    assert any(
        "2233252" in [c["subject"] for c in d["claims"]]
        for d in queue["dual_claim_review"]
    )


def test_supersedes_must_match_subject_and_kind(tmp_path: Path) -> None:
    """批 5 correctness F3：修订链须同 subject 同 kind（跨族取代拒绝）。"""
    store, duck_con = _seed_one_match(tmp_path)
    build(store, duck_con)
    rconn = db.connect_research(":memory:")
    adj_id = ib.record_adjudication(
        rconn,
        subject="800001",
        kind="catalog_link",
        decision="withdraw",
        reason="x",
        evidence_ref="y",
        decided_by="chevy",
    )
    with pytest.raises(ValueError, match="同 subject 同 kind"):
        ib.record_adjudication(
            rconn,
            subject="800001",
            kind="settlement_conflict",  # 跨族
            decision="confirm",
            reason="x",
            evidence_ref="y",
            decided_by="chevy",
            supersedes=adj_id,
        )
    with pytest.raises(ValueError, match="同 subject 同 kind"):
        ib.record_adjudication(
            rconn,
            subject="999999",  # 跨对象
            kind="catalog_link",
            decision="force_link",
            sid="900001",
            reason="x",
            evidence_ref="y",
            decided_by="chevy",
            supersedes=adj_id,
        )
    rconn.close()


def test_load_active_adjudications_by_kind_keeps_families_separate() -> None:
    """按族取生效裁决：每个 (subject, kind) 各取 decided_at 最新、并列取 id 大
    者的未被取代行；同 subject 的别族行不互相遮蔽——不带 kind 的
    load_active_adjudications 只留该 subject 最新一条，不能当已裁判定用。"""
    rconn = db.connect_research(":memory:")

    def record(kind: str, decision: str, at: str, **extra: Any) -> int:
        return ib.record_adjudication(
            rconn,
            subject="800001",
            kind=kind,
            decision=decision,
            reason="x",
            evidence_ref="y",
            decided_by="chevy",
            decided_at=at,
            **extra,
        )

    record("settlement_conflict", "confirm", "2026-11-01T00:00:00+00:00")
    tie = record(  # 与上一条 decided_at 并列：id 大者胜
        "settlement_conflict", "defer", "2026-11-01T00:00:00+00:00"
    )
    stale = record("xg_pending", "confirm", "2026-11-02T00:00:00+00:00")
    revised = record(
        "xg_pending", "defer", "2026-11-03T00:00:00+00:00", supersedes=stale
    )
    latest = record("dual_claim", "defer", "2026-11-04T00:00:00+00:00")

    by_kind = ib.load_active_adjudications_by_kind(rconn)
    assert {
        kind: {subject: int(row["id"]) for subject, row in subjects.items()}
        for kind, subjects in by_kind.items()
    } == {
        "settlement_conflict": {"800001": tie},
        "xg_pending": {"800001": revised},
        "dual_claim": {"800001": latest},
    }
    # 不带 kind：只剩该 subject 最新一条（dual_claim），在先的别族裁决被并掉
    assert [int(row["id"]) for row in ib.load_active_adjudications(rconn).values()] == [
        latest
    ]
    # 逐 kind 取与按族映射逐项相同（同一份查询、同一定序）
    for kind, subjects in by_kind.items():
        assert dict(ib.load_active_adjudications(rconn, kind=kind)) == dict(subjects)
    rconn.close()


def test_force_link_without_sid_counts_noop(tmp_path: Path) -> None:
    """批 5 correctness F7：无 sid 的 force_link=记账 no-op，不算已裁行。"""
    store, duck_con = _seed_one_match(tmp_path)
    build(store, duck_con)
    rconn = db.connect_research(":memory:")
    rconn.close()
    _report, rconn2 = build(store, duck_con)
    ib.record_adjudication(
        rconn2,
        subject="800001",
        kind="catalog_link",
        decision="force_link",
        sid=None,  # 无目标 sid
        reason="误录（CLI 已拒绝此组合）",
        evidence_ref="audit",
        decided_by="chevy",
    )
    report2 = ib.materialize_jc_srct_catalog(rconn2, store, duck_con)
    assert report2["adjudicated_rows"] == 0  # 行未动=不算已裁
    rconn2.close()


# ---------------------------------------------------------------------------
# v10 手动名变体（4,349 miss LLM 映射机制）


def test_manual_variant_links_and_harvests(tmp_path: Path) -> None:
    """v10 主路径：译名变体 miss（name_unresolved）→ 手动变体落账 → 重建
    自动链（pass1 别名展开）+ 收获面含名对（同族未来场次自动链的供给）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900100",
        home="尼美根",
        away="泽沃勒",
        kickoff="2026-01-08 20:00:00",
        league="荷甲",
        home_goals=3,
        away_goals=1,
    )
    seed_jc(
        store,
        "800100",
        home="奈梅亨",
        away="兹沃勒",
        league="荷甲",
        home_id=11,
        away_id=12,
        dates=["2026-01-08"],
        score="3:1",
    )
    _report1, rconn = build(store, duck_con)
    row = v2row(rconn, "800100")
    assert row["status"] == "miss"  # 变体前：确定性键不中
    assert row["cause"] == "name_unresolved"

    ib.record_manual_variant(
        rconn,
        jc_name="奈梅亨",
        srct_name="尼美根",
        evidence_ref="llm-map/pilot",
        decided_by="llm-agent",
    )
    ib.record_manual_variant(
        rconn,
        jc_name="兹沃勒",
        srct_name="泽沃勒",
        evidence_ref="llm-map/pilot",
        decided_by="llm-agent",
    )
    report2 = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    assert report2["mode"] == "build"  # 变体锚触发重建（非 noop）
    row2 = v2row(rconn, "800100")
    assert row2["status"] == "linked"
    assert row2["sid"] == "900100"
    assert row2["score_check"] == "ok"
    assert row2["strict"] == 1  # 名对+比分佐证 → 严格消费
    variants = {
        (r["jc_name"], r["srct_name"])
        for r in rconn.execute(
            "SELECT jc_name, srct_name FROM jc_srct_catalog_variants"
        )
    }
    assert ("奈梅亨", "尼美根") in variants  # 链接收获入变体面
    rconn.close()


def test_manual_variant_anchor_breaks_noop(tmp_path: Path) -> None:
    """变体落账必变指纹：noop 面在下一轮物化时重建（不落账则仍 noop）。"""
    store, duck_con = _seed_one_match(tmp_path)
    _report, rconn = build(store, duck_con)
    noop = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    assert noop["mode"] == "noop"
    ib.record_manual_variant(
        rconn,
        jc_name="某队A",
        srct_name="某队甲",
        evidence_ref="t",
        decided_by="t",
    )
    rebuilt = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    assert rebuilt["mode"] == "build"
    rconn.close()


def test_manual_variant_two_targets_ambiguous(tmp_path: Path) -> None:
    """一名多译落两别名+同窗并存 → pair_hits 聚合两命中 → ambiguous（不硬凑）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    for sid, home in (("900200", "尼美根"), ("900201", "奈梅亨B队")):
        seed_catalog(
            duck_con,
            sid,
            home=home,
            away="泽沃勒",
            kickoff="2026-01-08 20:00:00",
            league="荷甲",
        )
    seed_jc(
        store,
        "800200",
        home="奈梅亨",
        away="兹沃勒",
        league="荷甲",
        home_id=21,
        away_id=22,
        dates=["2026-01-08"],
    )
    rconn = db.connect_research(":memory:")
    ib.record_manual_variant(
        rconn, jc_name="奈梅亨", srct_name="尼美根", evidence_ref="t", decided_by="t"
    )
    ib.record_manual_variant(
        rconn, jc_name="奈梅亨", srct_name="奈梅亨B队", evidence_ref="t", decided_by="t"
    )
    ib.record_manual_variant(
        rconn, jc_name="兹沃勒", srct_name="泽沃勒", evidence_ref="t", decided_by="t"
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800200")
    assert row["status"] == "ambiguous"
    assert row["cause"] == "ambiguous_candidates"
    rconn.close()


def test_manual_variants_append_only() -> None:
    """v10 表 append-only 纪律（触发器同 v9）：UPDATE/DELETE 必炸。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.migrate_research(conn)
    conn.execute(
        "INSERT INTO jc_srct_manual_variants"
        " (jc_name, srct_name, evidence_ref, decided_by, decided_at)"
        " VALUES ('a', 'b', 't', 't', '2026-11-22T00:00:00+00:00')"
    )
    conn.commit()
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("UPDATE jc_srct_manual_variants SET jc_name = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM jc_srct_manual_variants")
    conn.close()


# ---------------------------------------------------------------------------
# v10 correctness 修复（F2/F3/F4）


def test_manual_variant_self_pair_rejected() -> None:
    """F2：自配对（jc==srct）落账拒绝——原名+别名全积会把同一 sid 计双、
    唯一判定假歧义降级既有精确链。"""
    rconn = db.connect_research(":memory:")
    with pytest.raises(ValueError, match="自配对"):
        ib.record_manual_variant(
            rconn,
            jc_name="尼美根",
            srct_name="尼美根",
            evidence_ref="t",
            decided_by="t",
        )
    rconn.close()


def test_alias_single_hit_without_league_gate_stays_candidate(tmp_path: Path) -> None:
    """F3：别名腿唯一命中但联赛门不佐证 → 不走 league_free 兜底（同名跨
    俱乐部过并防线），落候选待联赛佐证/裁决。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900300",
        home="尼美根",
        away="泽沃勒",
        kickoff="2026-01-08 20:00:00",
        league="荷甲",
    )
    # JC 联赛词表不含荷甲目标（league gate 空）且客名原文可中——只主名走别名
    seed_jc(
        store,
        "800300",
        home="奈梅亨",
        away="泽沃勒",
        league="澳超",  # 联赛门定向不到荷甲行
        home_id=31,
        away_id=32,
        dates=["2026-01-08"],
    )
    rconn = db.connect_research(":memory:")
    ib.record_manual_variant(
        rconn, jc_name="奈梅亨", srct_name="尼美根", evidence_ref="t", decided_by="t"
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800300")
    assert row["status"] == "ambiguous"  # 候选不落链（F3）
    meta = json.loads(row["meta"])
    assert "900300" in meta["candidates"]
    rconn.close()


def test_alias_link_strict_requires_score(tmp_path: Path) -> None:
    """F4：别名腿 tier1 不得自证入严格消费——未结算（比分佐证缺）strict=0；
    结算相符 strict=1（story 7 独立佐证）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900400",
        home="尼美根",
        away="兹沃勒",
        kickoff="2026-01-08 20:00:00",
        league="荷甲",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "800400",
        home="奈梅亨",
        away="兹沃勒",
        league="荷甲",
        home_id=41,
        away_id=42,
        dates=["2026-01-08"],
        score="2:0",
        settled=False,  # 未结算：无开奖佐证
    )
    rconn = db.connect_research(":memory:")
    ib.record_manual_variant(
        rconn, jc_name="奈梅亨", srct_name="尼美根", evidence_ref="t", decided_by="t"
    )
    ib.record_manual_variant(
        rconn, jc_name="兹沃勒", srct_name="泽沃勒", evidence_ref="t", decided_by="t"
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800400")
    assert row["status"] == "linked"
    assert row["score_check"] == "unsettled"
    assert row["strict"] == 0  # F4：别名链未佐证不入严格消费
    rconn.close()


def test_unaccounted_miss_rows_gate(tmp_path: Path) -> None:
    """票 15 预警门：miss/ambiguous 行无 catalog_link 裁决账即计数>0
    （100% 处置纪律）；全部具名后归零。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(  # 源T 名与 JC 名互为变体且无手动变体 → miss(name_unresolved)
        duck_con,
        "900501",
        home="尼美根",
        away="泽沃勒",
        kickoff="2026-01-08 20:00:00",
        league="荷甲",
    )
    seed_jc(
        store,
        "800501",
        home="奈梅亨",
        away="兹沃勒",
        league="荷甲",
        home_id=51,
        away_id=52,
        dates=["2026-01-08"],
    )
    _report, rconn = build(store, duck_con)
    assert ib.unaccounted_miss_rows(rconn) == 1  # 无处置账
    ib.record_adjudication(
        rconn,
        subject="800501",
        kind="catalog_link",
        decision="confirm",
        reason="全量处置：源侧缺收",
        evidence_ref="t",
        decided_by="t",
    )
    assert ib.unaccounted_miss_rows(rconn) == 0
    rconn.close()


def test_unaccounted_miss_rows_pending_and_defer(tmp_path: Path) -> None:
    """预警门两豁免：待源窗（anchor 晚于今日−PENDING_SOURCE_DAYS，日页
    物理未到——在售/昨晨场勿虚警）；defer 待定账不算终处置（早误处置
    撤回落点，过窗仍 miss 即重新计数入红）。"""
    from datetime import UTC, datetime, timedelta

    today = datetime.now(UTC).date().isoformat()
    fresh = today  # 在售/今日场：日页不可能存在
    stale = (
        datetime.now(UTC).date() - timedelta(days=ib.PENDING_SOURCE_DAYS + 7)
    ).isoformat()
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 两场同名未链：fresh（窗内）+ stale（过窗）
    for i, (mid, day) in enumerate((("900601", fresh), ("900602", stale))):
        seed_catalog(
            duck_con,
            mid,
            home=f"无踪主{i}",
            away=f"无踪客{i}",
            kickoff=f"{day} 20:00:00",
            league="荷甲",
        )
        seed_jc(
            store,
            f"8006{i + 1}",
            home=f"异译主{i}",
            away=f"异译客{i}",
            league="荷甲",
            home_id=60 + i,
            away_id=70 + i,
            dates=[day],
        )
    _report, rconn = build(store, duck_con)
    assert ib.unaccounted_miss_rows(rconn) == 1  # 仅过窗行计数，窗内不计
    # stale 行（80062）落 defer 待定账（撤回落点）：不算终处置 → 仍计数
    ib.record_adjudication(
        rconn,
        subject="80062",
        kind="catalog_link",
        decision="defer",
        reason="早误处置撤回：待源窗内不可定永久去向",
        evidence_ref="t",
        decided_by="t",
    )
    assert ib.unaccounted_miss_rows(rconn) == 1
    # defer 被 confirm 取代（修订链）→ 终处置 → 归零
    active = rconn.execute(
        "SELECT id FROM jc_identity_adjudications WHERE subject='80062'"
        " AND decision='defer'"
    ).fetchone()
    ib.record_adjudication(
        rconn,
        subject="80062",
        kind="catalog_link",
        decision="confirm",
        reason="全量处置：源侧缺收",
        evidence_ref="t",
        decided_by="t",
        supersedes=int(active["id"]),
    )
    assert ib.unaccounted_miss_rows(rconn) == 0
    rconn.close()


def test_uniform_finals_settle_unsettled_rows(tmp_path: Path) -> None:
    """票 16：JC 归档无开奖组合（归档早于发布）但官方彩果流已完场 →
    uniform 比分替代归档截面对账 → ok+meta 落痕；换向路径同判。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900801",
        home="甲队",
        away="乙队",
        kickoff="2026-09-26 21:00:00",
        league="英超",
        home_goals=0,
        away_goals=2,
    )
    seed_jc(  # 归档截面 0:0（赛中）无组合佐证；uniform 终场 0:2 → ok
        store,
        "800801",
        home="甲队",
        away="乙队",
        league="英超",
        home_id=81,
        away_id=82,
        dates=["2026-09-26"],
        score="0:0",
        settled=False,
    )
    seed_catalog(
        duck_con,
        "900802",
        home="丙队",
        away="丁队",
        kickoff="2026-09-26 21:00:00",
        league="英超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(  # 归档截面 1:0；uniform 记 0:2（同向身份 × 反向比分=分歧）
        store,
        "800802",
        home="丙队",
        away="丁队",
        league="英超",
        home_id=83,
        away_id=84,
        dates=["2026-09-26"],
        score="1:0",
        settled=False,
    )
    seed_catalog(
        duck_con,
        "900803",
        home="戊队",
        away="己队",
        kickoff="2026-09-26 21:00:00",
        league="英超",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(  # 无组合且 uniform 无证 → unsettled 维持
        store,
        "800803",
        home="戊队",
        away="己队",
        league="英超",
        home_id=85,
        away_id=86,
        dates=["2026-09-26"],
        score="1:1",
        settled=False,
    )
    seed_catalog(
        duck_con,
        "900804",
        home="庚队",
        away="辛队",
        kickoff="2026-09-26 21:00:00",
        league="英超",
        home_goals=3,
        away_goals=1,
    )
    seed_jc(  # payload 自带组合佐证（比分 3:1）→ JC 路径不受 uniform 影响
        store,
        "800804",
        home="庚队",
        away="辛队",
        league="英超",
        home_id=87,
        away_id=88,
        dates=["2026-09-26"],
        score="3:1",
        settled=True,
    )

    finals = {800801: (0, 2), 800802: (0, 2), 800804: (0, 0)}
    report, rconn = build(store, duck_con, uniform_finals=finals)
    r1, r2, r3, r4 = (
        v2row(rconn, mid) for mid in ("800801", "800802", "800803", "800804")
    )

    assert r1["score_check"] == "ok"
    assert json.loads(r1["meta"])["settle_evidence"] == "uniform"
    assert r2["score_check"] == "mismatch"  # 同向身份 × 反向比分=分歧（批 2）
    assert json.loads(r2["meta"])["score_reversed"] is True
    assert r2["meta"].find("settle_evidence") > 0
    assert r3["score_check"] == "unsettled"  # 双无证 → 挂起不变
    assert "settle_evidence" not in json.loads(r3["meta"])
    assert r4["score_check"] == "ok"  # JC 自证优先，uniform 同场分歧不扰动
    assert "settle_evidence" not in json.loads(r4["meta"])
    assert report["jc_rows"]["uniform_settled"] == 2
    rconn.close()


def test_uniform_finals_anchor_breaks_noop(tmp_path: Path) -> None:
    """票 16 指纹纪律：完场证更新（map 变化）→ 非 noop 重建（词表批
    同构——防证据演进被 noop 遮蔽成陈旧面）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900811",
        home="甲队",
        away="乙队",
        kickoff="2026-09-27 21:00:00",
        league="英超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(
        store,
        "800811",
        home="甲队",
        away="乙队",
        league="英超",
        home_id=91,
        away_id=92,
        dates=["2026-09-27"],
        score="1:0",
        settled=False,
    )

    rconn = db.connect_research(":memory:")
    try:
        ib.materialize_jc_srct_catalog(rconn, store, duck_con)  # 无证基线
        noop = ib.materialize_jc_srct_catalog(rconn, store, duck_con)  # 同输入
        assert noop["mode"] == "noop"
        # 官方完场证到达 → 指纹变 → 重建（非 noop），unsettled → ok
        rebuilt = ib.materialize_jc_srct_catalog(
            rconn, store, duck_con, uniform_finals={800811: (1, 0)}
        )
        assert rebuilt["mode"] == "build"
        assert v2row(rconn, "800811")["score_check"] == "ok"
    finally:
        rconn.close()


def test_uniform_override_ignores_non_ascii_sid(tmp_path: Path) -> None:
    """correctness F2：'²' 可过 str.isdigit 但炸 int()——isascii 同闸
    （weekly_agent 先例）。面构建不崩，该行不被 uniform settle。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900821",
        home="甲队",
        away="乙队",
        kickoff="2026-09-27 21:00:00",
        league="英超",
    )
    store.append_bronze(
        "jc",
        "sp_history",
        [
            {
                "provider": "jc",
                "dataset": "sp_history",
                "sid": "908²01",  # Unicode 上标数字——不进 int() 桥
                "fetched_at": "2026-11-21T00:00:00+00:00",
                "parser_version": "jc_sp_v1",
                "raw_sha": "",
                "payload": {
                    "isCancel": 0,
                    "oddsHistory": {
                        "matchId": "908²01",
                        "homeTeamAllName": "甲队",
                        "homeTeamAbbName": "甲队",
                        "awayTeamAllName": "乙队",
                        "awayTeamAbbName": "乙队",
                        "homeTeamId": 95,
                        "awayTeamId": 96,
                        "leagueAbbName": "英超",
                        "leagueAllName": "英超",
                        "leagueId": "1",
                        "hadList": [
                            {"updateDate": "2026-09-27", "updateTime": "12:00:00"}
                        ],
                    },
                    "matchResultList": [],
                    "sectionsNo999": "1:0",
                },
            }
        ],
    )

    report, rconn = build(store, duck_con, uniform_finals={90801: (1, 0)})
    row = v2row(rconn, "908²01")
    assert row["score_check"] == "unsettled"  # 非 ASCII sid 不进 uniform 桥
    assert report["jc_rows"]["uniform_settled"] == 0
    rconn.close()


# ---------------------------------------------------------------------------
# 续修批 2：增量指纹（匹配字段内容哈希）与链接确认生效时刻


def _universe_row(
    sid: str, *, home: str, away: str, kickoff_at: str, hg: int, ag: int
) -> ib.UniverseMatch:
    return ib.UniverseMatch(
        sid=sid,
        league="英超",
        home=home,
        away=away,
        season="2026-27",
        kickoff_day=kickoff_at[:10],
        home_goals=hg,
        away_goals=ag,
        kickoff_at=kickoff_at,
    )


def test_fingerprint_covers_matching_fields() -> None:
    """等长改名/同日改时刻/赛果换向/主客交换均改变指纹；同输入指纹不变。"""

    def fp(rows: list[ib.UniverseMatch]) -> str:
        return ib._input_fingerprint(
            "anchor", rows, "2026-04-18", face_version=ib.FACE_VERSION_V2
        )

    base = [
        _universe_row(
            "s1", home="甲队", away="乙队", kickoff_at="2026-04-18T21:00:00", hg=2, ag=1
        )
    ]
    assert fp(base) == fp(list(base))
    variants = {
        "equal_length_rename": [
            _universe_row(
                "s1",
                home="甲队",
                away="丙队",
                kickoff_at="2026-04-18T21:00:00",
                hg=2,
                ag=1,
            )
        ],
        "same_day_retime": [
            _universe_row(
                "s1",
                home="甲队",
                away="乙队",
                kickoff_at="2026-04-18T23:00:00",
                hg=2,
                ag=1,
            )
        ],
        "score_flip": [
            _universe_row(
                "s1",
                home="甲队",
                away="乙队",
                kickoff_at="2026-04-18T21:00:00",
                hg=1,
                ag=2,
            )
        ],
        "home_away_swap": [
            _universe_row(
                "s1",
                home="乙队",
                away="甲队",
                kickoff_at="2026-04-18T21:00:00",
                hg=2,
                ag=1,
            )
        ],
        "row_order_free": [
            _universe_row(
                "s2",
                home="丙队",
                away="丁队",
                kickoff_at="2026-04-18T21:00:00",
                hg=0,
                ag=0,
            ),
            *base,
        ],
    }
    assert fp(variants.pop("row_order_free")) != fp(base)  # 多一行=输入变了
    for name, rows in variants.items():
        assert fp(rows) != fp(base), name


def test_incremental_recheck_and_confirmation_time(tmp_path: Path) -> None:
    """同输入零动作；匹配字段变化触发重核；确认生效时刻跨重建保留、指向变化重置。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "901001",
        home="甲队",
        away="乙队",
        kickoff="2026-04-18 21:00:00",
        league="英超",
    )
    seed_jc(
        store,
        "801001",
        home="甲队",
        away="乙队",
        league="英超",
        home_id=91,
        away_id=92,
        dates=["2026-04-18"],
        score="2:1",
    )
    rconn = db.connect_research(":memory:")
    first = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-05-01T00:00:00+00:00"
    )
    assert first["mode"] == "build"
    assert v2row(rconn, "801001")["confirmed_at"] == "2026-05-01T00:00:00+00:00"
    # 锚前（确认生效前）读口待核；生效后可用——晚到确认只进事后同场查询
    assert (
        ib.catalog_identity(rconn, "801001", as_of="2026-04-30T23:59:59+00:00") is None
    )
    assert (
        ib.catalog_identity(rconn, "801001", as_of="2026-05-01T00:00:00+00:00")
        == "901001"
    )
    # 同输入重复执行：零动作，确认时刻不动
    again = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-05-02T00:00:00+00:00"
    )
    assert again["mode"] == "noop"
    assert v2row(rconn, "801001")["confirmed_at"] == "2026-05-01T00:00:00+00:00"

    def build_at(now: str) -> dict[str, Any]:
        return ib.materialize_jc_srct_catalog(rconn, store, duck_con, now=now)

    # 等长改名（乙队→丙队）：旧廉价摘要对此全盲；现指纹须触发重核——
    # 双侧直链（name_day）降为单侧锚推导（derive_home_exact）
    duck_con.execute("UPDATE day_catalog SET away = '丙队' WHERE sid = '901001'")
    assert build_at("2026-05-03T00:00:00+00:00")["mode"] == "build"
    row = v2row(rconn, "801001")
    assert row["method"] == "derive_home_exact"
    # 改回：指向与 strict 未变=同一确认版本（确认时刻保留）
    duck_con.execute("UPDATE day_catalog SET away = '乙队' WHERE sid = '901001'")
    assert build_at("2026-05-04T00:00:00+00:00")["mode"] == "build"
    assert v2row(rconn, "801001")["confirmed_at"] == "2026-05-01T00:00:00+00:00"
    # 同日改时刻：结论不变仍须重核；确认时刻保留
    duck_con.execute(
        "UPDATE day_catalog SET kickoff = "
        "TIMESTAMP '2026-04-18 23:00:00' WHERE sid = '901001'"
    )
    assert build_at("2026-05-05T00:00:00+00:00")["mode"] == "build"
    assert v2row(rconn, "801001")["confirmed_at"] == "2026-05-01T00:00:00+00:00"
    # 赛果换向（2:1 → 1:2）：同向身份 × 反向比分=分歧
    duck_con.execute(
        "UPDATE day_catalog SET home_goals = 1, away_goals = 2 WHERE sid = '901001'"
    )
    assert build_at("2026-05-06T00:00:00+00:00")["mode"] == "build"
    flipped = v2row(rconn, "801001")
    assert (flipped["score_check"], flipped["strict"]) == ("mismatch", 1)
    assert json.loads(flipped["meta"])["score_reversed"] is True
    # 同输入全量（force）与增量业务结论一致
    before = tuple(v2row(rconn, "801001"))
    full = ib.materialize_jc_srct_catalog(
        rconn, store, duck_con, now="2026-05-06T00:00:00+00:00", force=True
    )
    assert full["mode"] == "build"
    assert tuple(v2row(rconn, "801001")) == before
    rconn.close()


def test_hhad_bridge_admission_reads_the_materialized_catalog(tmp_path: Path) -> None:
    """续修批 2（研究路径端到端）：真实物化的身份面直接供 HHAD 桥读口——字面
    双侧直链入面；单侧 tier3 链哪怕比分相符（strict=1）也不入（tier3 单侧推导
    不进依赖方向的模型输入）；无佐证的派生链同样不入。"""
    from goalx_backend.data.jc_hhad_features import load_bridge_links

    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(  # tier1 字面双侧直链
        duck_con,
        "900001",
        home="哈马比",
        away="马尔默",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=4,
        away_goals=1,
    )
    seed_jc(
        store,
        "800001",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
        score="4:1",
    )
    seed_catalog(  # tier3 单侧推导，比分相符
        duck_con,
        "900010",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "800010",
        home="埃尔夫斯堡",
        away="尤尔加登",
        league="瑞超",
        home_id=21,
        away_id=22,
        dates=["2026-04-18"],
        score="2:0",
    )
    seed_catalog(  # tier3 单侧推导，比分不符
        duck_con,
        "900011",
        home="索尔纳",
        away="米亚尔比",
        kickoff="2026-04-19 21:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(
        store,
        "800011",
        home="索尔纳",
        away="哈尔姆斯塔德",
        league="瑞超",
        home_id=23,
        away_id=24,
        dates=["2026-04-19"],
        score="0:0",
    )
    bridge = tmp_path / "research.db"
    rconn = db.connect_research(bridge)
    try:
        ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    finally:
        rconn.close()
        duck_con.close()
    links, audit = load_bridge_links(bridge)
    assert links == {"800001": "900001"}
    assert (audit["bridge_linked"], audit["bridge_included"]) == (3, 1)
    # 800010：比分相符 strict=1，但 tier3 单侧推导不入；800011：比分不符
    assert (audit["bridge_tier3_excluded"], audit["bridge_mismatch"]) == (1, 1)


def test_replay_link_with_both_sides_variant_keeps_orientation(tmp_path: Path) -> None:
    """续修批 2 修正（离线复算实测 1,656 行）：变体回放链两侧名字都是译名变体时，
    定向须看匹配器回放时实际用的收获变体——主名组配主、客名组配客即同向，
    不得判成「方向未知」隔离出 HHAD 面。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 两场单侧锚推导各收获一对变体（客名变体在 2024-25 季、主名变体在 2025-26 季——
    # 分季是为了让各自的当季词典门成立）
    seed_catalog(
        duck_con,
        "900031",
        home="甲队",
        away="乙队",
        kickoff="2025-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=1,
    )
    seed_jc(
        store,
        "800031",
        home="甲队",
        away="乙队A",
        league="瑞超",
        home_id=41,
        away_id=42,
        dates=["2025-04-18"],
        score="2:1",
    )
    seed_catalog(
        duck_con,
        "900032",
        home="甲队",
        away="乙队",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(
        store,
        "800032",
        home="甲队A",
        away="乙队",
        league="瑞超",
        home_id=41,
        away_id=42,
        dates=["2026-04-18"],
        score="1:0",
    )
    # 第三场两侧都是变体：名字键与单侧锚都不中，只能走变体回放
    seed_catalog(
        duck_con,
        "900033",
        home="甲队",
        away="乙队",
        kickoff="2026-05-08 21:00:00",
        league="瑞典超",
        home_goals=0,
        away_goals=1,
    )
    seed_jc(
        store,
        "800033",
        home="甲队A",
        away="乙队A",
        league="瑞超",
        home_id=41,
        away_id=42,
        dates=["2026-05-08"],
        score="0:1",
    )

    bridge = tmp_path / "research.db"
    rconn = db.connect_research(bridge)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800033")
    rconn.close()

    assert (row["tier"], row["method"]) == ("tier4", "variant_day")
    assert (row["score_check"], row["strict"]) == ("ok", 1)
    meta = json.loads(str(row["meta"]))
    assert "orientation_unknown" not in meta  # 主名组配主、客名组配客=同向
    assert "orientation_swap" not in meta
    # 消费侧：HHAD 桥读口放行这场（修复前它被当成方向未知隔离出面）
    from goalx_backend.data.jc_hhad_features import load_bridge_links

    links, audit = load_bridge_links(bridge)
    assert links["800033"] == "900033"
    assert audit["bridge_orientation_unknown"] == 0


def _bronze_row(
    match_id: str, team_ids: dict[str, object] | None, *, dates: list[str] | None
) -> dict[str, object]:
    """一条 Bronze 信封：team_ids=None → 无 oddsHistory；dates=None → 不带玩法行。"""
    odds: dict[str, object] = {
        "matchId": int(match_id),
        "leagueAbbName": "英超",
        "leagueAllName": "英超",
        "leagueId": "1",
        "homeTeamAllName": "丙队",
        "awayTeamAllName": "丁队",
    }
    if team_ids is not None:
        odds.update(team_ids)
    if dates is not None:
        odds["hadList"] = [{"updateDate": d, "updateTime": "12:00:00"} for d in dates]
    payload: dict[str, object] = {"oddsHistory": odds} if team_ids is not None else {}
    return {
        "provider": "jc",
        "dataset": "sp_history",
        "sid": match_id,
        "fetched_at": "2026-05-17T00:00:00+00:00",
        "parser_version": "jc_sp_v1",
        "raw_sha": "",
        "payload": payload,
    }


def test_ledger_skip_rule_matches_the_face_builder(tmp_path: Path) -> None:
    """日账的处置差额与面构建器用同一条跳过判据：无 oddsHistory / 有 oddsHistory
    但无带日期的玩法行 / 无球队 ID 的 Bronze 行，面构建器跳过的，日账同样豁免
    （否则这些 ID 永远落在「面里缺」，日门恒红）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    seed_jc(  # 合法：入面
        store,
        "800001",
        home="哈马比",
        away="马尔默",
        league="瑞超",
        home_id=1,
        away_id=2,
        dates=["2026-05-17"],
    )
    seed_jc(
        store,
        "800002",
        home="甲队",
        away="乙队",
        league="英超",
        home_id=3,
        away_id=4,
        dates=[],
    )
    no_ids = _bronze_row(
        "800003", {"homeTeamId": None, "awayTeamId": 6}, dates=["2026-05-17"]
    )
    empty = _bronze_row("800004", None, dates=None)
    store.append_bronze("jc", "sp_history", [no_ids, empty])

    bronze = ib.bronze_id_sets(store)
    assert bronze["skipped"] == {"800002", "800003", "800004"}
    load = ib.load_jc_catalog_face(store)
    assert (load.bronze_sids, load.skipped) == (4, 3)
    assert [match.match_id for match in load.face] == ["800001"]


def test_orientation_variants_are_keyed_by_team_not_by_name(tmp_path: Path) -> None:
    """收获变体按 (JC teamId, 名) 查，不按名摊平：别的联赛里恰好同名的俱乐部
    收获到的变体对，不得漏进另一支队的身份、把本可定向的链判成方向未知。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 场 1（英超 2025-26）：JC 客名 R 字面锚定、主名是变体 → 单侧锚推导同向链，
    # 收获 (51: N→P) 与 (52: R→R)
    seed_catalog(
        duck_con,
        "900041",
        home="P",
        away="R",
        kickoff="2026-04-18 21:00:00",
        league="英超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(
        store,
        "800041",
        home="N",
        away="R",
        league="英超",
        home_id=51,
        away_id=52,
        dates=["2026-04-18"],
        score="1:0",
    )
    # 场 2（德甲 2024-25）：另一支恰好也叫 R 的俱乐部（teamId 61）收获 R→P
    seed_catalog(
        duck_con,
        "900042",
        home="P",
        away="Q",
        kickoff="2025-04-18 21:00:00",
        league="德甲",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "800042",
        home="R",
        away="Q",
        league="德甲",
        home_id=61,
        away_id=62,
        dates=["2025-04-18"],
        score="2:0",
    )

    report, rconn = build(store, duck_con)

    assert report["variants"] >= 2  # 两场的变体对都入了词典件
    first = v2row(rconn, "800041")
    assert (first["sid"], first["method"]) == ("900041", "derive_away_exact")
    meta = json.loads(str(first["meta"]))
    assert "orientation_unknown" not in meta  # 场 1 的身份只看 teamId 51/52 的变体
    assert "orientation_swap" not in meta
    rconn.close()


def test_research_v12_adds_orientation_kind_preserving_the_ledger() -> None:
    """研究库 v12：裁决账扩「方向」族须重建带 CHECK 的表——行、id、修订链、
    索引、append-only 触发器、自引用外键原样保留；词表与 Python 侧逐项相等。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    db._apply_chain(conn, db.RESEARCH_MIGRATIONS[:11])  # v11 形态（v9 建的旧 CHECK）
    insert = (
        "INSERT INTO jc_identity_adjudications (id, subject, kind, decision, sid,"
        " reason, evidence_ref, decided_by, decided_at, supersedes)"
        " VALUES (?, ?, ?, ?, NULL, 'r', 'e', 'me', ?, ?)"
    )
    ledger = [
        (1, "900001", "xg_pending", "defer", "2026-01-01", None),
        (2, "900002", "catalog_link", "force_link", "2026-01-02", None),
        (3, "900002", "catalog_link", "withdraw", "2026-01-03", 2),  # 修订链
    ]
    conn.executemany(insert, ledger)
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # 旧 CHECK 拒收新族
        conn.execute(insert, (4, "900003", "catalog_orientation", "confirm", "t", None))

    db._apply_chain(conn, db.RESEARCH_MIGRATIONS)

    rows = conn.execute(
        "SELECT id, subject, kind, decision, decided_at, supersedes FROM"
        " jc_identity_adjudications ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in rows] == ledger  # 原样搬行
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    for offset, kind in enumerate(ib.ADJUDICATION_KINDS):  # Python 侧词表逐项可写
        conn.execute(insert, (100 + offset, f"k{offset}", kind, "confirm", "t", None))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):  # 词表之外仍拒
        conn.execute(insert, (200, "bogus", "bogus", "confirm", "t", None))
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):  # 自引用外键仍在
        conn.execute(insert, (201, "dangling", "xg_pending", "defer", "t", 999))
    for statement in (
        "UPDATE jc_identity_adjudications SET reason = 'x' WHERE id = 1",
        "DELETE FROM jc_identity_adjudications WHERE id = 100",  # 无被引用的行
    ):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute(statement)
    assert (
        conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'index'"
            " AND name = 'idx_adjudications_subject'"
        ).fetchone()[0]
        == 1
    )
    assert (
        conn.execute(
            "SELECT tbl_name FROM sqlite_master WHERE name ="
            " 'jc_identity_adjudications_no_delete'"
        ).fetchone()[0]
        == "jc_identity_adjudications"
    )
    assert db.migrate_research(conn) == len(db.RESEARCH_MIGRATIONS)  # 幂等重跑
    assert conn.execute("SELECT count(*) FROM jc_identity_adjudications").fetchone()[
        0
    ] == (3 + len(ib.ADJUDICATION_KINDS))
    conn.close()


def test_orientation_adjudication_confirms_a_swap_names_cannot_see(
    tmp_path: Path,
) -> None:
    """裁决 2：名字同向而竞彩盘口/赛果帧反序的场，名字判不出换向（只显形为
    比分冲突）。人工方向裁决（kind=catalog_orientation，confirm）生效后按换向
    归一并入 HHAD 桥；撤销裁决则回到按名字判、比分冲突重新显形。"""
    from goalx_backend.data.jc_hhad_features import (
        load_bridge_links,
        load_bridge_swapped,
    )

    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(  # 源T：甲队 1:0 乙队
        duck_con,
        "900051",
        home="甲队",
        away="乙队",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(  # 竞彩：名字同序，但盘口/赛果帧反序（存成 0:1）
        store,
        "800051",
        home="甲队",
        away="乙队",
        league="瑞超",
        home_id=81,
        away_id=82,
        dates=["2026-05-17"],
        score="0:1",
    )
    bridge = tmp_path / "research.db"
    rconn = db.connect_research(bridge)

    ib.materialize_jc_srct_catalog(rconn, store, duck_con)

    row = v2row(rconn, "800051")
    meta = json.loads(str(row["meta"]))
    assert (row["score_check"], row["strict"]) == ("mismatch", 1)
    assert meta["score_reversed"] is True
    assert "orientation_swap" not in meta
    links, _audit = load_bridge_links(bridge)
    assert "800051" not in links  # 比分冲突的行不进 HHAD

    adj = ib.record_adjudication(
        rconn,
        subject="800051",
        kind="catalog_orientation",
        decision="confirm",
        reason="竞彩盘口/赛果帧与源T 顺序相反（外部核实）",
        evidence_ref="offline-recompute-20261127",
        decided_by="user",
    )
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con)

    assert report["mode"] == "build"  # 裁决落账=指纹变，输入没变也重建
    assert report["adjudicated_rows"] == 1
    row = v2row(rconn, "800051")
    meta = json.loads(str(row["meta"]))
    assert (row["score_check"], row["strict"]) == ("ok", 1)
    assert (meta["orientation_swap"], meta["orientation_adjudicated"]) == (True, adj)
    links, _audit = load_bridge_links(bridge)
    assert links["800051"] == "900051"  # 入桥
    assert "800051" in load_bridge_swapped(bridge)  # 消费侧按换向翻 H/A 与让球

    # 撤销裁决（修订链）：回到按名字判
    ib.record_adjudication(
        rconn,
        subject="800051",
        kind="catalog_orientation",
        decision="withdraw",
        reason="复核后撤回",
        evidence_ref="recheck",
        decided_by="user",
        supersedes=adj,
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800051")
    meta = json.loads(str(row["meta"]))
    assert row["score_check"] == "mismatch"
    assert "orientation_swap" not in meta
    assert "orientation_adjudicated" not in meta
    rconn.close()


def _ledger_v11_conn() -> sqlite3.Connection:
    """v11 形态的研究库（v9 建的旧 CHECK），裁决账里带一条修订链。"""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    db._apply_chain(conn, db.RESEARCH_MIGRATIONS[:11])
    conn.executemany(
        "INSERT INTO jc_identity_adjudications (id, subject, kind, decision, sid,"
        " reason, evidence_ref, decided_by, decided_at, supersedes)"
        " VALUES (?, ?, ?, ?, NULL, 'r', 'e', 'me', ?, ?)",
        [
            (1, "900001", "catalog_link", "force_link", "2026-01-01", None),
            (2, "900001", "catalog_link", "withdraw", "2026-01-02", 1),
        ],
    )
    conn.commit()
    return conn


def _assert_ledger_untouched(conn: sqlite3.Connection) -> None:
    assert (
        conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 11
    )
    rows = conn.execute(
        "SELECT id, subject, decision, supersedes FROM jc_identity_adjudications"
        " ORDER BY id"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (1, "900001", "force_link", None),
        (2, "900001", "withdraw", 1),
    ]
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM jc_identity_adjudications WHERE id = 2")


@pytest.mark.parametrize(
    ("setup", "teardown", "named"),
    [
        (
            "CREATE VIEW led_v AS SELECT id FROM jc_identity_adjudications",
            "DROP VIEW led_v",
            "led_v",
        ),
        (
            "CREATE TRIGGER ledger_custom BEFORE UPDATE ON jc_identity_adjudications"
            " BEGIN SELECT 1; END",
            "DROP TRIGGER ledger_custom",
            "ledger_custom",
        ),
    ],
)
def test_research_v12_refuses_to_rebuild_over_foreign_schema_state(
    setup: str, teardown: str, named: str
) -> None:
    """v12 预检：有视图引用裁决账、或账上有本模块之外建的触发器/索引时，任何
    DDL 之前具名报错——RENAME 会在旧表已删后撞上视图，库外对象会随旧表被
    静默丢弃。原表、行、触发器原样；障碍移除后同一库可正常升级。"""
    conn = _ledger_v11_conn()
    conn.execute(setup)
    with pytest.raises(RuntimeError, match=named):
        db._apply_chain(conn, db.RESEARCH_MIGRATIONS)
    _assert_ledger_untouched(conn)
    conn.execute(teardown)
    db._apply_chain(conn, db.RESEARCH_MIGRATIONS)
    assert db.migrate_research(conn) == len(db.RESEARCH_MIGRATIONS)
    assert [
        tuple(r)
        for r in conn.execute(
            "SELECT id, decision, supersedes FROM jc_identity_adjudications ORDER BY id"
        )
    ] == [(1, "force_link", None), (2, "withdraw", 1)]
    conn.close()


def test_research_v12_refuses_dangling_supersedes() -> None:
    """外键关闭期间混入的悬空 supersedes：搬行会撞外键——预检先具名报错，原表原样。"""
    conn = sqlite3.connect(":memory:")  # 外键默认关闭
    conn.row_factory = sqlite3.Row
    db._apply_chain(conn, db.RESEARCH_MIGRATIONS[:11])
    conn.execute(
        "INSERT INTO jc_identity_adjudications (id, subject, kind, decision,"
        " reason, evidence_ref, decided_by, decided_at, supersedes)"
        " VALUES (1, 's', 'xg_pending', 'defer', 'r', 'e', 'me', 't', 999)"
    )
    conn.commit()
    with pytest.raises(RuntimeError, match="外键违例"):
        db._apply_chain(conn, db.RESEARCH_MIGRATIONS)
    assert (
        conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 11
    )
    assert (
        conn.execute("SELECT count(*) FROM jc_identity_adjudications").fetchone()[0]
        == 1
    )
    conn.close()


def test_ledger_supersedes_index_after_fresh_chain_and_upgrade() -> None:
    """supersedes 是自引用外键的子键：建索引后 DROP 的隐式 DELETE 与生效裁决的
    关联探测才走索引（否则外键开启下逐行全表扫描、持写锁）。"""
    fresh = sqlite3.connect(":memory:")
    fresh.row_factory = sqlite3.Row
    db.migrate_research(fresh)
    upgraded = _ledger_v11_conn()
    db._apply_chain(upgraded, db.RESEARCH_MIGRATIONS)
    for conn in (fresh, upgraded):
        plan = " ".join(
            str(row[3])
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM jc_identity_adjudications"
                " WHERE supersedes = ?",
                (1,),
            )
        )
        assert "idx_adjudications_supersedes" in plan
    conn.close()
    fresh.close()


def _mirrored_fixture(
    root: Path, *, jc_score: str, home_goals: int, away_goals: int
) -> tuple[CorpusStore, duckdb.DuckDBPyConnection, sqlite3.Connection, Path]:
    """名字同序的一场（竞彩 甲队–乙队 = 源T 甲队–乙队），比分由参数给。"""
    store = CorpusStore(root / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900061",
        home="甲队",
        away="乙队",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=home_goals,
        away_goals=away_goals,
    )
    seed_jc(
        store,
        "800061",
        home="甲队",
        away="乙队",
        league="瑞超",
        home_id=91,
        away_id=92,
        dates=["2026-05-17"],
        score=jc_score,
    )
    bridge = root / "research.db"
    rconn = db.connect_research(bridge)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    return store, duck_con, rconn, bridge


def _confirm_orientation(rconn: sqlite3.Connection, subject: str = "800061") -> int:
    return ib.record_adjudication(
        rconn,
        subject=subject,
        kind=ib.KIND_CATALOG_ORIENTATION,
        decision="confirm",
        reason="盘口/赛果帧与源T 顺序相反（已核实）",
        evidence_ref="test",
        decided_by="user",
    )


def test_orientation_ruling_is_not_applied_when_the_row_contradicts_it(
    tmp_path: Path,
) -> None:
    """subject 录错时的护栏：名字同向且同比分（非对称）相符的行——名字与赛果
    都否认换向——方向裁决不施加，留 orientation_conflict 待复核，行保持原样
    （仍入 HHAD 桥、不翻）。对称比分在哪个方向都相符，不构成矛盾：以裁决为准。"""
    from goalx_backend.data.jc_hhad_features import load_bridge_sets

    store, duck_con, rconn, bridge = _mirrored_fixture(
        tmp_path, jc_score="1:0", home_goals=1, away_goals=0
    )
    _confirm_orientation(rconn)
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800061")
    meta = json.loads(str(row["meta"]))
    assert report["adjudicated_rows"] == 0
    assert (row["score_check"], row["strict"]) == ("ok", 1)
    assert meta["orientation_conflict"] is True
    assert "orientation_swap" not in meta
    links, swapped, _audit = load_bridge_sets(bridge)
    assert (links["800061"], "800061" in swapped) == ("900061", False)
    rconn.close()

    store, duck_con, rconn, _bridge = _mirrored_fixture(
        tmp_path / "symmetric", jc_score="1:1", home_goals=1, away_goals=1
    )
    adj = _confirm_orientation(rconn)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    row = v2row(rconn, "800061")
    meta = json.loads(str(row["meta"]))
    assert (row["score_check"], meta["orientation_swap"]) == ("ok", True)
    assert meta["orientation_adjudicated"] == adj
    rconn.close()


def test_orientation_ruling_needs_a_linked_subject_and_counts_rows(
    tmp_path: Path,
) -> None:
    """落账护栏：方向裁决的对象须是身份面里已链的官方 ID（录错的 subject 当场
    拒绝）。adjudicated_rows 是被裁决改动的**行数**：同一行叠加链撤除只计一次；
    名字本就反序的行，方向裁决只是背书、不另计；撤链的 miss 行不带方向标记。"""
    from goalx_backend.data.jc_hhad_features import load_bridge_sets

    store, duck_con, rconn, _bridge = _mirrored_fixture(
        tmp_path, jc_score="0:1", home_goals=1, away_goals=0
    )
    with pytest.raises(ValueError, match="已链的官方 ID"):
        _confirm_orientation(rconn, subject="000000")
    _confirm_orientation(rconn)
    ib.record_adjudication(
        rconn,
        subject="800061",
        kind=ib.KIND_CATALOG_LINK,
        decision="withdraw",
        reason="撤链",
        evidence_ref="test",
        decided_by="user",
    )
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    assert report["adjudicated_rows"] == 1
    row = v2row(rconn, "800061")
    assert (row["status"], row["sid"]) == ("miss", None)
    stale = {"orientation_swap", "orientation_adjudicated"}
    assert not stale & set(json.loads(str(row["meta"])))
    rconn.close()

    # 名字本就反序：按名字已判换向，方向裁决只是背书
    names_reversed = tmp_path / "names-reversed"
    store = CorpusStore(names_reversed / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900062",
        home="乙队",
        away="甲队",
        kickoff="2026-05-17 20:00:00",
        league="瑞典超",
        home_goals=0,
        away_goals=1,
    )
    seed_jc(
        store,
        "800062",
        home="甲队",
        away="乙队",
        league="瑞超",
        home_id=91,
        away_id=92,
        dates=["2026-05-17"],
        score="1:0",
    )
    bridge = names_reversed / "research.db"
    rconn = db.connect_research(bridge)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    # v9 起名字反序的行由反向探针自动链入（meta.reversed_neutral）；这里再叠一条
    # 人工强制链——强制链把 method/tier 改写成人工口径，本身计一次改行
    ib.record_adjudication(
        rconn,
        subject="800062",
        kind=ib.KIND_CATALOG_LINK,
        decision="force_link",
        sid="900062",
        reason="名字互倒的人工强制链",
        evidence_ref="test",
        decided_by="user",
    )
    without = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    adj = _confirm_orientation(rconn, subject="800062")
    endorsed = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    meta = json.loads(str(v2row(rconn, "800062")["meta"]))
    assert (endorsed["adjudicated_rows"], without["adjudicated_rows"]) == (1, 1)
    assert (meta["orientation_swap"], meta["orientation_adjudicated"]) == (True, adj)
    assert "800062" in load_bridge_sets(bridge)[1]
    rconn.close()


def test_adjudication_queue_flags_mirrored_score_conflicts(tmp_path: Path) -> None:
    """待裁队列：名字同向而比分恰好镜像的冲突带 mirrored_score 旗——复核者据此
    分辨「可能是竞彩盘口/赛果帧反序」与普通结算冲突。"""
    from goalx_backend.data import identity_repair

    _store, duck_con, rconn, _bridge = _mirrored_fixture(
        tmp_path, jc_score="0:1", home_goals=1, away_goals=0
    )
    seed_catalog(  # 普通结算冲突：比分不同但不是镜像
        duck_con,
        "900063",
        home="丙队",
        away="丁队",
        kickoff="2026-05-18 20:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=0,
    )
    seed_jc(
        _store,
        "800063",
        home="丙队",
        away="丁队",
        league="瑞超",
        home_id=93,
        away_id=94,
        dates=["2026-05-18"],
        score="2:0",
    )
    ib.materialize_jc_srct_catalog(rconn, _store, duck_con)
    queue = identity_repair.adjudication_queue(rconn)
    assert [
        (item["subject"], item["mirrored_score"])
        for item in queue["settlement_conflict_review"]
    ] == [("800061", True), ("800063", False)]
    rconn.close()


# ---------------------------------------------------------------------------
# 方向审计（票 01 路线 C 第一步）：足彩官方名单序 = 竞彩帧序，进裁决队列


@pytest.mark.parametrize(
    ("home_jc", "away_jc", "pool_orders", "expected"),
    [
        ("新西兰国奥", "法国国奥", [("新西兰国奥", "法国国奥")], "same"),
        ("新西兰国奥", "法国国奥", [("法国国奥", "新西兰国奥")], "reversed"),
        ("洛里昂", "里昂", [("洛里昂", "里昂")], "ambiguous"),
        ("甲队", "乙队", [("丙队", "丁队")], "other"),
        ("甲队", "乙队", [], "absent"),
    ],
)
def test_pool_order_verdict_five_outcomes(
    home_jc: str,
    away_jc: str,
    pool_orders: list[tuple[str, str]],
    expected: str,
) -> None:
    """名单序判定五值：same / reversed / ambiguous（洛里昂–里昂型：两个方向都
    匹配上）/ other（名字比不上）/ absent（该 matchId 不在名单）。"""
    from goalx_backend.data.identity_repair import pool_order_verdict

    assert pool_order_verdict(home_jc, away_jc, pool_orders) == expected


def test_pool_order_verdict_flags_the_known_frame_reversed_match() -> None:
    """真实样本 1026306（2024-07-31 奥运男足）：竞彩名字「新西兰国奥–法国国奥」，
    足彩名单「法国国奥–新西兰国奥」（=帧序，法国 3:0 胜）→ reversed。"""
    from goalx_backend.data.identity_repair import pool_order_verdict

    assert (
        pool_order_verdict("新西兰国奥", "法国国奥", [("法国国奥", "新西兰国奥")])
        == "reversed"
    )


def test_pool_order_verdict_ports_the_research_matching_rules() -> None:
    """匹配规则原样移植研究脚本：norm 去空白/间隔号/连字符/点/括号，缩写包含
    （「荷兰」⊂「荷兰U21」）；空名不判；跨期名单序翻转=ambiguous。脚本在
    docs/plans/srct-identity-followup-20261126/research/pool_census.py。"""
    from goalx_backend.data.identity_repair import pool_order_verdict

    assert (
        pool_order_verdict("黎巴嫩", "澳大利亚", [("黎巴嫩(中)", "澳大利亚")]) == "same"
    )
    assert pool_order_verdict("荷兰U21", "法国U21", [("荷兰", "法国")]) == "same"
    assert pool_order_verdict("荷兰U21", "法国U21", [("法国", "荷兰")]) == "reversed"
    assert pool_order_verdict("", "乙队", [("甲队", "乙队")]) == "other"
    assert (
        pool_order_verdict("甲队", "乙队", [("乙队", "甲队"), ("甲队", "乙队")])
        == "ambiguous"
    )


# (match_id, sid, 竞彩=源T 主客, 竞彩比分, 源T 比分, 名单所列主客；None=不在名单)
_ROSTER_CASES: tuple[
    tuple[str, str, tuple[str, str], str, tuple[int, int], tuple[str, str] | None],
    ...,
] = (
    # 帧反转原型：名字同序 × 比分镜像 × 名单反序
    (
        "800071",
        "900071",
        ("新西兰国奥", "法国国奥"),
        "0:3",
        (3, 0),
        ("法国国奥", "新西兰国奥"),
    ),
    # 行政改判型：名字同序 × 比分镜像，但名单同序（帧正向，不能翻）
    ("800072", "900072", ("甲队", "乙队"), "0:1", (1, 0), ("甲队", "乙队")),
    # 比分对称测不出、名单反序才显形的一类
    ("800073", "900073", ("丙队", "丁队"), "1:1", (1, 1), ("丁队", "丙队")),
    ("800074", "900074", ("戊队", "己队"), "1:1", (1, 1), ("己队", "戊队")),
    ("800075", "900075", ("庚队", "辛队"), "0:3", (3, 0), None),
    ("800076", "900076", ("壬队", "癸队"), "0:1", (1, 0), ("子队", "丑队")),
    ("800077", "900077", ("洛里昂", "里昂"), "1:1", (1, 1), ("洛里昂", "里昂")),
    ("800078", "900078", ("寅队", "卯队"), "2:0", (1, 0), ("寅队", "卯队")),
    ("800079", "900079", ("辰队", "巳队"), "1:1", (1, 1), ("巳队", "辰队")),
    ("800080", "900080", ("午队", "未队"), "0:3", (3, 0), ("未队", "午队")),
    # 双挂两笔（下一行的 800082 同对阵同日）：比分相符，只进双挂族
    ("800081", "900081", ("申队", "酉队"), "3:0", (3, 0), ("申队", "酉队")),
)


def _roster_orders() -> dict[str, list[tuple[str, str]]]:
    """夹具的名单序（pool_match_orders 的形状）。"""
    return {
        match_id: [listed]
        for match_id, _sid, _names, _jc_score, _goals, listed in _ROSTER_CASES
        if listed is not None
    }


def _roster_fixture(
    root: Path,
) -> tuple[CorpusStore, duckdb.DuckDBPyConnection, sqlite3.Connection, Path]:
    """名单序夹具：名字同序的已链对阵各型齐备；研究库落盘（CLI 按路径开）。"""
    store = CorpusStore(root / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    for index, (match_id, sid, names, jc_score, goals, _listed) in enumerate(
        _ROSTER_CASES
    ):
        day = f"2026-05-{17 + index:02d}"
        seed_catalog(
            duck_con,
            sid,
            home=names[0],
            away=names[1],
            kickoff=f"{day} 20:00:00",
            league="瑞典超",
            home_goals=goals[0],
            away_goals=goals[1],
        )
        seed_jc(
            store,
            match_id,
            home=names[0],
            away=names[1],
            league="瑞超",
            home_id=int(sid),
            away_id=int(sid) + 500,
            dates=[day],
            score=jc_score,
        )
    # 双挂：同对阵同日的第二笔竞彩销售认领 900081
    seed_jc(
        store,
        "800082",
        home="申队",
        away="酉队",
        league="瑞超",
        home_id=908,
        away_id=918,
        dates=["2026-05-27"],
        score="3:0",
    )
    bridge = root / "research.db"
    rconn = db.connect_research(bridge)
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    return store, duck_con, rconn, bridge


def test_adjudication_queue_carries_pool_order_and_direction_candidates(
    tmp_path: Path,
) -> None:
    """名单序进队列：结算冲突族每条带 pool_order；reversed 的已链场进
    direction_candidates（含比分对称、靠名单序才显形的 800073）；已裁的按
    「同族或 catalog_link」口径摘除。"""
    from goalx_backend.data import identity_repair
    from goalx_backend.data.identity_repair import _DIRECTION_EVIDENCE

    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    pool_orders = _roster_orders()
    queue = identity_repair.adjudication_queue(rconn, pool_orders=pool_orders)
    assert [
        (c["subject"], c["mirrored_score"], c["pool_order"])
        for c in queue["settlement_conflict_review"]
    ] == [
        ("800071", True, "reversed"),
        ("800072", True, "same"),
        ("800075", True, "absent"),
        ("800076", True, "other"),
        ("800078", False, "same"),
        ("800080", True, "reversed"),
    ]
    candidates = queue["direction_candidates"]
    assert [
        (c["subject"], c["sid"], c["score_check"], c["mirrored_score"])
        for c in candidates
    ] == [
        ("800071", "900071", "mismatch", True),
        ("800073", "900073", "ok", False),
        ("800074", "900074", "ok", False),
        ("800079", "900079", "ok", False),
        ("800080", "900080", "mismatch", True),
    ]
    assert candidates[0] == {
        "subject": "800071",
        "sid": "900071",
        "home_jc": "新西兰国奥",
        "away_jc": "法国国奥",
        "score_check": "mismatch",
        "mirrored_score": True,
        "pool_order": "reversed",
        "pool_listed": [["法国国奥", "新西兰国奥"]],
        "evidence": _DIRECTION_EVIDENCE,
    }

    _confirm_orientation(rconn, subject="800074")  # 方向裁决已生效 → 摘除
    ib.record_adjudication(
        rconn,
        subject="800079",
        kind=ib.KIND_CATALOG_LINK,
        decision="force_link",
        sid="900079",
        reason="链本身已裁（各族共解）",
        evidence_ref="test",
        decided_by="user",
    )
    ib.record_adjudication(
        rconn,
        subject="800080",
        kind="settlement_conflict",
        decision="confirm",
        reason="行政改判与竞彩结算各自为真",
        evidence_ref="test",
        decided_by="user",
    )
    queue = identity_repair.adjudication_queue(rconn, pool_orders=pool_orders)
    assert [c["subject"] for c in queue["settlement_conflict_review"]] == [
        "800071",
        "800072",
        "800075",
        "800076",
        "800078",
    ]
    # 结算冲突裁定只摘同族：方向候选仍在（跨族不摘）
    assert [c["subject"] for c in queue["direction_candidates"]] == [
        "800071",
        "800073",
        "800080",
    ]
    assert [d["sid"] for d in queue["dual_claim_review"]] == ["900081"]

    # 给了名单但没有一场在名单里：每条 absent、无候选
    empty = identity_repair.adjudication_queue(rconn, pool_orders={})
    assert {c["pool_order"] for c in empty["settlement_conflict_review"]} == {"absent"}
    assert empty["direction_candidates"] == []
    rconn.close()


def _record_ruling(
    rconn: sqlite3.Connection,
    subject: str,
    kind: str,
    decision: str,
    *,
    sid: str | None = None,
    supersedes: int | None = None,
    decided_at: str | None = None,
) -> int:
    """落一条裁决（方向摘除口径用例的简写：族与 decision 全开）。"""
    return ib.record_adjudication(
        rconn,
        subject=subject,
        kind=kind,
        decision=decision,
        sid=sid,
        reason="测试裁决",
        evidence_ref="test",
        decided_by="user",
        supersedes=supersedes,
        decided_at=decided_at,
    )


def _direction_subjects(rconn: sqlite3.Connection) -> list[str]:
    """带名单序跑队列，取方向候选的 subject 列表。"""
    from goalx_backend.data import identity_repair

    queue = identity_repair.adjudication_queue(rconn, pool_orders=_roster_orders())
    return [c["subject"] for c in queue["direction_candidates"]]


#: 夹具未裁时的全部方向候选（名单反序的已链场）
_ALL_DIRECTION_SUBJECTS = ["800071", "800073", "800074", "800079", "800080"]

#: 会摘掉方向候选的两族裁决：(族, decision, force_link 须带目标 sid)
_DIRECTION_SETTLING_RULINGS = [
    (ib.KIND_CATALOG_ORIENTATION, "confirm", False),
    (ib.KIND_CATALOG_ORIENTATION, "defer", False),
    (ib.KIND_CATALOG_LINK, "force_link", True),
]


@pytest.mark.parametrize("later_kind", ["settlement_conflict", "xg_pending"])
@pytest.mark.parametrize(("kind", "decision", "with_sid"), _DIRECTION_SETTLING_RULINGS)
def test_direction_candidate_stays_removed_when_another_kind_lands_later(
    tmp_path: Path, kind: str, decision: str, with_sid: bool, later_kind: str
) -> None:
    """S1 (a)：方向候选的摘除口径与物化一致——按族取。方向/链裁决落账后同
    subject 再落一条别族的行（结算冲突、金侧待裁），物化照常施加在先的裁决
    （``load_active_adjudications`` 按族筛），队列不得让已裁的候选重新冒出来。
    修前：沿用「该 subject 最新一条生效行」的判法，别族后落即遮蔽。"""
    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    assert _direction_subjects(rconn) == _ALL_DIRECTION_SUBJECTS
    _record_ruling(
        rconn,
        "800073",
        kind,
        decision,
        sid="900073" if with_sid else None,
        decided_at="2026-01-01T00:00:00+00:00",
    )
    assert "800073" not in _direction_subjects(rconn)

    _record_ruling(rconn, "800073", later_kind, "confirm")
    assert _direction_subjects(rconn) == ["800071", "800074", "800079", "800080"]
    rconn.close()


def test_direction_candidate_stays_removed_after_orientation_withdraw(
    tmp_path: Path,
) -> None:
    """S1 (b)：方向 withdraw（修订 confirm——RUNBOOK 的撤销走法）→ 候选仍被
    摘除：该族任一 decision 的生效行都算人工已裁；其后同 subject 再落别族行
    也不复现。"""
    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    adj = _record_ruling(
        rconn,
        "800074",
        ib.KIND_CATALOG_ORIENTATION,
        "confirm",
        decided_at="2026-01-01T00:00:00+00:00",
    )
    _record_ruling(
        rconn, "800074", ib.KIND_CATALOG_ORIENTATION, "withdraw", supersedes=adj
    )
    assert "800074" not in _direction_subjects(rconn)

    _record_ruling(rconn, "800074", "settlement_conflict", "confirm")
    assert "800074" not in _direction_subjects(rconn)
    rconn.close()


@pytest.mark.parametrize(
    ("kind", "decision", "removed"),
    [
        # (b) 方向族任何 decision 的生效行都摘
        (ib.KIND_CATALOG_ORIENTATION, "confirm", True),
        (ib.KIND_CATALOG_ORIENTATION, "withdraw", True),
        (ib.KIND_CATALOG_ORIENTATION, "defer", True),
        # (c) 动链的 catalog_link 生效才摘（撤链/重接，名单序证据随之消失或重置）
        (ib.KIND_CATALOG_LINK, "force_link", True),
        (ib.KIND_CATALOG_LINK, "withdraw", True),
        # (c') 只记账的 catalog_link：物化不动行，方向问题原样留着——不摘
        (ib.KIND_CATALOG_LINK, "confirm", False),
        (ib.KIND_CATALOG_LINK, "defer", False),
        # (d) 只有记账族生效：跨族不摘，候选仍在
        ("settlement_conflict", "confirm", False),
        ("dual_claim", "confirm", False),
        ("xg_pending", "confirm", False),
        ("admin_flag", "confirm", False),
    ],
)
def test_direction_candidate_removal_follows_ruling_family(
    tmp_path: Path, kind: str, decision: str, removed: bool
) -> None:
    """S1 (b)(c)(c')(d)：摘除 ⟺ 该 subject 有生效的 catalog_orientation 行（任何
    decision）或**动链**的 catalog_link 行（withdraw / force_link）；catalog_link
    的 confirm / defer 只记账、不动行，不摘；只有记账族（结算冲突/双挂/金侧）
    生效时不动。修前 catalog_link 不看 decision，一条 defer 就摘。"""
    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    _record_ruling(
        rconn,
        "800073",
        kind,
        decision,
        sid="900073" if decision == "force_link" else None,
    )
    assert ("800073" in _direction_subjects(rconn)) is (not removed)
    rconn.close()


def test_direction_candidate_survives_bookkeeping_only_catalog_link_rulings(
    tmp_path: Path,
) -> None:
    """方向候选的 catalog_link 摘除口径与物化对齐：confirm / defer 在物化里只
    记账、不动行——落了它们，方向族仍没有任何生效裁决，候选不得从队列消失
    （修前一条 defer 就把候选摘掉，而名单序指出的问题原样留着）。withdraw 动
    链，才摘。"""
    store, duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    assert _direction_subjects(rconn) == _ALL_DIRECTION_SUBJECTS

    for subject, decision in (("800073", "defer"), ("800074", "confirm")):
        _record_ruling(rconn, subject, ib.KIND_CATALOG_LINK, decision)
    assert _direction_subjects(rconn) == _ALL_DIRECTION_SUBJECTS
    # 物化同样只记账：两场仍是原样的已链行，没有被裁决改动的行
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con, force=True)
    assert report["adjudicated_rows"] == 0
    assert [
        (v2row(rconn, subject)["status"], v2row(rconn, subject)["sid"])
        for subject in ("800073", "800074")
    ] == [("linked", "900073"), ("linked", "900074")]
    assert _direction_subjects(rconn) == _ALL_DIRECTION_SUBJECTS

    _record_ruling(rconn, "800079", ib.KIND_CATALOG_LINK, "withdraw")
    assert _direction_subjects(rconn) == ["800071", "800073", "800074", "800080"]
    rconn.close()


#: 证据矛盾型的名单序：800061 名字同序（竞彩 甲队–乙队 = 源T 甲队–乙队）× 非对称
#: 比分相符（1:0）× 名单反序。对它落方向 confirm 会被物化拒施——名字与赛果
#: 都否认换向
_CONTRADICTED_ORDERS: dict[str, list[tuple[str, str]]] = {"800061": [("乙队", "甲队")]}


def _refused_orientation_fixture(
    tmp_path: Path,
) -> tuple[CorpusStore, duckdb.DuckDBPyConnection, sqlite3.Connection, int]:
    """名字同序 × 非对称比分相符的一场，落一条被物化拒施的方向裁决并重建。

    返回 (store, duck_con, rconn, 被拒施的裁决行 id)；行上带
    ``meta.orientation_conflict``。
    """
    store, duck_con, rconn, _bridge = _mirrored_fixture(
        tmp_path, jc_score="1:0", home_goals=1, away_goals=0
    )
    ruling = _confirm_orientation(rconn)
    report = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    assert report["adjudicated_rows"] == 0  # 物化拒施：行原样
    meta = json.loads(str(v2row(rconn, "800061")["meta"]))
    assert meta["orientation_conflict"] is True
    return store, duck_con, rconn, ruling


def test_orientation_conflicts_are_listed_as_a_read_only_family(
    tmp_path: Path,
) -> None:
    """方向裁决被物化拒施的已链行进只读族 ``orientation_conflicts``。

    修前对证据矛盾的行落 confirm：它因「已裁」从 ``direction_candidates``
    摘除，而裁决没生效、行上只留着 ``meta.orientation_conflict``——队列里
    再无读口（裁了就消失）。本族只读：不被任何裁决摘除，方向裁决撤回并
    重建后旗消失才离开；只在给了名单序时出现（不给时输出仍是旧五个键）。"""
    from goalx_backend.data import identity_repair
    from goalx_backend.data.identity_repair import _ORIENTATION_CONFLICT_EVIDENCE

    store, duck_con, rconn, ruling = _refused_orientation_fixture(tmp_path)
    queue = identity_repair.adjudication_queue(rconn, pool_orders=_CONTRADICTED_ORDERS)
    assert queue["direction_candidates"] == []  # 方向族已裁：离开方向候选
    assert queue["orientation_conflicts"] == [
        {
            "subject": "800061",
            "sid": "900061",
            "home_jc": "甲队",
            "away_jc": "乙队",
            "score_check": "ok",
            "orientation_ruling_id": ruling,
            "pool_order": "reversed",
            "evidence": _ORIENTATION_CONFLICT_EVIDENCE,
        }
    ]
    assert "orientation_conflicts" not in identity_repair.adjudication_queue(rconn)

    # 只读：再落别族裁决不摘
    _record_ruling(rconn, "800061", "settlement_conflict", "defer")
    queue = identity_repair.adjudication_queue(rconn, pool_orders=_CONTRADICTED_ORDERS)
    assert [c["subject"] for c in queue["orientation_conflicts"]] == ["800061"]

    # 方向裁决撤回并重建：旗消失，条目离开；方向族有生效行（withdraw），仍已裁
    _record_ruling(
        rconn, "800061", ib.KIND_CATALOG_ORIENTATION, "withdraw", supersedes=ruling
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    queue = identity_repair.adjudication_queue(rconn, pool_orders=_CONTRADICTED_ORDERS)
    assert (queue["orientation_conflicts"], queue["direction_candidates"]) == ([], [])
    rconn.close()


def test_orientation_conflict_leaves_when_the_link_is_withdrawn(
    tmp_path: Path,
) -> None:
    """只读族的离开条件是行本身变了：链被撤（catalog_link withdraw）并重建后
    不再是已链行，方向标记随链剥除，条目离开；方向候选也不因这条链裁决复现。"""
    from goalx_backend.data import identity_repair

    store, duck_con, rconn, _ruling = _refused_orientation_fixture(tmp_path)
    queue = identity_repair.adjudication_queue(rconn, pool_orders=_CONTRADICTED_ORDERS)
    assert [c["subject"] for c in queue["orientation_conflicts"]] == ["800061"]

    _record_ruling(rconn, "800061", ib.KIND_CATALOG_LINK, "withdraw")
    ib.materialize_jc_srct_catalog(rconn, store, duck_con)
    queue = identity_repair.adjudication_queue(rconn, pool_orders=_CONTRADICTED_ORDERS)
    assert (queue["orientation_conflicts"], queue["direction_candidates"]) == ([], [])
    rconn.close()


def _queue_families_of(rconn: sqlite3.Connection, subject: str) -> set[str]:
    """该 subject 此刻在队列的哪些族里出证（带名单序跑；名单序不改既有三族）。"""
    from goalx_backend.data import identity_repair

    queue = identity_repair.adjudication_queue(rconn, pool_orders=_roster_orders())
    present: set[str] = set()
    if any(c["subject"] == subject for c in queue["settlement_conflict_review"]):
        present.add("settlement_conflict_review")
    if any(
        c["subject"] == subject
        for group in queue["dual_claim_review"]
        for c in group["claims"]
    ):
        present.add("dual_claim_review")
    if any(g["subject"] == subject for g in queue["gold_pending"]):
        present.add("gold_pending")
    if any(c["subject"] == subject for c in queue["direction_candidates"]):
        present.add("direction_candidates")
    return present


#: 「已裁后被别族行遮蔽」用例：(队列里的族键, subject, 本族 kind, 之后落的别族 kind)。
#: 每个族配两种后落的别族行（含记账族），后落行取 defer（记账形态）。
_SHADOWED_DECIDED_CASES = [
    ("settlement_conflict_review", "800072", "settlement_conflict", "xg_pending"),
    (
        "settlement_conflict_review",
        "800072",
        "settlement_conflict",
        ib.KIND_CATALOG_ORIENTATION,
    ),
    ("dual_claim_review", "800082", "dual_claim", "xg_pending"),
    ("dual_claim_review", "800082", "dual_claim", "settlement_conflict"),
    ("gold_pending", "1915276", "xg_pending", "admin_flag"),
    ("gold_pending", "1915276", "xg_pending", "dual_claim"),
    (
        "direction_candidates",
        "800073",
        ib.KIND_CATALOG_ORIENTATION,
        "settlement_conflict",
    ),
    ("direction_candidates", "800073", ib.KIND_CATALOG_ORIENTATION, "xg_pending"),
]


@pytest.mark.parametrize(
    ("family", "subject", "kind", "later_kind"), _SHADOWED_DECIDED_CASES
)
def test_decided_item_stays_removed_when_another_kind_lands_later(
    tmp_path: Path, family: str, subject: str, kind: str, later_kind: str
) -> None:
    """四族统一的摘除口径：某族已有生效裁决之后，同 subject 再落一条别族的
    行（含记账族），该族已裁项继续被摘除。修前：结算冲突/双挂/金侧三族沿用
    「该 subject 最新一条生效行」的判法，别族后落即遮蔽，已裁项重新回到
    队列（方向族上一轮已按族取）。"""
    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    assert family in _queue_families_of(rconn, subject)  # 未裁：在队列里
    _record_ruling(
        rconn, subject, kind, "confirm", decided_at="2026-01-01T00:00:00+00:00"
    )
    assert family not in _queue_families_of(rconn, subject)  # 本族裁决：摘

    _record_ruling(rconn, subject, later_kind, "defer")
    assert family not in _queue_families_of(rconn, subject)  # 别族后落：继续摘
    rconn.close()


#: 既有三族在夹具里的代表项：(队列里的族键, subject, 本族 kind)
_LEGACY_FAMILY_CASES = [
    ("settlement_conflict_review", "800072", "settlement_conflict"),
    ("dual_claim_review", "800082", "dual_claim"),  # 双挂组 900081 的一笔 claim
    ("gold_pending", "1915276", "xg_pending"),
]


#: 矩阵用的单条裁决 (kind, decision)：各族取 defer（任一 decision 都算已裁；
#: 方向 confirm 还要求对象已链，金侧 sid 不满足），链族三个 decision 各取一条
#: （force_link 带目标 sid；confirm / defer 只记账——对既有三族仍是对链本身的
#: 裁定，照摘：方向候选的「只认动链」口径不外溢到这三族）
_LEGACY_MATRIX_RULINGS: list[tuple[str, str]] = [
    (kind, "defer") for kind in ib.ADJUDICATION_KINDS if kind != ib.KIND_CATALOG_LINK
]
_LEGACY_MATRIX_RULINGS += [
    (ib.KIND_CATALOG_LINK, "force_link"),
    (ib.KIND_CATALOG_LINK, "withdraw"),
    (ib.KIND_CATALOG_LINK, "confirm"),
    (ib.KIND_CATALOG_LINK, "defer"),
]


@pytest.mark.parametrize(("ruling_kind", "decision"), _LEGACY_MATRIX_RULINGS)
@pytest.mark.parametrize(("family", "subject", "own_kind"), _LEGACY_FAMILY_CASES)
def test_legacy_family_removal_follows_ruling_family(
    tmp_path: Path,
    family: str,
    subject: str,
    own_kind: str,
    ruling_kind: str,
    decision: str,
) -> None:
    """既有三族与方向族同款矩阵：摘除 ⟺ 该 subject 有本族生效行（任何
    decision）或有生效的 catalog_link 行（链裁决是各族共解）；只有别族生效
    时不摘。"""
    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    _record_ruling(
        rconn,
        subject,
        ruling_kind,
        decision,
        sid=subject if decision == "force_link" else None,
    )
    settled = ruling_kind in (own_kind, ib.KIND_CATALOG_LINK)
    assert (family in _queue_families_of(rconn, subject)) is (not settled)
    rconn.close()


def test_families_decided_independently_and_roster_does_not_leak(
    tmp_path: Path,
) -> None:
    """四族各看各族的生效行，给了名单序也不外溢：方向裁决不摘结算冲突族，
    结算冲突裁决也不摘方向候选；给了名单序，除冲突条目添的 pool_order 字段
    外，结算冲突/双挂/金侧三族与不给名单序时相同。"""
    from goalx_backend.data import identity_repair

    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    # 800071（结算冲突 × 名单反序）：只落方向裁决 → 冲突族留着，方向候选摘
    _record_ruling(rconn, "800071", ib.KIND_CATALOG_ORIENTATION, "confirm")
    # 800080（同型）：只落结算冲突裁决 → 冲突族摘，方向候选留着
    _record_ruling(rconn, "800080", "settlement_conflict", "confirm")
    # 双挂：任一 claim 的同族裁决摘整组；金侧钉死位：同族裁决摘
    _record_ruling(rconn, "800082", "dual_claim", "confirm")
    _record_ruling(rconn, "1915276", "xg_pending", "confirm")
    with_roster = identity_repair.adjudication_queue(
        rconn, pool_orders=_roster_orders()
    )
    legacy = identity_repair.adjudication_queue(rconn)

    def _legacy_families(queue: dict[str, Any]) -> dict[str, Any]:
        """既有四键的规范化视图（名单序只给冲突条目添 pool_order 字段，剥掉再比）。"""
        conflicts = [
            {k: v for k, v in c.items() if k != "pool_order"}
            for c in queue["settlement_conflict_review"]
        ]
        return {
            **{k: queue[k] for k in ("dual_claim_review", "gold_pending", "channel")},
            "settlement_conflict_review": conflicts,
        }

    # 给了名单序才出现的两个族：方向候选 + 方向裁决被拒施的只读族
    assert set(with_roster) == set(legacy) | {
        "direction_candidates",
        "orientation_conflicts",
    }
    assert _legacy_families(with_roster) == _legacy_families(legacy)
    assert [c["subject"] for c in legacy["settlement_conflict_review"]] == [
        "800071",
        "800072",
        "800075",
        "800076",
        "800078",
    ]
    assert legacy["dual_claim_review"] == []
    assert [g["subject"] for g in legacy["gold_pending"]] == ["2995512", "2233252"]
    assert [c["subject"] for c in with_roster["direction_candidates"]] == [
        "800073",
        "800074",
        "800079",
        "800080",
    ]
    rconn.close()


def test_adjudication_queue_without_pool_orders_keeps_legacy_shape(
    tmp_path: Path,
) -> None:
    """向后兼容：不给 pool_orders（缺省或显式 None）时不评方向，输出形状与
    接入前一致——旧五键之外只多恒在的 league_free_epoch_review（v9 开球纪元门
    的待裁族，本夹具无此行故为空），冲突条目不带 pool_order。已裁项不再被别族
    行遮蔽后复现是四族统一口径带来的唯一行为变化，见遮蔽用例。"""
    from goalx_backend.data import identity_repair

    _store, _duck_con, rconn, _bridge = _roster_fixture(tmp_path)
    implicit = identity_repair.adjudication_queue(rconn)
    explicit = identity_repair.adjudication_queue(rconn, pool_orders=None)
    assert list(implicit) == [
        "generated_at",
        "settlement_conflict_review",
        "dual_claim_review",
        "gold_pending",
        "league_free_epoch_review",
        "cross_label_review",
        "channel",
    ]
    assert implicit["league_free_epoch_review"] == []
    assert implicit["cross_label_review"] == []
    assert implicit["settlement_conflict_review"]  # 夹具确有冲突族可比
    for conflict in implicit["settlement_conflict_review"]:
        assert list(conflict) == [
            "subject",
            "sid",
            "home_jc",
            "away_jc",
            "score_check",
            "mirrored_score",
            "evidence",
        ]
    del implicit["generated_at"]
    del explicit["generated_at"]
    assert implicit == explicit
    rconn.close()


#: 夹具的结算冲突族及其名单序 (subject, pool_order)
_CONFLICT_POOL_ORDERS = [
    ("800071", "reversed"),
    ("800072", "same"),
    ("800075", "absent"),
    ("800076", "other"),
    ("800078", "same"),
    ("800080", "reversed"),
]


def _roster_run_db(root: Path) -> Path:
    """把夹具名单落进一个运行库（官方采集器的行形状：infohubMatchId + 空欧赔）。"""
    from goalx_backend.data import pool as pool_store

    run_db = root / "goalx.db"
    conn = db.connect(run_db)
    db.migrate(conn)
    pid = pool_store.upsert_pool_period(
        conn, "ttt14", "26156", "2026-11-02T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(
        conn,
        pid,
        [
            pool_store.PoolMatchInput(
                match_seq=seq,
                source_match_id=match_id,
                league="奥运男足",
                kickoff_utc="2026-07-31T10:00:00+00:00",
                home_team=listed[0],
                away_team=listed[1],
                euro_odds=(None, None, None),
            )
            for seq, (match_id, _sid, _n, _jc, _g, listed) in enumerate(
                _ROSTER_CASES, start=1
            )
            if listed is not None
        ],
    )
    conn.commit()
    conn.close()
    return run_db


def test_identity_adjudicate_queue_cli_carries_pool_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """CLI --queue：名单序经编排层取自运行库（只读）——输出带 pool_order 与
    direction_candidates；运行库不被写。"""
    from goalx_backend import cli

    _store, _duck_con, rconn, bridge = _roster_fixture(tmp_path)
    rconn.close()
    run_db = _roster_run_db(tmp_path)
    monkeypatch.setenv("GOALX_DB_PATH", str(run_db))
    monkeypatch.setenv("GOALX_RESEARCH_DB_PATH", str(bridge))
    fingerprint = (run_db.stat().st_size, run_db.stat().st_mtime_ns)

    assert cli.main(["identity-adjudicate", "--queue", "--db", str(bridge)]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert [
        (c["subject"], c["pool_order"]) for c in payload["settlement_conflict_review"]
    ] == _CONFLICT_POOL_ORDERS
    assert [c["subject"] for c in payload["direction_candidates"]] == (
        _ALL_DIRECTION_SUBJECTS
    )
    assert (run_db.stat().st_size, run_db.stat().st_mtime_ns) == fingerprint


def test_identity_adjudication_queue_settings_cover_both_databases(
    tmp_path: Path,
) -> None:
    """编排层 ``settings`` 注入口不留半截：注入的 Settings 同时定运行库（名单
    序）与研究库（队列本体），两库都不回落全局配置；显式 ``research_db``
    仍优先于 Settings 里的研究库路径（CLI 的 ``--db`` 走这条）。"""
    from goalx_backend import tasks
    from goalx_backend.config import Settings

    _store, _duck_con, rconn, bridge = _roster_fixture(tmp_path)
    rconn.close()
    run_db = _roster_run_db(tmp_path)
    settings = Settings(db_path=run_db, research_db_path=bridge)

    injected = tasks.identity_adjudication_queue(settings=settings)

    assert [
        (c["subject"], c["pool_order"]) for c in injected["settlement_conflict_review"]
    ] == _CONFLICT_POOL_ORDERS
    assert [c["subject"] for c in injected["direction_candidates"]] == (
        _ALL_DIRECTION_SUBJECTS
    )
    overridden = tasks.identity_adjudication_queue(
        research_db=str(bridge),
        settings=Settings(db_path=run_db, research_db_path=tmp_path / "unused.db"),
    )
    del injected["generated_at"]
    del overridden["generated_at"]
    assert overridden == injected
