"""研究目录 v10（quant-data-repair 票 02 第三批）：跨标签链须有独立赛事阶段证据。

脚手架同 test_jc_srct_census（内存 day_catalog + tmp CorpusStore bronze +
内存研究库）。登记表 ``JC_LEAGUE_FAMILIES`` 之外的 (竞彩标签, 源T 标签) 对不再
凭比分相符给 strict，落 ``ambiguous`` + ``cross_label_unverified`` 进裁决队列。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb

from goalx_backend import db
from goalx_backend.data import jc_srct_identity as ib
from goalx_backend.data.corpus_store import CorpusStore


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
    stage: str | None = "league",
) -> None:
    con.execute(
        "INSERT INTO day_catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
        [
            sid,
            league,
            kickoff,
            home,
            away,
            home_goals,
            away_goals,
            stage,
            kickoff[:10],
            kickoff[:10],
        ],
    )


def seed_jc(
    store: CorpusStore,
    match_id: str,
    *,
    home: str,
    away: str,
    league: str,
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
                        "homeTeamId": 1,
                        "awayTeamId": 2,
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


def row(conn: sqlite3.Connection, match_id: str) -> sqlite3.Row:
    got = conn.execute(
        "SELECT * FROM jc_srct_catalog WHERE jc_match_id = ?", (match_id,)
    ).fetchone()
    assert got is not None
    return got


def meta_of(conn: sqlite3.Connection, match_id: str) -> dict[str, Any]:
    return json.loads(str(row(conn, match_id)["meta"]))


def _corpus(tmp_path: Path) -> CorpusStore:
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    return store


# ---------------------------------------------------------------------------
# 门：跨标签链的独立赛事阶段证据


def test_face_version_is_v10() -> None:
    assert ib.FACE_VERSION_V2 == "jc_srct_catalog_v10"
    # 登记表内容入指纹：显式改表而忘 --full 不再被 noop 遮蔽（词表批事故温床）
    universe = [ib.UniverseMatch("s", "英超", "a", "b", "2026-27", "2026-08-01", 1, 0)]
    fingerprint = json.loads(ib._input_fingerprint("1:2", universe, "2026-08-01"))
    assert set(fingerprint) >= {"face_version", "league_vocab", "league_families"}


def test_registered_cross_label_link_is_strict_on_family_evidence(
    tmp_path: Path,
) -> None:
    """登记表内的 (竞彩标签, 源T 标签) 对 + stage 相符 = 独立赛事阶段证据：直链
    （tier1/2 league_free）不再只靠比分——无效场次（无比分）也 strict；比分
    不符仍不放行（独立赛果与链矛盾）。meta 留赛事族关系。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2364877",
        home="比利时",
        away="瑞典",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
        home_goals=1,
        away_goals=1,
    )
    # 比利时—瑞典：欧足联确认半场中止按 1–1 计、竞彩判无效（研究实证的反例）
    seed_jc(
        store,
        "1021301",
        home="比利时",
        away="瑞典",
        league="欧预赛",
        dates=["2023-10-16"],
        score="无效场次",
        settled=False,
    )
    seed_jc(
        store,
        "1021302",
        home="瑞典",
        away="比利时",
        league="欧预赛",
        dates=["2023-10-16"],
        score="1:1",
    )
    seed_catalog(
        duck_con,
        "2364878",
        home="瑞典",
        away="比利时",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
        home_goals=1,
        away_goals=2,
    )
    # 登记表外、比分却相符：不再凭比分给 strict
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
        dates=["2026-05-17"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)

    void = row(rconn, "1021301")
    assert (void["status"], void["sid"], void["strict"]) == ("linked", "2364877", 1)
    assert void["score_check"] == "unavailable"
    assert void["confirmed_at"] is not None  # 首次满足 strict 自本次构建起算
    assert meta_of(rconn, "1021301")["league_free"] is True
    assert meta_of(rconn, "1021301")["league_family"] == "qualifier"

    mismatch = row(rconn, "1021302")
    assert (mismatch["status"], mismatch["strict"], mismatch["score_check"]) == (
        "linked",
        0,
        "mismatch",
    )
    assert mismatch["confirmed_at"] is None

    unregistered = row(rconn, "800002")
    assert (unregistered["status"], unregistered["cause"], unregistered["sid"]) == (
        "ambiguous",
        ib.CAUSE_CROSS_LABEL_UNVERIFIED,
        None,
    )
    assert unregistered["strict"] is None
    assert unregistered["confirmed_at"] is None
    meta = meta_of(rconn, "800002")
    assert meta["candidates"] == ["900002"]
    assert meta["cross_label"] == [
        {
            "sid": "900002",
            "league_jc": "瑞超",
            "league_srct": "瑞典女超",
            "stage": "league",
            "drift_days": 0,
            "reason": "unregistered",
        }
    ]
    assert ib.catalog_identity(rconn, "800002") is None  # 候选不进严格读口
    rconn.close()


