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
        (fid, BUSINESS_DATE, "周三001", official_id),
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


def test_settlement_corroboration_is_post_hoc_only(db) -> None:
    """单侧候选被独立官方完场佐证：事后同场可读，佐证到达前的决策时刻仍待核。"""
    fid = seed_fixture(db)
    con = duck_universe([("s1", "甲队", "乙队B", "2026-11-26 01:00:00", 2, 0)])
    sync(db, con, now=T0)
    assert mapping.srct_identity(db, fid).state == "candidate"
    official_result(db, fid, 2, 0)
    counts = mapping.verify_link_evidence(db, con, now=T2)
    assert counts["confirmed_by_settlement"] == 1
    assert mapping.srct_identity(db, fid).sid == "s1"  # 事后同场查询可用
    assert mapping.srct_identity(db, fid, as_of=T1).state == "candidate"  # 锚前待核
    assert mapping.srct_identity(db, fid, as_of=T2).sid == "s1"
    # 佐证不产别名：下一场同名变体仍是候选，不得借本轮自证
    assert link_row(db, fid)["confirmed_at"] == T2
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
