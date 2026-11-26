"""身份读取边界（srct-identity-followup 批 1）：候选不自证、拒绝不丢、时点资格。

验收面「候选自证与错价」「资格与时点」的运行面部分：隔离 SQLite + 内存
duckdb，从真实同步/赛果物化/核验入口走到 CLV、轨二、HAD 读口。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import duckdb
import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence
from goalx_backend.data.ingest import srct_results
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.evaluation import clv
from goalx_backend.modelling import team_align
from goalx_backend.models import DrawResultInput, Tier

KICKOFF_UTC = "2026-11-25T17:00:00+00:00"  # 北京 11-26 01:00
BUSINESS_DATE = "2026-11-25"
T0 = "2026-11-25T08:00:00+00:00"
T1 = "2026-11-25T12:00:00+00:00"
T2 = "2026-11-26T02:00:00+00:00"  # 开球后（官方完场到达）
T3 = "2026-11-26T06:00:00+00:00"


def duck_universe(rows: list[tuple[Any, ...]]) -> duckdb.DuckDBPyConnection:
    """内存 fixture_universe（映射投影四列 + 终场比分）。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
    )
    for row in rows:
        con.execute(
            "INSERT INTO fixture_universe VALUES (?, ?, ?, ?::TIMESTAMP, ?, ?)", row
        )
    return con


def seed_fixture(
    db,
    *,
    home: str = "甲队",
    away: str = "乙队",
    official_id: str | None = "2040001",
    code: str = "周三001",
) -> int:
    """复审反例同构场：固定业务日（活窗由测试显式声明）+ 官方 MatchCode。"""
    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        db,
        competition,
        KICKOFF_UTC,
        fx_store.upsert_team(db, home),
        fx_store.upsert_team(db, away),
    )
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, business_date, code,"
        " source_match_id) VALUES (?, 'jingcai', ?, ?, ?)",
        (fid, BUSINESS_DATE, code, official_id),
    )
    db.commit()
    return fid


def sync(db, con, *, aliases=None, now: str | None = None) -> mapping.MappingSyncStats:
    return mapping.sync_fixture_links(
        db, con, team_aliases=aliases, live_business_dates={BUSINESS_DATE}, now=now
    )


WRONG = ("wrong", "甲队", "丙队", "2026-11-26 01:00:00", 3, 1)  # 同主队同开球错客队
TRUE = ("true", "甲队", "乙队", "2026-11-26 01:00:00", 0, 0)


def link_row(db, fid: int) -> dict[str, Any]:
    row = db.execute(
        "SELECT * FROM source_match_links WHERE fixture_id = ? AND source = 'srct'",
        (fid,),
    ).fetchone()
    return dict(row) if row else {}


def official_result(
    db, fid: int, home: int, away: int, *, source: str = "sporttery.cn"
) -> None:
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=fid, home_goals=home, away_goals=away, source=source
            )
        ],
    )
    db.commit()


def test_candidate_never_proves_itself_through_alias(db) -> None:
    """复审反例①：单侧候选两轮同步不得靠自产别名升为 primary_key。"""
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    stats = sync(db, con, now=T0)
    assert stats.srct_alias_pairs == []  # 候选不产任何别名对（含自身对）
    team_align.record_srct_aliases(db, stats.srct_alias_pairs)
    sync(db, con, aliases=team_align.trusted_alias_sets(db), now=T1)
    row = link_row(db, fid)
    assert row["method"] == "kickoff_exact"
    assert row["confirmed_at"] is None
    assert mapping.srct_identity(db, fid).state == "candidate"
    con.close()