def test_registered_pair_with_wrong_stage_is_unverified(tmp_path: Path) -> None:
    """登记表登记的是该标签的阶段；源T 行的 stage 列与之不符=阶段证据对不上。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2364877",
        home="比利时",
        away="瑞典",
        kickoff="2023-10-17 02:45:00",
        league="欧洲杯",
        stage="main",
    )
    seed_jc(
        store,
        "1021301",
        home="比利时",
        away="瑞典",
        league="欧预赛",
        dates=["2023-10-16"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)
    got = row(rconn, "1021301")
    assert (got["status"], got["cause"]) == (
        "ambiguous",
        ib.CAUSE_CROSS_LABEL_UNVERIFIED,
    )
    assert meta_of(rconn, "1021301")["cross_label"][0]["reason"] == "stage_mismatch"
    rconn.close()


def test_variant_replay_cross_label_needs_registered_family() -> None:
    """变体回放（tier4）没有联赛腿：登记表外同样降 ``cross_label_unverified``，
    登记表内保留链并留赛事族关系（strict 仍须比分相符，口径不变）。"""
    index = ib.UniverseIndex.build(
        iter(
            [
                ib.UniverseMatch(
                    "900002",
                    "瑞典女超",
                    "a",
                    "b",
                    "2025-26",
                    "2026-05-17",
                    None,
                    None,
                ),
                ib.UniverseMatch(
                    "2364877",
                    "欧洲杯",
                    "c",
                    "d",
                    "2023-24",
                    "2023-10-17",
                    1,
                    1,
                    stage="league",
                ),
            ]
        )
    )
    women = ib.JcMatch(
        match_id="800002",
        league_jc="瑞超",
        league_targets=ib.league_targets("瑞超"),
        home="a",
        away="b",
        home_team_id=1,
        away_team_id=2,
        last_change="2026-05-17",
        season="2025-26",
        score="2:1",
        is_cancel=0,
    )
    outcome = ib.LinkOutcome(
        ib.STATUS_LINKED, sid="900002", method=ib.METHOD_VARIANT_DAY
    )
    gated = ib._cross_label_gate(women, index, outcome)
    assert (gated.status, gated.cause, gated.candidates) == (
        ib.STATUS_AMBIGUOUS,
        ib.CAUSE_CROSS_LABEL_UNVERIFIED,
        ("900002",),
    )
    qualifier = ib.JcMatch(
        match_id="1021301",
        league_jc="欧预赛",
        league_targets=ib.league_targets("欧预赛"),
        home="c",
        away="d",
        home_team_id=1,
        away_team_id=2,
        last_change="2023-10-16",
        season="2023-24",
        score="2:1",
        is_cancel=0,
    )
    kept = ib._cross_label_gate(
        qualifier,
        index,
        ib.LinkOutcome(ib.STATUS_LINKED, sid="2364877", method=ib.METHOD_VARIANT_DAY),
    )
    assert (kept.status, kept.sid, kept.meta_extra) == (
        ib.STATUS_LINKED,
        "2364877",
        {ib.META_LEAGUE_FAMILY: "qualifier"},
    )
    # 同标签链原样通过、不添 meta
    same = ib.UniverseMatch(
        "s1", "欧洲杯", "c", "d", "2023-24", "2023-10-17", 1, 1, stage="league"
    )
    index.absorb_full(iter([same]))
    scoped = ib.JcMatch(
        match_id="x",
        league_jc="欧洲杯",
        league_targets=ib.league_targets("欧洲杯"),
        home="c",
        away="d",
        home_team_id=1,
        away_team_id=2,
        last_change="2023-10-16",
        season="2023-24",
        score="2:1",
        is_cancel=0,
    )
    plain = ib.LinkOutcome(ib.STATUS_LINKED, sid="s1", method=ib.METHOD_NAME_DAY)
    assert ib._cross_label_gate(scoped, index, plain) is plain


def test_manual_force_link_is_not_overridden_by_the_gate(tmp_path: Path) -> None:
    """人工强制链恒可入严格消费（spec「尊重人工覆盖」）：登记表外的对经
    force_link 落链，门不施加于它。"""
    store = _corpus(tmp_path)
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
        dates=["2026-05-17"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)
    assert row(rconn, "800002")["status"] == "ambiguous"
    ib.record_adjudication(
        rconn,
        subject="800002",
        kind=ib.KIND_CATALOG_LINK,
        decision="force_link",
        sid="900002",
        reason="人工核实同场",
        evidence_ref="test",
        decided_by="chevy",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con, force=True)
    got = row(rconn, "800002")
    assert (got["status"], got["sid"], got["tier"], got["strict"]) == (
        "linked",
        "900002",
        "manual",
        1,
    )
    rconn.close()


# ---------------------------------------------------------------------------
# 阶段族探针：前向名字键落空时按登记表找阶段/变体标签的行


def test_family_probe_links_neutral_same_order_stage_row(tmp_path: Path) -> None:
    """已证样本 1007206：竞彩「英冠」布伦特福德—斯旺西 2:0，源T 标「英冠附」
    且登记成「布伦特福德(中)」（温布利中立场，同序）——v9 反向探针只查互倒方向，
    v10 阶段族探针按登记表（英冠附 ⊂ 英冠）链上；不收获别名。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2019972",
        home="布伦特福德(中)",
        away="斯旺西",
        kickoff="2021-05-29 22:00:00",
        league="英冠附",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "1007206",
        home="布伦特福德",
        away="斯旺西",
        league="英冠",
        dates=["2021-05-29"],
        score="2:0",
    )
    _report, rconn = build(store, duck_con)
    got = row(rconn, "1007206")
    assert (got["status"], got["sid"], got["method"], got["tier"]) == (
        "linked",
        "2019972",
        "name_day",
        "tier1",
    )
    assert (got["league_srct"], got["home_srct"]) == ("英冠附", "布伦特福德(中)")
    assert got["strict"] == 1
    meta = meta_of(rconn, "1007206")
    assert meta["stage_family"] is True
    assert meta["league_family"] == "stage"
    assert "reversed_neutral" not in meta
    assert "orientation_swap" not in meta  # 球队身份同向
    # 探针不收获别名：带场地标记的源名不得成为该队的名变体
    assert (
        rconn.execute("SELECT count(*) FROM jc_srct_catalog_variants").fetchone()[0]
        == 0
    )
    rconn.close()


