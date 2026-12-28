"""身份读取边界（srct-identity-followup 批 1）：候选不自证、拒绝不丢、时点资格。

验收面「候选自证与错价」「资格与时点」的运行面部分：隔离 SQLite + 内存
duckdb，从真实同步/赛果物化/核验入口走到 CLV、轨二、HAD 读口。
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, cast
from unittest.mock import patch

import duckdb
import pytest

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, quote_evidence, today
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


def sync(
    db, con, *, aliases=None, now: str | None = None, live_rows=()
) -> mapping.MappingSyncStats:
    """固定活窗的同步（live_rows 缺省=当期班已知为空，与原测试口径一致）。"""
    return mapping.sync_fixture_links(
        db,
        con,
        team_aliases=aliases,
        live_rows=live_rows,
        live_business_dates={BUSINESS_DATE},
        now=now,
    )


WRONG = ("wrong", "甲队", "丙队", "2026-11-26 01:00:00", 3, 1)  # 同主队同开球错客队
TRUE = ("true", "甲队", "乙队", "2026-11-26 01:00:00", 0, 0)
#: 在售窗内当期班兜底用的当期行（live 链的来源；冻结行，各测试共用）
_ON_SALE = mapping.UniverseRow(
    sid="live1",
    home="在售队",
    away="在售对手",
    kickoff_bj=datetime(2026, 11, 26, 1, 0),
)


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
        " published_at TIMESTAMPTZ, odds_home FLOAT, odds_draw FLOAT, odds_away FLOAT,"
        " kickoff TIMESTAMPTZ, observed_at TIMESTAMPTZ)"
    )
    # kickoff=Silver 行自带的冗余开球列（读侧远期行隔离按它判）
    con.execute(
        "INSERT INTO odds_change_event VALUES ('wrong', ?,"
        " '2026-11-25 16:59:00+00', 2.0, 3.1, 4.2, '2026-11-25 18:00:00+00',"
        " '2026-11-25 16:59:05+00')",
        [quote_evidence.SRCT_PINNACLE_BOOK],
    )
    sync(db, con, now=T0)
    # 赛果物化：候选不写正式 DrawResult（源T 只从已确认链供给）
    stats = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert stats.imported == 0
    assert link_row(db, fid)["confirmed_at"] is None
    counts = mapping.verify_link_evidence(db, con)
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
    counts = mapping.verify_link_evidence(db, con)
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
    counts = mapping.verify_link_evidence(db, con)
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
    # universe 里只剩别的场（整体读空=输入不可信，不会触发撤链）
    con.execute("DELETE FROM fixture_universe WHERE sid = 'true2'")
    con.execute(
        "INSERT INTO fixture_universe VALUES ('x', '无关队', '另一队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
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
        " published_at TIMESTAMPTZ, odds_home FLOAT, odds_draw FLOAT, odds_away FLOAT,"
        " kickoff TIMESTAMPTZ, observed_at TIMESTAMPTZ)"
    )
    # kickoff=Silver 行自带的冗余开球列（读侧远期行隔离按它判）
    con.execute(
        "INSERT INTO odds_change_event VALUES ('wrong', ?,"
        " '2026-11-25 16:59:00+00', 2.0, 3.1, 4.2, '2026-11-25 18:00:00+00',"
        " '2026-11-25 16:59:05+00')",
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
        mapping.verify_link_evidence(db, con)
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
    counts = mapping.verify_link_evidence(db, con)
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


def test_live_link_does_not_churn_when_live_rows_are_unknown(db) -> None:
    """没读当期班的调用方（live_rows 缺省=None）不得撤 live 链——否则每 30 分钟
    撤一次、下一拍重链并把确认时刻刷到停售锚后，生命周期永不完成。"""
    fid = seed_fixture(db)
    con = duck_universe([])  # 在售场：universe 尚未锚定
    live = [
        mapping.UniverseRow(
            sid="true",
            home="甲队",
            away="乙队",
            kickoff_bj=datetime(2026, 11, 26, 1, 0),
        )
    ]
    sync(db, con, live_rows=live, now=T0)
    assert link_row(db, fid)["confirmed_at"] == T0
    for moment in (T1, T2, T3):  # 赛果同步等「不知道当期班」的调用方
        stats = sync(db, con, live_rows=None, now=moment)
        assert stats.degraded == "live_rows unavailable"
    # 缺省即未知：不传参的调用同样不撤
    mapping.sync_fixture_links(db, con, live_business_dates={BUSINESS_DATE}, now=T3)
    row = link_row(db, fid)
    assert (row["source_match_id"], row["confirmed_at"]) == ("true", T0)
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == ["linked"]
    # 当期班确实已不含该场（已知空）才撤
    sync(db, con, live_rows=[], now=T3)
    assert mapping.srct_identity(db, fid).state == "unlinked"
    con.close()


def test_resync_with_unchanged_evidence_writes_nothing(db) -> None:
    """每拍全量重解析下行未变则不写：写锁持有不随链表规模增长，也不刷 mapped_at。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    before = db.total_changes
    official_result(db, fid, 0, 0)
    mapping.verify_link_evidence(db, con)  # 比分核对落账（唯一一次写）
    settled = db.total_changes
    assert settled > before
    sync(db, con, now=T1)
    sync(db, con, now=T2)
    mapping.verify_link_evidence(db, con)  # 核对未变：不重写
    assert db.total_changes == settled
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == ["linked"]
    con.close()