def test_candidate_result_and_prices_stay_out_of_formal_reads(db) -> None:
    """复审反例②③：自身赛果不作佐证；CLV/HAD 读口不取错场价；官方冲突=拒绝。"""
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " published_at TIMESTAMPTZ, odds_home FLOAT, odds_draw FLOAT, odds_away FLOAT)"
    )
    con.execute(
        "INSERT INTO odds_change_event VALUES ('wrong', ?,"
        " '2026-11-25 16:59:00+00', 2.0, 3.1, 4.2)",
        [quote_evidence.SRCT_PINNACLE_BOOK],
    )
    sync(db, con, now=T0)
    # 赛果物化：候选不写正式 DrawResult（源T 只从已确认链供给）
    stats = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert stats.imported == 0
    assert link_row(db, fid)["confirmed_at"] is None
    counts = mapping.verify_link_evidence(db, con, now=T2)
    assert counts["pending"] == 1  # 无独立赛果=待核，不是 ok
    assert mapping.srct_identity(db, fid).state == "candidate"
    # 锚前决策时刻的读口：CLV、HAD 判定、sharp 全不返回该场价
    assert clv._closing_prob(db, fid, "h", duck_con=con) is None
    reader = quote_evidence.bind_quote_reads(
        db, con, lambda f: mapping.srct_sid_for_fixture_strict(db, f, as_of=T1)
    )
    assert reader.sharp_probs_asof(fid, T1) is None
    # 对照：错场的价在桥里确实存在——只是经身份边界取不到
    assert (
        clv.srct_closing_prob(con, "甲队", "乙队", KICKOFF_UTC, "h", sid="wrong")
        is not None
    )
    verdict = reader.adjudicate_had_quote(fid, T1)
    assert "srct" not in json.dumps(verdict, default=str)
    # 官方完场（按官方 ID 对齐的独立证据）与错场终场不符 → 拒绝
    official_result(db, fid, 0, 0)
    counts = mapping.verify_link_evidence(db, con, now=T3)
    assert counts["rejected"] == 1
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason) == ("rejected", "score_mismatch")
    assert clv._closing_prob(db, fid, "h", duck_con=con) is None
    con.close()


def test_independent_evidence_confirms_and_true_match_is_supplied(db) -> None:
    """独立双侧证据到达（真实日页行）→ 正确场次按约定供给。"""
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    sync(db, con, now=T0)
    assert mapping.srct_identity(db, fid).state == "candidate"
    con.execute(
        "INSERT INTO fixture_universe VALUES ('true', '甲队', '乙队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    sync(db, con, now=T1)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.sid) == ("confirmed", "true")
    row = link_row(db, fid)
    assert row["method"] == "primary_key"
    assert (row["confirmed_at"], row["evidence"]) == (T1, "names")  # 字面名双侧直证
    stats = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert stats.imported == 1
    stored = db.execute(
        "SELECT source, home_goals, away_goals FROM draw_results WHERE fixture_id = ?",
        (fid,),
    ).fetchone()
    assert tuple(stored) == ("srct", 0, 0)
    con.close()


def test_score_match_never_confirms_a_single_side_candidate(db) -> None:
    """续修规格「单侧、同刻或比分相同只产生候选」：独立终场比分恰好相符也不
    确认（复审反例：同主队同开球的错场因官方 2:0 恰好相等被误确认）。"""
    fid = seed_fixture(db)
    con = duck_universe([("wrong", "甲队", "丙队", "2026-11-26 01:00:00", 2, 0)])
    sync(db, con, now=T0)
    assert mapping.srct_identity(db, fid).state == "candidate"
    official_result(db, fid, 2, 0)  # 真场恰好也是 2:0
    counts = mapping.verify_link_evidence(db, con, now=T2)
    assert (counts["ok"], counts["confirmed"], counts["pending"]) == (1, 0, 1)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason) == ("candidate", "single_side")
    assert mapping.srct_identity(db, fid, as_of=T3).sid is None  # 任何时刻都读不到
    assert link_row(db, fid)["confirmed_at"] is None
    # 再同步一轮：仍是单侧候选，不产别名、不升双侧（复审的两轮反例）
    stats = sync(db, con, now=T3)
    assert stats.srct_alias_pairs == []
    assert link_row(db, fid)["method"] == "kickoff_exact"
    con.close()