def test_family_probe_links_reversed_neutral_stage_row(tmp_path: Path) -> None:
    """互倒方向的中立场阶段行（卢顿(中)—考文垂 对 竞彩 考文垂—卢顿）：链上、
    方向由球队身份判互倒，strict 须换向比分相符。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2391426",
        home="卢顿(中)",
        away="考文垂",
        kickoff="2023-05-27 23:45:00",
        league="英冠附",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(
        store,
        "1019639",
        home="考文垂",
        away="卢顿",
        league="英冠",
        dates=["2023-05-27"],
        score="1:1",
    )
    _report, rconn = build(store, duck_con)
    got = row(rconn, "1019639")
    assert (got["status"], got["sid"], got["strict"]) == ("linked", "2391426", 1)
    meta = meta_of(rconn, "1019639")
    assert meta["stage_family"] is True
    assert meta["reversed_neutral"] is True
    assert meta["orientation_swap"] is True
    rconn.close()


def test_family_probe_needs_score_corroboration(tmp_path: Path) -> None:
    """探针链的名字腿靠去场地标记/互倒才对上：没有结算比分佐证只是候选。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "2019972",
        home="布伦特福德(中)",
        away="斯旺西",
        kickoff="2021-05-29 22:00:00",
        league="英冠附",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "1007206",
        home="布伦特福德",
        away="斯旺西",
        league="英冠",
        dates=["2021-05-29"],
        score="0:0",
        settled=False,
    )
    _report, rconn = build(store, duck_con)
    got = row(rconn, "1007206")
    assert (got["status"], got["strict"], got["score_check"]) == (
        "linked",
        0,
        "unsettled",
    )
    rconn.close()