def test_verify_does_not_overwrite_a_concurrent_relink(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核验只条件更新比分核对：快照之后并发重链的结果不被快照值回滚，
    旧 sid 的核对也不落到新行上。"""
    fid = seed_fixture(db)
    con = duck_universe(
        [
            ("wrong", "甲队", "丙队", "2026-11-26 01:00:00", 2, 0),
            ("true", "甲队", "乙队", "2026-11-26 01:00:00", 1, 0),
        ]
    )
    sync(db, con, now=T0)  # 单侧候选 → wrong
    official_result(db, fid, 0, 0)  # 与 wrong 的 2:0 不符
    real = mapping.independent_result
    relinked: list[int] = []

    def relink_midway(conn, fixture_id: int):
        if not relinked:  # 快照已读、行未写：另一个写者把这场重链到正确场次
            relinked.append(fixture_id)
            mapping.link_fixture_sid(conn, fid, "true", method="primary_key", now=T2)
        return real(conn, fixture_id)

    monkeypatch.setattr(mapping, "independent_result", relink_midway)
    mapping.verify_link_evidence(db, con)
    row = link_row(db, fid)
    assert (row["source_match_id"], row["confirmed_at"]) == ("true", T2)  # 重链存活
    assert "score_check" not in json.loads(row["meta"])  # wrong 的核对没有写过来
    con.close()


def test_as_of_inside_a_withdrawn_window_reads_unlinked(db) -> None:
    """撤除窗口内的 as-of 读作「当时无链」，不是候选。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    con.execute(
        "INSERT INTO fixture_universe VALUES ('x', '无关队', '另一队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    con.execute("DELETE FROM fixture_universe WHERE sid = 'true'")
    sync(db, con, live_rows=[], now=T1)  # 已确认链撤除
    con.execute(
        "INSERT INTO fixture_universe VALUES ('true', '甲队', '乙队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    sync(db, con, now=T2)  # 重链
    assert mapping.srct_identity(db, fid, as_of=T0).sid == "true"
    withdrawn = mapping.srct_identity(db, fid, as_of=T1)
    assert (withdrawn.state, withdrawn.reason) == ("unlinked", "withdrawn")
    assert mapping.srct_identity(db, fid, as_of=T2).sid == "true"
    con.close()


def test_repoint_outside_the_write_port_drops_the_old_confirmation(db) -> None:
    """行被版本化写入口之外改过（混部期间旧代码只换指向、人工改库）：存的确认
    不可信——下一次同步按当前证据重新起算确认时刻，旧 sid 的比分核对也不沿用。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    official_result(db, fid, 0, 0)
    mapping.verify_link_evidence(db, con)  # true 的比分核对落账
    assert json.loads(link_row(db, fid)["meta"])["score_check"] == "ok"
    # 旧代码形态的 upsert：换指向、不动 confirmed_at、不播版本事件
    con.execute(
        "INSERT INTO fixture_universe VALUES ('true2', '甲队', '乙队',"
        " '2026-11-26 01:00:00', 1, 1)"
    )
    con.execute("DELETE FROM fixture_universe WHERE sid = 'true'")
    db.execute(
        "UPDATE source_match_links SET source_match_id = 'true2', meta = '{}'"
        " WHERE fixture_id = ? AND source = 'srct'",
        (fid,),
    )
    db.commit()

    sync(db, con, now=T1)

    identity = mapping.srct_identity(db, fid)
    assert (identity.sid, identity.confirmed_at) == ("true2", T1)  # 不沿用 T0
    assert "score_check" not in json.loads(link_row(db, fid)["meta"])
    con.close()


# --- 赛果核验的输入护栏（空≠无）：与生产同步同一份判据 ---


def _pin_business_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """把当期业务日钉在 BUSINESS_DATE（扫描窗/在售窗不随墙钟漂）。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )


def _seed_confirmed_and_rejected(
    db,
) -> tuple[int, int, duckdb.DuckDBPyConnection]:
    """健康的桥上落两条链、各带一条独立赛果：字面双侧的已确认链（相符）与
    同主队同开球的单侧候选（不符）。返回 (确认链, 被拒候选, 桥)。"""
    con = duck_universe(
        [
            ("true", "甲队", "乙队", "2026-11-26 01:00:00", 1, 0),
            ("side", "单侧队", "别的队", "2026-11-26 01:00:00", 2, 1),
        ]
    )
    f_names = seed_fixture(db)
    f_side = seed_fixture(
        db, home="单侧队", away="单侧对手", official_id="2040002", code="周三002"
    )
    sync(db, con, now=T0)
    official_result(db, f_names, 1, 0)
    official_result(db, f_side, 0, 0)
    return f_names, f_side, con


def _states(db, f_names: int, f_side: int) -> tuple[str, str | None]:
    """(确认链的身份态, 候选链被拒的原因)。"""
    return (
        mapping.srct_identity(db, f_names).state,
        mapping.srct_identity(db, f_side).reason,
    )


def test_verify_on_an_empty_universe_reports_only_and_writes_nothing(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语料桥在、比赛全集却读成空，而库里有依赖它的链：核验只报数、不写库。

    同一份输入交给生产同步是整次降级零动作（``sync_fixture_links`` 的空库
    护栏，空≠无）；修前核验却照常落账——已确认链的 ``score_check`` 被覆写成
    ``unsettled``，被拒候选洗回普通候选（``rejected(score_mismatch) →
    candidate(single_side)``），核对结论与拒绝标记都要等全集回来后的下一次
    核验才复原。修后核验与同步共用同一份判据（``empty_universe_degraded``）：
    命中即按桥缺席同类处理。"""
    _pin_business_date(monkeypatch)
    f_names, f_side, con = _seed_confirmed_and_rejected(db)
    healthy = mapping.verify_link_evidence(db, con)
    assert (healthy["ok"], healthy["mismatch"]) == (1, 1)
    assert _states(db, f_names, f_side) == ("confirmed", "score_mismatch")
    checked = (link_row(db, f_names), link_row(db, f_side))
    versions = (mapping.link_versions(db, f_names), mapping.link_versions(db, f_side))

    # 同一份输入（桥在、全集读空）交给生产同步：整次降级、零动作
    empty = duck_universe([])
    beat = mapping.sync_fixture_links(
        db,
        empty,
        live_rows=[],
        live_business_dates={BUSINESS_DATE},
        recheck_linked=True,
    )
    assert beat.degraded == "fixture_universe empty with 2 universe-backed links"

    changes = db.total_changes
    counts = mapping.verify_link_evidence(db, empty)

    # 两行的核对与状态逐字节不变：行、版本留痕、写计数
    assert (link_row(db, f_names), link_row(db, f_side)) == checked
    assert (mapping.link_versions(db, f_names), mapping.link_versions(db, f_side)) == (
        versions
    )
    assert db.total_changes == changes
    assert _states(db, f_names, f_side) == ("confirmed", "score_mismatch")
    # 只报数：全部计入 unsettled——那是「没核」的计数，不是核对结论
    assert (counts["links"], counts["unsettled"], counts["confirmed"]) == (2, 2, 1)
    assert (
        counts["pending"],
        counts["rejected"],
        counts["ok"],
        counts["mismatch"],
    ) == (
        1,
        0,
        0,
        0,
    )
    # 返回标明降级，原因与同步同一份（调用方据此区分桥缺席与全集读空）
    assert counts["degraded"] == beat.degraded
    assert counts["degraded"] != mapping.BRIDGE_UNAVAILABLE

    # 全集回来后的下一次核验照常：核对未变、不重写，返回不降级
    changes = db.total_changes
    restored = mapping.verify_link_evidence(db, con)
    assert (db.total_changes, restored["degraded"]) == (changes, None)
    assert (link_row(db, f_names), link_row(db, f_side)) == checked
    empty.close()
    con.close()


def test_verify_on_a_non_empty_universe_still_writes_score_checks(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对照：护栏只认「读空」。全集非空时核验行为不变——核对照常落账
    （相符记 ``ok``、不符的被拒），重复核验不重写。"""
    _pin_business_date(monkeypatch)
    f_names, f_side, con = _seed_confirmed_and_rejected(db)

    changes = db.total_changes
    counts = mapping.verify_link_evidence(db, con)

    assert db.total_changes > changes
    assert (
        counts["ok"],
        counts["mismatch"],
        counts["confirmed"],
        counts["rejected"],
    ) == (
        1,
        1,
        1,
        1,
    )
    assert _states(db, f_names, f_side) == ("confirmed", "score_mismatch")
    assert (
        json.loads(link_row(db, f_names)["meta"])["score_check"],
        json.loads(link_row(db, f_side)["meta"])["score_check"],
    ) == ("ok", "mismatch")
    settled = db.total_changes
    assert mapping.verify_link_evidence(db, con) == counts  # 核对未变：不重写
    assert db.total_changes == settled
    con.close()


_UNCHANGED_ON_EMPTY_UNIVERSE: dict[str, object] = {
    "links": 1,
    "confirmed": 1,
    "pending": 0,
    "rejected": 0,
    "ok": 0,
    "mismatch": 0,
    "unsettled": 1,
}


def _seed_live_link_with_stored_ok(
    db, monkeypatch: pytest.MonkeyPatch
) -> tuple[int, duckdb.DuckDBPyConnection]:
    """在售期形态：全集空、当期班兜底落一条 live 链；随后全集有了这场、官方完场
    相符，核验在行上存下 ``score_check=ok``。返回 (场次, 桥)。"""
    _pin_business_date(monkeypatch)
    con = duck_universe([])
    fid = seed_fixture(
        db, home="在售队", away="在售对手", official_id="2040003", code="周三003"
    )
    assert sync(db, con, live_rows=[_ON_SALE]).live_linked == 1
    official_result(db, fid, 0, 0)
    con.execute(
        "INSERT INTO fixture_universe VALUES ('live1', '在售队', '在售对手',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    assert (mapping.verify_link_evidence(db, con)["ok"], _score_check(db, fid)) == (
        1,
        "ok",
    )
    return fid, con


def _score_check(db, fid: int) -> object:
    return json.loads(link_row(db, fid)["meta"])["score_check"]


def test_verify_on_an_empty_universe_keeps_a_live_link_score_check(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里只有 live 来源的链、行上已存 ``score_check=ok`` 时全集读空：核验只报数、
    不写——不拿「未知」把已存的 ok 刷成 ``unsettled``。

    ``empty_universe_degraded`` 的缺省口径排除 live 来源，那是给**同步**用的：在售期
    「全集空、在售链在场」是合法形态，同步照常。核验守的是另一条规则「不拿未知
    覆盖已存核对」——live 链的行上同样存着核对。修前核验复用缺省口径，护栏不
    触发，照常覆写。同步的口径不变：同一份输入同步照常、不降级（文末对照）。"""
    fid, con = _seed_live_link_with_stored_ok(db, monkeypatch)
    checked = link_row(db, fid)
    con.execute("DELETE FROM fixture_universe")  # 桥在、视图在，全集却读成空
    changes = db.total_changes

    counts = mapping.verify_link_evidence(db, con)

    assert counts == {
        **_UNCHANGED_ON_EMPTY_UNIVERSE,
        "degraded": mapping.UNIVERSE_EMPTY_MANUAL_LIVE_ONLY,
    }
    assert db.total_changes == changes  # 零写入
    assert link_row(db, fid) == checked
    assert mapping.srct_identity(db, fid).state == "confirmed"
    # 同一份输入交给生产同步：缺省口径下 live 链不算依赖，照常、不降级
    beat = sync(db, con, live_rows=[_ON_SALE])
    assert (beat.degraded, beat.live_linked) == (None, 1)
    con.close()


def test_verify_on_an_empty_universe_keeps_a_manual_link_score_check(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """库里只有人工链、行上已存 ``score_check=ok`` 时全集读空：同上——人工链的行上
    同样存着核对。修前护栏不触发，照常把 ok 覆写成 unsettled。同步的口径不变：
    同一份输入同步照常、不降级（人工链原样）。"""
    _pin_business_date(monkeypatch)
    fid = seed_fixture(db)
    mapping.link_fixture_sid(db, fid, "manual1", method=mapping.METHOD_MANUAL, now=T0)
    official_result(db, fid, 1, 0)
    con = duck_universe([("manual1", "甲队", "乙队", "2026-11-26 01:00:00", 1, 0)])
    assert (mapping.verify_link_evidence(db, con)["ok"], _score_check(db, fid)) == (
        1,
        "ok",
    )
    checked = link_row(db, fid)
    con.execute("DELETE FROM fixture_universe")  # 桥在、视图在，全集却读成空
    changes = db.total_changes

    counts = mapping.verify_link_evidence(db, con)

    assert counts == {
        **_UNCHANGED_ON_EMPTY_UNIVERSE,
        "degraded": mapping.UNIVERSE_EMPTY_MANUAL_LIVE_ONLY,
    }
    assert db.total_changes == changes  # 零写入
    assert link_row(db, fid) == checked
    assert mapping.srct_identity(db, fid).sid == "manual1"
    # 同一份输入交给生产同步：缺省口径下人工链不算依赖，照常、不降级
    beat = sync(db, con, live_rows=[])
    assert beat.degraded is None
    assert mapping.srct_identity(db, fid).sid == "manual1"
    con.close()


def test_verify_with_no_links_on_an_empty_universe_writes_nothing(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对照：库里没有已链行时全集读空——没有「已存核对」可覆盖，不降级也不写
    （保持现状）。"""
    _pin_business_date(monkeypatch)
    seed_fixture(db)
    changes = db.total_changes

    counts = mapping.verify_link_evidence(db, duck_universe([]))

    assert counts == {
        **_UNCHANGED_ON_EMPTY_UNIVERSE,
        "links": 0,
        "confirmed": 0,
        "unsettled": 0,
        "degraded": None,
    }
    assert db.total_changes == changes


class _UniverseVanishesAfterFirstRead:
    """对 ``fixture_universe`` 的第二次读起改从空库读——模拟两次读之间 silver
    重建把全集清空。其余查询原样转给第一份连接。"""

    def __init__(
        self, full: duckdb.DuckDBPyConnection, empty: duckdb.DuckDBPyConnection
    ) -> None:
        self._full = full
        self._empty = empty
        self.universe_reads = 0

    def execute(self, sql: str, params: Any = None) -> Any:
        if "FROM fixture_universe" not in sql:
            return (
                self._full.execute(sql)
                if params is None
                else self._full.execute(sql, params)
            )
        self.universe_reads += 1
        target = self._full if self.universe_reads == 1 else self._empty
        return target.execute(sql) if params is None else target.execute(sql, params)


def test_verify_judges_and_writes_on_a_single_read_of_the_universe(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """护栏与比分出自对 fixture_universe 的**同一次**读。先读一次判「全集读没
    读空」、再读一次取终场的话，两次读之间全集可能变（silver 重建窗口）：
    护栏放行的是头一份快照，写库依据的却是后一份——后一份读空，就又把核对
    覆写成 ``unsettled``。"""
    _pin_business_date(monkeypatch)
    f_names, f_side, con = _seed_confirmed_and_rejected(db)
    empty = duck_universe([])
    probe = _UniverseVanishesAfterFirstRead(con, empty)

    counts = mapping.verify_link_evidence(db, cast("duckdb.DuckDBPyConnection", probe))

    # 写的是头一份（完整）快照的核对；第二次读从未发生
    assert (probe.universe_reads, counts["degraded"]) == (1, None)
    assert (counts["ok"], counts["mismatch"]) == (1, 1)
    assert (
        json.loads(link_row(db, f_names)["meta"])["score_check"],
        json.loads(link_row(db, f_side)["meta"])["score_check"],
    ) == ("ok", "mismatch")
    assert _states(db, f_names, f_side) == ("confirmed", "score_mismatch")
    empty.close()
    con.close()


def test_board_coverage_counts_confirmed_links_only(db) -> None:
    """今日板覆盖与今日页 joined 同口径：候选/歧义行不算已链。"""
    candidate = seed_fixture(db)
    confirmed = seed_fixture(
        db, home="丙队", away="丁队", official_id="2040002", code="周三002"
    )
    con = duck_universe(
        [
            WRONG,  # candidate：同主队同开球的单侧候选
            ("true", "丙队", "丁队", "2026-11-26 01:00:00", 0, 0),
        ]
    )
    assert today.board_coverage(db, BUSINESS_DATE) == (2, 0)
    sync(db, con, live_rows=[], now=T0)
    assert mapping.srct_identity(db, candidate).state == "candidate"
    assert mapping.srct_identity(db, confirmed).state == "confirmed"
    assert today.board_coverage(db, BUSINESS_DATE) == (2, 1)
    con.close()


def test_confirmation_is_stamped_at_its_own_write_time(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没注入时钟时每场取写入当时的墙钟：整趟若共用开拍时刻，写在 40 秒后的
    确认会被 as-of 读成 40 秒前就已生效——在它之前写入的严格消费记录就漏判。"""
    early = seed_fixture(db)
    late = seed_fixture(
        db, home="丙队", away="丁队", official_id="2040002", code="周三002"
    )
    con = duck_universe(
        [
            ("early", "甲队", "乙队", "2026-11-26 01:00:00", 0, 0),
            ("late", "丙队", "丁队", "2026-11-26 01:00:00", 0, 0),
        ]
    )
    ticks = iter(("2026-11-25T12:00:00+00:00", "2026-11-25T12:00:40+00:00"))
    monkeypatch.setattr(mapping, "utc_now_iso", lambda: next(ticks))
    # 固定业务日并入扫描窗：夹具业务日是写死的，不固定则滑出真实当期 ±2 天后被
    # stale_skipped，测试随墙钟翻转。时钟仍不注入——本例考的就是写入当时的墙钟
    mapping.sync_fixture_links(
        db, con, live_rows=[], live_business_dates={BUSINESS_DATE}
    )
    assert mapping.srct_identity(db, early).confirmed_at == "2026-11-25T12:00:00+00:00"
    assert mapping.srct_identity(db, late).confirmed_at == "2026-11-25T12:00:40+00:00"
    # 12:00:20 写入的一条消费记录：那一刻 late 还没有身份
    assert mapping.srct_identity(db, late, as_of="2026-11-25T12:00:20+00:00").state == (
        "unlinked"
    )
    con.close()


def test_run_face_consistency_counts_confirmed_links_only(db) -> None:
    """运行面 × 目录面一致性对账只拿已确认链当运行面的答案：候选/歧义行不进比对
    （保留待复核的候选多了以后，否则会冒出成片的假冲突）。"""
    fid = seed_fixture(db)
    con = duck_universe([WRONG])
    sync(db, con, live_rows=[], now=T0)
    assert mapping.srct_identity(db, fid).state == "candidate"
    report = mapping.jc_identity_consistency(db, {"2040001": "wrong"})
    assert (report["shared"], report["conflicts"]) == (0, [])
    con.execute(
        "INSERT INTO fixture_universe VALUES ('true', '甲队', '乙队',"
        " '2026-11-26 01:00:00', 0, 0)"
    )
    sync(db, con, now=T1)
    assert mapping.jc_identity_consistency(db, {"2040001": "true"})["agree"] == 1
    con.close()


# --- quant-data-repair 票 02：确认只随未变的身份事实续用；开球冲突不确认 ---


def _odds_bridge(con, sid: str) -> None:
    """给内存桥补一张源T 锚书收盘表（CLV 读口的价源；固定一行）。"""
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " market VARCHAR, published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,"
        " source_order INTEGER, odds_home FLOAT, odds_draw FLOAT, odds_away FLOAT,"
        " kickoff TIMESTAMPTZ)"
    )
    # kickoff=Silver 行自带的冗余开球列（读侧远期行隔离按它判）
    con.execute(
        "INSERT INTO odds_change_event VALUES (?, ?, ?,"
        " '2026-11-25 16:59:00+00', '2026-11-25 16:59:30+00', 1, 2.0, 3.1, 4.2,"
        " '2026-11-25 18:00:00+00')",
        [sid, quote_evidence.SRCT_PINNACLE_BOOK, quote_evidence.SRCT_MARKET],
    )


def test_same_sid_changed_away_team_rechecks_and_blocks_consumption(db) -> None:
    """复审 Standards P1：同 sid 把客队改掉后只剩单侧命中——旧确认不得沿用，别名、
    正式赛果、价格一律不供给；源侧改回后重新确认并各留版本。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    assert mapping.srct_identity(db, fid).state == "confirmed"
    con.execute("UPDATE fixture_universe SET away = '丙队' WHERE sid = 'true'")
    stats = sync(db, con, now=T1)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason, identity.sid) == (
        "candidate",
        "single_side",
        None,
    )
    row = link_row(db, fid)
    assert (row["source_match_id"], row["confirmed_at"]) == ("true", None)
    assert "confirmed_facts" not in json.loads(row["meta"])
    assert stats.srct_alias_pairs == []  # 丙队不得借旧确认成为客队的别名
    scores = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert scores.imported == 0  # 新对阵的 0–2 不写进旧场
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None
    # 源侧改回（更正撤销）→ 按当前证据重新确认，确认时刻重新起算
    con.execute("UPDATE fixture_universe SET away = '乙队' WHERE sid = 'true'")
    sync(db, con, now=T3)
    assert mapping.srct_identity(db, fid).confirmed_at == T3
    versions = [
        (v["recorded_at"], v["confirmed_at"]) for v in mapping.link_versions(db, fid)
    ]
    assert versions == [(T0, T0), (T1, None), (T3, T3)]
    con.close()


def test_confirmation_without_recorded_facts_is_reverified_at_next_sync(db) -> None:
    """旧链没有存下确认所依据的身份事实=无从证明未变：下一拍按当前证据重核
    （双侧仍在=重新确认并留版本；只剩单侧=降回待核）。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    db.execute("UPDATE source_match_links SET meta = '{}' WHERE fixture_id = ?", (fid,))
    db.commit()
    sync(db, con, now=T1)
    assert mapping.srct_identity(db, fid).confirmed_at == T1
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == [
        "linked",
        "confirmed",
    ]
    assert mapping.srct_identity(db, fid, as_of=T0).confirmed_at == T0  # as-of 复原旧版
    con.execute("UPDATE fixture_universe SET away = '丙队' WHERE sid = 'true'")
    db.execute("UPDATE source_match_links SET meta = '{}' WHERE fixture_id = ?", (fid,))
    db.commit()
    sync(db, con, now=T2)
    assert mapping.srct_identity(db, fid).state == "candidate"
    con.close()


def test_same_day_kickoff_conflict_is_not_confirmed(db) -> None:
    """复审 Spec P1：同名同日而开球差 15 小时（跨赛事错配的形态）——没有独立
    改期证据就不确认；开球对上（官方改期落库）后才确认。"""
    fid = seed_fixture(db)
    con = duck_universe([("far", "甲队", "乙队", "2026-11-26 16:00:00", 0, 2)])
    _odds_bridge(con, "far")
    sync(db, con, now=T0)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason) == ("candidate", "kickoff_conflict")
    row = link_row(db, fid)
    assert (row["method"], row["confirmed_at"], row["evidence"]) == (
        "primary_key",
        None,
        None,
    )
    assert json.loads(row["meta"])["kickoff_conflict_seconds"] == 54000
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None
    assert clv._closing_prob(db, fid, "h", duck_con=con) is None
    assert (
        srct_results.materialize_results(
            db, con, now=datetime.fromisoformat(T2)
        ).imported
        == 0
    )
    # 合法改期：运行面开球随官方改期更新 → 开球纪元一致 → 确认
    fx_store.update_fixture_kickoff(db, fid, "2026-11-26T08:00:00+00:00")
    db.commit()
    sync(db, con, now=T1)
    assert (
        mapping.srct_identity(db, fid).state,
        mapping.srct_identity(db, fid).sid,
    ) == (
        "confirmed",
        "far",
    )
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == [
        "linked",
        "confirmed",
    ]
    con.close()


def test_result_import_drops_stale_score_when_link_changes_underneath(db) -> None:
    """复审 Standards P1：比分算完到入账之间并发改链——入账时短事务核对身份版本，
    变了就放弃旧比分并按新链重取（旧场 3–1 不得写进该场）。"""
    fid = seed_fixture(db)
    mapping.link_fixture_sid(db, fid, "OLD", method="manual", now=T0)
    db.commit()
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home_goals SMALLINT,"
        " away_goals SMALLINT)"
    )
    con.execute("INSERT INTO fixture_universe VALUES ('OLD', 3, 1), ('NEW', 0, 2)")
    real = srct_results._universe_goals_by_sid
    state = {"calls": 0}

    def remap(duck_con, sids):
        scores = real(duck_con, sids)
        state["calls"] += 1
        if state["calls"] == 1:  # 读数据期间另一连接改链并提交
            mapping.link_fixture_sid(db, fid, "NEW", method="manual", now=T1)
            db.commit()
        return scores

    with patch.object(srct_results, "_universe_goals_by_sid", remap):
        stats = srct_results.materialize_results(
            db, con, now=datetime.fromisoformat(T2)
        )
    stored = db.execute(
        "SELECT home_goals, away_goals, source FROM draw_results WHERE fixture_id = ?",
        (fid,),
    ).fetchone()
    assert stats.imported == 1
    assert tuple(stored) == (0, 2, "srct")
    con.close()


def test_result_import_skips_a_link_whose_source_pairing_changed(db) -> None:
    """两次同步之间源侧对阵已改而链还没重核：读到的比分属于旧身份——本轮不落
    （计 identity_changed），同步把链降回待核后同样不落。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)
    con.execute("UPDATE fixture_universe SET away = '丙队' WHERE sid = 'true'")
    stats = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert (stats.imported, stats.identity_changed) == (0, 1)
    assert (
        db.execute(
            "SELECT count(*) FROM draw_results WHERE fixture_id = ?", (fid,)
        ).fetchone()[0]
        == 0
    )
    sync(db, con, now=T1)  # 同步重核：降回待核，待出面里不再有它
    stats = srct_results.materialize_results(db, con, now=datetime.fromisoformat(T2))
    assert (stats.imported, stats.identity_changed, stats.linked) == (0, 0, 0)
    con.close()


def test_result_import_gives_up_after_repeated_relinks(db) -> None:
    """读后并发改链一轮一换：至多重取三轮，仍变就留给下一拍，不落任何比分。"""
    fid = seed_fixture(db)
    mapping.link_fixture_sid(db, fid, "S0", method="manual", now=T0)
    db.commit()
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home_goals SMALLINT,"
        " away_goals SMALLINT)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES ('S0', 1, 0), ('S1', 1, 0),"
        " ('S2', 1, 0), ('S3', 1, 0)"
    )
    real = srct_results._universe_goals_by_sid
    calls = {"n": 0}

    def relink_every_read(duck_con, sids):
        calls["n"] += 1
        mapping.link_fixture_sid(db, fid, f"S{calls['n']}", method="manual", now=T1)
        db.commit()
        return real(duck_con, sids)

    with patch.object(srct_results, "_universe_goals_by_sid", relink_every_read):
        stats = srct_results.materialize_results(
            db, con, now=datetime.fromisoformat(T2)
        )
    assert (stats.imported, calls["n"]) == (0, srct_results._RELINK_RETRIES)
    assert (
        db.execute(
            "SELECT count(*) FROM draw_results WHERE fixture_id = ?", (fid,)
        ).fetchone()[0]
        == 0
    )
    con.close()


# --- 赛事门（quant-data-repair 票 02 第三批，ADR-0012 2026-11-30 修订）---


def _with_league_labels(con, **labels: str) -> None:
    """给内存 fixture_universe 补联赛列并逐行贴标签（未贴的行=标签未知）。"""
    con.execute("ALTER TABLE fixture_universe ADD COLUMN league VARCHAR")
    for sid, league in labels.items():
        con.execute(
            "UPDATE fixture_universe SET league = ? WHERE sid = ?", [league, sid]
        )


def _move_fixture_to(db, fid: int, league: str) -> None:
    competition = fx_store.upsert_competition(db, league, tier=Tier.TIER2)
    db.execute(
        "UPDATE fixtures SET competition_id = ? WHERE id = ?", (competition, fid)
    )
    db.commit()


def test_same_day_cross_competition_pair_is_not_confirmed(db) -> None:
    """票 02 留账项：同名同日、开球也一致，但两侧是两个不同赛事（已证错链
    104510 的形态——联赛杯场对上同对阵的联赛场）——不确认，原因
    ``competition_conflict``；运行面赛事改正后才确认并留版本。"""
    fid = seed_fixture(db)
    _move_fixture_to(db, fid, "英联赛杯")
    con = duck_universe([TRUE])
    _with_league_labels(con, true="英超")
    stats = sync(db, con, now=T0)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason) == ("candidate", "competition_conflict")
    row = link_row(db, fid)
    assert (row["source_match_id"], row["method"]) == ("true", "primary_key")
    assert (row["confirmed_at"], row["evidence"]) == (None, None)
    assert json.loads(row["meta"])["competition_conflict"] == {
        "runtime": "英联赛杯",
        "source": "英超",
    }
    assert "confirmed_facts" not in json.loads(row["meta"])
    assert (stats.competition_conflicts, stats.srct_alias_pairs) == (1, [])
    assert mapping.srct_sid_for_fixture_strict(db, fid) is None
    # 运行面赛事改正（官方更正归属）→ 两侧同一赛事 → 确认
    _move_fixture_to(db, fid, "英超")
    sync(db, con, now=T1)
    assert (
        mapping.srct_identity(db, fid).state,
        mapping.srct_identity(db, fid).sid,
    ) == (
        "confirmed",
        "true",
    )
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == [
        "linked",
        "confirmed",
    ]
    con.close()


def test_competition_alias_counts_as_same_competition(db) -> None:
    """归一后同一赛事=佐证：竞彩「欧冠」对源T「欧冠杯」（跨源词形差）、竞彩
    「瑞超」对日页原标签「瑞典超」都照常确认；确认事实存下两侧赛事标签。"""
    fid = seed_fixture(db)
    _move_fixture_to(db, fid, "欧冠")
    con = duck_universe([TRUE])
    _with_league_labels(con, true="欧冠杯")
    sync(db, con, now=T0)
    facts = json.loads(link_row(db, fid)["meta"])["confirmed_facts"]
    assert facts[-2:] == ["欧冠", "欧冠杯"]
    assert mapping.srct_identity(db, fid).state == "confirmed"
    _move_fixture_to(db, fid, "瑞超")
    con.execute("UPDATE fixture_universe SET league = '瑞典超' WHERE sid = 'true'")
    sync(db, con, now=T1)
    assert mapping.srct_identity(db, fid).state == "confirmed"
    assert json.loads(link_row(db, fid)["meta"])["confirmed_facts"][-2:] == [
        "瑞超",
        "瑞典超",
    ]
    con.close()


def test_competition_gate_does_not_veto_unknown_labels(db) -> None:
    """任一侧标签未知=赛事不否决：全集视图没有联赛列、源侧行联赛为空、
    当期班行联赛为空——按名字能确认的场照常确认。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    sync(db, con, now=T0)  # 无联赛列的旧形状视图
    assert mapping.srct_identity(db, fid).state == "confirmed"
    assert json.loads(link_row(db, fid)["meta"])["confirmed_facts"][-2:] == ["英超", ""]
    con.execute("ALTER TABLE fixture_universe ADD COLUMN league VARCHAR")
    con.execute("UPDATE fixture_universe SET league = '英冠' WHERE sid = 'true'")
    sync(db, con, now=T1)  # 源侧标签出现：与运行面不同 → 这时才否决
    assert mapping.srct_identity(db, fid).reason == "competition_conflict"
    con.close()


def test_live_link_competition_gate(db) -> None:
    """当期班兜底的链同样过赛事门：当期班行无联赛=不否决（照常确认）；联赛
    归一后同一赛事（日页原标签）=佐证；是别的 scope 赛事=不确认。"""
    fid = seed_fixture(db)
    con = duck_universe([])  # 全集零命中 → 走当期班兜底

    def live(league: str) -> mapping.UniverseRow:
        return mapping.UniverseRow(
            sid="live1",
            home="甲队",
            away="乙队",
            kickoff_bj=datetime(2026, 11, 26, 1, 0),
            league=league,
        )

    sync(db, con, now=T0, live_rows=[live("")])
    assert (
        mapping.srct_identity(db, fid).state,
        mapping.srct_identity(db, fid).sid,
    ) == (
        "confirmed",
        "live1",
    )
    sync(db, con, now=T1, live_rows=[live("英超")])
    assert mapping.srct_identity(db, fid).state == "confirmed"
    stats = sync(db, con, now=T2, live_rows=[live("西甲")])
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.reason, stats.competition_conflicts) == (
        "candidate",
        "competition_conflict",
        1,
    )
    con.close()


def test_competition_label_change_reverifies_confirmation(db) -> None:
    """确认事实含两侧赛事标签：源侧标签改成另一赛事、或运行面改挂别的赛事，
    下一拍都重核——对不上即降回待核并留版本；改回后重新确认。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    _with_league_labels(con, true="英超")
    sync(db, con, now=T0)
    con.execute("UPDATE fixture_universe SET league = '西甲' WHERE sid = 'true'")
    sync(db, con, now=T1)
    assert (
        mapping.srct_identity(db, fid).state,
        mapping.srct_identity(db, fid).reason,
    ) == (
        "candidate",
        "competition_conflict",
    )
    con.execute("UPDATE fixture_universe SET league = '英超' WHERE sid = 'true'")
    sync(db, con, now=T2)
    assert mapping.srct_identity(db, fid).confirmed_at == T2
    _move_fixture_to(db, fid, "英冠")
    sync(db, con, now=T3)
    assert mapping.srct_identity(db, fid).reason == "competition_conflict"
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == [
        "linked",
        "demoted_candidate",
        "confirmed",
        "demoted_candidate",
    ]
    con.close()


def test_legacy_five_fact_archive_keeps_time_when_competition_agrees(db) -> None:
    """旧存档只记前五项事实（赛事两列上线前落的链）：前五项未变且赛事门现在
    不否决 → 续用原确认时刻（不为加一维事实整表重置确认时刻、让锚前读口
    空出一拍待核），并把存档补齐到七项；赛事现在对不上则照样降回待核。"""
    fid = seed_fixture(db)
    con = duck_universe([TRUE])
    _with_league_labels(con, true="英超")
    sync(db, con, now=T0)
    meta = json.loads(link_row(db, fid)["meta"])
    assert len(meta["confirmed_facts"]) == 7
    meta["confirmed_facts"] = meta["confirmed_facts"][:5]
    db.execute(
        "UPDATE source_match_links SET meta = ? WHERE fixture_id = ?",
        (json.dumps(meta, ensure_ascii=False), fid),
    )
    db.commit()
    sync(db, con, now=T1)
    row = link_row(db, fid)
    assert row["confirmed_at"] == T0
    assert json.loads(row["meta"])["confirmed_facts"][-2:] == ["英超", "英超"]
    assert [v["reason"] for v in mapping.link_versions(db, fid)] == ["linked"]
    # 旧存档 + 赛事现在对不上：这一维没有「未变」可续用
    _move_fixture_to(db, fid, "英联赛杯")
    meta["confirmed_facts"] = meta["confirmed_facts"][:5]
    db.execute(
        "UPDATE source_match_links SET meta = ? WHERE fixture_id = ?",
        (json.dumps(meta, ensure_ascii=False), fid),
    )
    db.commit()
    sync(db, con, now=T2)
    assert mapping.srct_identity(db, fid).reason == "competition_conflict"
    con.close()