def test_confirmation_time_survives_resync_and_versions_are_traceable(db) -> None:
    """重复同步保留确认时刻；指向变化留版本；as-of 复原当时有效链接。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    assert link_row(db, fid)["confirmed_at"] == T0
    sync(db, con, now=T1)
    row = link_row(db, fid)
    assert (row["confirmed_at"], row["source_match_id"]) == (T0, "true")
    events = db.execute(
        "SELECT recorded_at, source_match_id, method, status, confirmed_at"
        " FROM source_match_link_events WHERE fixture_id = ? ORDER BY id",
        (fid,),
    ).fetchall()
    assert [tuple(e) for e in events] == [(T0, "true", "primary_key", "linked", T0)]
    # 日页重建后对阵行被更正（指向变化）→ 新版本，确认时刻重新起算
    con.execute("UPDATE fixture_universe SET sid = 'true2' WHERE sid = 'true'")
    sync(db, con, now=T2)
    events = db.execute(
        "SELECT recorded_at, source_match_id, confirmed_at"
        " FROM source_match_link_events WHERE fixture_id = ? ORDER BY id",
        (fid,),
    ).fetchall()
    assert [tuple(e) for e in events] == [
        (T0, "true", T0),
        (T2, "true2", T2),
    ]
    assert mapping.srct_identity(db, fid, as_of=T1).sid == "true"
    assert mapping.srct_identity(db, fid, as_of=T2).sid == "true2"
    assert (
        mapping.srct_identity(db, fid, as_of="2026-11-24T00:00:00+00:00").state
        == "unlinked"
    )
    # 行撤除（日页不再解析）→ 留撤除版本，当前无链
    con.execute("DELETE FROM fixture_universe")
    sync(db, con, now=T3)
    assert mapping.srct_identity(db, fid).state == "unlinked"
    last = db.execute(
        "SELECT recorded_at, status FROM source_match_link_events"
        " WHERE fixture_id = ? ORDER BY id DESC LIMIT 1",
        (fid,),
    ).fetchone()
    assert tuple(last) == (T3, "unlinked")
    con.close()


def test_price_bridge_fallback_is_explicit_opt_in(db) -> None:
    """价格桥桥内两步兜底不再隐式触发（strict 拒绝后不得回落单侧匹配）。"""
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " published_at TIMESTAMPTZ, odds_home FLOAT, odds_draw FLOAT, odds_away FLOAT)"
    )
    con.execute(
        "INSERT INTO odds_change_event VALUES ('wrong', ?,"
        " '2026-11-25 16:59:00+00', 2.0, 3.1, 4.2)",
        [quote_evidence.SRCT_PINNACLE_BOOK],
    )
    args = ("甲队", "乙队", KICKOFF_UTC)
    # 缺链：前向/正式消费缺省不兜底；显式标记的历史研究口径才走旧两步法
    assert clv.srct_closing_prob(con, *args, "h") is None
    assert clv.srct_closing_prob(con, *args, "h", allow_fallback=True) is not None
    # 候选（待核）：研究口径同样不得回落单侧推断
    sync(db, con, now=T0)
    sid, allow = mapping.srct_sid_for_research(db, fid)
    assert (sid, allow) == (None, False)
    assert clv.srct_closing_prob(con, *args, "h", sid=sid, allow_fallback=allow) is None
    con.close()


def test_srct_en_alias_supply_reads_confirmed_links_only(db) -> None:
    """候选不得经英文别名通道（srct_en）污染模型域。"""
    seed_fixture(db)
    con = duck_universe([WRONG])
    sync(db, con, now=T0)
    assert mapping.linked_sid_teams(db, skip_team_ids=set()) == []
    con.execute(
        "INSERT INTO fixture_universe VALUES ('true', '甲队', '乙队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    sync(db, con, now=T1)
    assert [row.sid for row in mapping.linked_sid_teams(db, set())] == ["true"]
    con.close()


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("unlinked", (None, True)),  # 完全无链行=明确标记的旧查询兼容
        ("candidate", (None, False)),
        ("rejected", (None, False)),
        ("ambiguous", (None, False)),
    ],
)
def test_research_readport_states(db, state: str, expected: tuple) -> None:
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    if state == "candidate":
        sync(db, con, now=T0)
    elif state == "rejected":
        sync(db, con, now=T0)
        official_result(db, fid, 0, 0)
        mapping.verify_link_evidence(db, con, now=T2)
    elif state == "ambiguous":
        con.execute(
            "INSERT INTO fixture_universe VALUES ('wrong2', '甲队', '丁队',"
            " '2026-11-26 01:00:00', 1, 1)"
        )
        sync(db, con, now=T0)
    identity = mapping.srct_identity(db, fid)
    assert identity.state == state
    assert mapping.srct_sid_for_research(db, fid) == expected
    con.close()


def test_evidence_label_follows_the_side_that_needed_an_alias(db) -> None:
    """依据标注与变体尝试顺序无关：字面双侧可解=names（该队同时注入了人工别名
    也不改）；任一侧须经人工别名才命中=manual_alias。"""
    literal = seed_fixture(db)
    via_alias = seed_fixture(
        db, home="丙队", away="丁队", official_id="2040002", code="周三002"
    )
    teams = {
        name: int(
            db.execute(
                "SELECT id FROM teams WHERE canonical_name = ?", (name,)
            ).fetchone()[0]
        )
        for name in ("甲队", "乙队", "丙队", "丁队")
    }
    con = duck_universe(
        [TRUE, ("s2", "丙队旧名", "丁队旧名", "2026-11-26 01:00:00", 0, 0)]
    )
    aliases = {
        teams["甲队"]: {"甲队旧名"},  # 字面名可解的队也带着别名
        teams["丙队"]: {"丙队旧名"},
        teams["丁队"]: {"丁队旧名"},
    }
    sync(db, con, aliases=aliases, now=T0)
    row = link_row(db, literal)
    assert (row["method"], row["evidence"]) == ("primary_key", "names")
    row = link_row(db, via_alias)
    meta = json.loads(row["meta"])
    assert (row["method"], row["evidence"]) == ("primary_key", "manual_alias")
    assert (meta["home_variant"], meta["away_variant"]) == ("丙队旧名", "丁队旧名")
    con.close()


def test_manual_adjudication_is_never_overridden_by_machine(db) -> None:
    """人工裁决链：自动同步不覆写不撤除（universe 对该场解析出单侧候选也不
    盖）；独立结算不符只记 meta.score_check、不动确认——改判走人工。"""
    fid = seed_fixture(db)
    con = duck_universe(
        [
            WRONG,  # 同主队同开球的单侧候选
            ("adj", "别队", "另队", "2026-11-26 01:00:00", 1, 1),  # 人工链目标 1:1
        ]
    )
    mapping.link_fixture_sid(db, fid, "adj", method="manual", now=T0)
    sync(db, con, now=T1)
    row = link_row(db, fid)
    assert (row["method"], row["source_match_id"], row["confirmed_at"]) == (
        "manual",
        "adj",
        T0,
    )
    official_result(db, fid, 2, 0)  # 官方完场与目标终场不符
    counts = mapping.verify_link_evidence(db, con, now=T2)
    assert (counts["mismatch"], counts["confirmed"], counts["rejected"]) == (1, 1, 0)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.sid) == ("confirmed", "adj")
    assert json.loads(link_row(db, fid)["meta"])["score_check"] == "mismatch"
    con.close()


def test_isolation_revokes_confirmation_and_keeps_history(db) -> None:
    """期末复算隔离：确认撤回为候选（严格读口即刻取不到）、留版本；as-of 复原
    隔离前的已确认身份；同输入再同步按当前证据重新确认（时刻重新起算）。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    assert mapping.isolate_links(
        db, [fid, 999], reason="recompute mismatch", now=T2
    ) == [fid]  # 无链行的跳过
    assert mapping.isolate_links(db, [fid], reason="again", now=T2) == []  # 已是候选
    current = mapping.srct_identity(db, fid)
    assert (current.state, current.sid) == ("candidate", None)
    assert mapping.srct_identity(db, fid, as_of=T1).sid == "true"  # 隔离前
    assert [
        (v["reason"], v["confirmed_at"]) for v in mapping.link_versions(db, fid)
    ] == [("linked", T0), ("demoted_candidate", None)]
    sync(db, con, now=T3)
    again = mapping.srct_identity(db, fid)
    assert (again.state, again.sid, again.confirmed_at) == ("confirmed", "true", T3)
    con.close()