def test_family_probe_only_trusts_registry_uniqueness_and_epoch(tmp_path: Path) -> None:
    """探针的三道门槛：标签对不在登记表（女足标签绝不并入瑞超）不链；阶段行
    有两行不链（歧义）；开球日距末次变价超过 1 天不链（同兜底的纪元口径）。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900002",
        home="哈马比女足(中)",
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
        dates=["2026-05-17"],
    )
    seed_catalog(
        duck_con,
        "2019972",
        home="布伦特福德(中)",
        away="斯旺西",
        kickoff="2021-05-29 22:00:00",
        league="英冠附",
    )
    seed_catalog(  # 同日另一行同对阵：阶段族探针不唯一
        duck_con,
        "2019973",
        home="布伦特福德(中)",
        away="斯旺西",
        kickoff="2021-05-29 22:00:00",
        league="英冠附",
    )
    seed_jc(
        store,
        "1007206",
        home="布伦特福德",
        away="斯旺西",
        league="英冠",
        dates=["2021-05-29"],
    )
    seed_catalog(
        duck_con,
        "2579666",
        home="利兹联(中)",
        away="南安普敦",
        kickoff="2024-05-28 22:00:00",
        league="英冠附",
    )
    seed_jc(
        store,
        "1025503",
        home="利兹联",
        away="南安普敦",
        league="英冠",
        dates=["2024-05-26"],
    )
    _report, rconn = build(store, duck_con)
    assert (row(rconn, "800002")["status"], row(rconn, "800002")["cause"]) == (
        "miss",
        "league_absent",
    )
    two = row(rconn, "1007206")
    assert (two["status"], two["cause"]) == ("ambiguous", ib.CAUSE_AMBIGUOUS)
    assert sorted(meta_of(rconn, "1007206")["candidates"]) == ["2019972", "2019973"]
    assert (row(rconn, "1025503")["status"], row(rconn, "1025503")["cause"]) == (
        "miss",
        "league_absent",  # 面里没有英冠标签的行
    )
    rconn.close()


def test_v1_bridge_has_no_family_probe(tmp_path: Path) -> None:
    """v1 桥冻结：阶段族探针只装进目录面的解析器，v1 桥行为不变。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
    duck_con.execute(
        "CREATE TABLE fixture_universe AS SELECT sid, league, kickoff, home, away,"
        " '2020-21' AS season, home_goals, away_goals FROM day_catalog"
    )
    seed_catalog(
        duck_con,
        "2019972",
        home="布伦特福德(中)",
        away="斯旺西",
        kickoff="2021-05-29 22:00:00",
        league="英冠附",
    )
    seed_jc(
        store,
        "1007206",
        home="布伦特福德",
        away="斯旺西",
        league="英冠",
        dates=["2021-05-29"],
        score="2:0",
    )
    rconn = db.connect_research(":memory:")
    from apps.backend.tests.conftest import seed_retired_archive_tables

    seed_retired_archive_tables(
        rconn,
        ("jc_srct_identity", "jc_srct_identity_state", "jc_srct_name_variants"),
    )
    ib.materialize_jc_srct_identity(rconn, store, duck_con)
    got = rconn.execute(
        "SELECT status, sid FROM jc_srct_identity WHERE jc_match_id = ?", ("1007206",)
    ).fetchone()
    assert (got["status"], got["sid"]) == ("miss", None)
    rconn.close()


# ---------------------------------------------------------------------------
# 普查与裁决队列


def test_census_names_registered_and_unverified_cross_label_links(
    tmp_path: Path,
) -> None:
    """普查收全部跨标签已链行：登记表内 → registered_family；表外（只有人工
    强制链还能是这种形态）→ cross_label_unverified，带 adjudicated 风险。"""
    store = _corpus(tmp_path)
    duck_con = make_duck()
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
        dates=["2023-10-16"],
        score="2:1",
    )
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
        dates=["2026-05-17"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)
    ib.record_adjudication(
        rconn,
        subject="800002",
        kind=ib.KIND_CATALOG_LINK,
        decision="force_link",
        sid="900002",
        reason="人工核实同场",
        evidence_ref="test",
        decided_by="chevy",
    )
    ib.materialize_jc_srct_catalog(rconn, store, duck_con, force=True)
    census = {c["jc_match_id"]: c for c in ib.league_free_census(rconn)}
    assert census["1021301"]["verdict"] == ib.CENSUS_REGISTERED_FAMILY
    assert census["1021301"]["risks"] == ()
    assert census["800002"]["verdict"] == ib.CENSUS_CROSS_LABEL_UNVERIFIED
    assert census["800002"]["risks"] == (ib.CENSUS_RISK_ADJUDICATED,)
    summary = ib.league_free_census_summary(list(census.values()))
    assert summary["by_verdict"][ib.CENSUS_REGISTERED_FAMILY] == 1
    assert summary["by_verdict"][ib.CENSUS_CROSS_LABEL_UNVERIFIED] == 1
    rconn.close()


def test_cross_label_review_family(tmp_path: Path) -> None:
    """跨标签门拦下的行进 ``cross_label_review`` 裁决族（只读、列出候选证据）；
    链裁决落账即摘（各族共解），force_link 后行成为人工链、族清空。"""
    from goalx_backend.data import identity_repair

    store = _corpus(tmp_path)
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
        dates=["2026-05-17"],
        score="2:1",
    )
    _report, rconn = build(store, duck_con)
    queue = identity_repair.adjudication_queue(rconn)
    (item,) = queue["cross_label_review"]
    assert (item["subject"], item["league_jc"], item["candidates"]) == (
        "800002",
        "瑞超",
        meta_of(rconn, "800002")["cross_label"],
    )
    assert item["evidence"] == identity_repair._CROSS_LABEL_EVIDENCE
    # 未处置口径同既有 ambiguous：过窗即计，链裁决落账才摘
    assert ib.unaccounted_miss_rows(rconn) == 1
    ib.record_adjudication(
        rconn,
        subject="800002",
        kind=ib.KIND_CATALOG_LINK,
        decision="confirm",
        reason="跨赛事候选经核非同场",
        evidence_ref="t",
        decided_by="t",
    )
    assert identity_repair.adjudication_queue(rconn)["cross_label_review"] == []
    assert ib.unaccounted_miss_rows(rconn) == 0
    rconn.close()
