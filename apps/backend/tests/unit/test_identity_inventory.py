"""存量身份复核与边界补测（srct-identity-followup 批 1）。

迁移复核、人工别名、轨二具名跳过、官方完场佐证、库存报告、在售链重解析
（与生产同步同一份在售判据：缺省在售窗、开球硬门；未复现的在售链单列）。
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import duckdb
import httpx
import pytest

from goalx_backend import tasks as tasks_mod
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import identity_audit, mapping, quote_evidence
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import uniform
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import _apply_chain, connect
from goalx_backend.migrations import MIGRATIONS
from goalx_backend.modelling import team_align
from goalx_backend.models import DrawResultInput, Tier

KICKOFF_UTC = "2026-11-25T17:00:00+00:00"  # 北京 11-26 01:00
BUSINESS_DATE = "2026-11-25"
T0 = "2026-11-25T08:00:00+00:00"
T1 = "2026-11-25T12:00:00+00:00"  # 审计读数之后的生产同步下一拍
SCHEMA_V72 = 72
_DECISION = datetime(2026, 11, 25, 16, 0, tzinfo=UTC)


def duck_universe(rows: list[tuple[Any, ...]]) -> duckdb.DuckDBPyConnection:
    """内存 fixture_universe（映射投影四列 + 终场比分；联赛列带缺省）。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER,"
        " league VARCHAR DEFAULT '英超')"
    )
    for row in rows:
        con.execute(
            "INSERT INTO fixture_universe (sid, home, away, kickoff, home_goals,"
            " away_goals) VALUES (?, ?, ?, ?::TIMESTAMP, ?, ?)",
            row,
        )
    return con


def sync(
    db, con, *, aliases=None, live_rows=None, now: str = T0
) -> mapping.MappingSyncStats:
    return mapping.sync_fixture_links(
        db,
        con,
        team_aliases=aliases,
        live_rows=live_rows,
        live_business_dates={BUSINESS_DATE},
        now=now,
    )


def seed(db, home: str, away: str, code: str) -> int:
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
        (fid, BUSINESS_DATE, code, code),
    )
    db.commit()
    return fid


def legacy_link(db, fid: int, sid: str, method: str, meta: dict[str, Any]) -> None:
    """升级前形态的旧链行（未确认）——模拟库存。"""
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id, method,"
        " status, meta, mapped_at) VALUES (?, 'srct', ?, ?, 'linked', ?, ?)",
        (fid, sid, method, json.dumps(meta), T0),
    )
    db.commit()


def state(db, fid: int) -> tuple[str, str | None]:
    identity = mapping.srct_identity(db, fid)
    row = db.execute(
        "SELECT evidence FROM source_match_links WHERE fixture_id = ?", (fid,)
    ).fetchone()
    return identity.state, (row["evidence"] if row else None)


def test_migration_reviews_inventory_by_stored_evidence() -> None:
    """v73 存量复核：人工/双侧直链保留确认；不可证别名与单侧链降候选并播版本。"""
    conn = connect(":memory:")
    _apply_chain(conn, MIGRATIONS[:SCHEMA_V72])
    f_manual = seed(conn, "手工队", "对手一", "900001")
    f_names = seed(conn, "直链队", "对手二", "900002")
    f_srct_alias = seed(conn, "变体队", "对手三", "900003")
    f_manual_alias = seed(conn, "人工变体队", "对手四", "900004")
    f_single = seed(conn, "单侧队", "对手五", "900005")
    team_align.set_manual_alias(conn, "对手四", "对手四B")
    legacy_link(conn, f_manual, "m", "manual", {})
    legacy_link(conn, f_names, "n", "primary_key", {"method": "primary_key"})
    legacy_link(
        conn,
        f_srct_alias,
        "a",
        "primary_key",
        {"method": "primary_key", "away_variant": "对手三B"},
    )
    legacy_link(
        conn,
        f_manual_alias,
        "b",
        "primary_key",
        {"method": "primary_key", "away_variant": "对手四B"},
    )
    legacy_link(conn, f_single, "s", "kickoff_exact", {"method": "kickoff_exact"})

    _apply_chain(conn, MIGRATIONS)

    assert state(conn, f_manual) == ("confirmed", "manual")
    assert state(conn, f_names) == ("confirmed", "names")  # 无变体=字面双侧直证
    assert state(conn, f_manual_alias) == ("confirmed", "manual_alias")
    # 自动别名命中的旧 primary_key 与单侧链：来源不可证 → 候选（不是确认）
    assert state(conn, f_srct_alias) == ("candidate", None)
    assert state(conn, f_single) == ("candidate", None)
    events = conn.execute(
        "SELECT reason, count(*) FROM source_match_link_events GROUP BY reason"
    ).fetchall()
    assert [tuple(e) for e in events] == [("seed_v73", 5)]  # 每行一粒种子版本
    conn.close()


def test_manual_alias_confirms_but_auto_alias_does_not(db) -> None:
    """可信别名=人工裁决行；候选自产的 srct 别名不参与匹配，链留在候选。"""
    con = duck_universe(
        [
            ("s1", "甲队", "乙队B", "2026-11-26 01:00:00", 1, 0),
            ("s2", "丙队", "丁队B", "2026-11-26 01:00:00", 0, 1),
        ]
    )
    f_manual = seed(db, "甲队", "乙队", "910001")
    f_auto = seed(db, "丙队", "丁队", "910002")
    team_align.set_manual_alias(db, "乙队", "乙队B")
    away_auto = int(
        db.execute(
            "SELECT away_team_id FROM fixtures WHERE id = ?", (f_auto,)
        ).fetchone()[0]
    )
    team_align.record_srct_aliases(db, [(away_auto, "丁队B")])  # 旧通道的自动别名
    sync(db, con, aliases=team_align.trusted_alias_sets(db))
    manual = mapping.srct_identity(db, f_manual)
    assert (manual.state, manual.sid) == ("confirmed", "s1")
    assert state(db, f_manual)[1] == "manual_alias"
    auto = mapping.srct_identity(db, f_auto)
    assert (auto.state, auto.reason) == ("candidate", "single_side")
    con.close()


def test_track2_capture_names_identity_refusal(db) -> None:
    """轨二：候选不落快照、返回具名原因；真实对阵行到达并确认后才采集。"""
    con = duck_universe([("wrong", "甲队", "丙队", "2026-11-26 01:00:00", 3, 1)])
    # 轨二 sharp 读口（books_complete_asof）所需视图形状（同 test_betting_funnel）
    con.execute(
        "CREATE TABLE odds_change_event (sid VARCHAR, bookmaker_id VARCHAR,"
        " market VARCHAR, published_at TIMESTAMPTZ, observed_at TIMESTAMPTZ,"
        " odds_home DOUBLE, odds_draw DOUBLE, odds_away DOUBLE, source_order INTEGER,"
        " kickoff TIMESTAMPTZ)"
    )
    con.execute(
        "CREATE TABLE bookmaker ("
        "bookmaker_id VARCHAR, match_count BIGINT, name_en VARCHAR)"
    )
    for sid in ("wrong", "true"):
        # kickoff=Silver 行自带的冗余开球列（读侧远期行隔离按它判）
        con.execute(
            "INSERT INTO odds_change_event VALUES (?, ?, '1x2',"
            " '2026-11-25 08:00:00+00', '2026-11-25 08:00:00+00', 2.0, 3.1, 4.2, 1,"
            " '2026-11-25 12:00:00+00')",
            [sid, quote_evidence.SRCT_PINNACLE_BOOK],
        )
    con.execute(
        "INSERT INTO bookmaker VALUES (?, 100, NULL)",
        [quote_evidence.SRCT_PINNACLE_BOOK],
    )
    fid = seed(db, "甲队", "乙队", "920001")
    sync(db, con)
    row = db.execute("SELECT * FROM fixtures WHERE id = ?", (fid,)).fetchone()

    def capture() -> str:
        return tasks_mod._capture_track2_fixture(
            db,
            row,
            offset=timedelta(hours=24),
            snap_type="24h",
            decision=_DECISION,
            duck_con=con,
        )

    assert capture() == "identity_candidate"
    assert db.execute("SELECT count(*) FROM track2_snapshots").fetchone()[0] == 0
    # 独立双侧证据到达（真实日页行）→ 确认 → 同一锚时刻可采
    con.execute(
        "INSERT INTO fixture_universe (sid, home, away, kickoff, home_goals,"
        " away_goals) VALUES ('true', '甲队', '乙队', '2026-11-26 01:00:00', 0, 0)"
    )
    sync(db, con)
    assert capture() == "ok"
    snapshot = db.execute("SELECT * FROM track2_snapshots").fetchone()
    assert snapshot["p_sharp_h"] is not None
    con.close()


def test_official_final_by_match_code_locates_no_conflict(db) -> None:
    """体彩官方完场按官方 ID 对齐做独立结算核对（与源T sid 无关）。"""
    con = duck_universe([("s1", "甲队", "乙队B", "2026-11-26 01:00:00", 2, 0)])
    fid = seed(db, "甲队", "乙队", "930001")
    sync(db, con)
    obs = uniform.parse_uniform_match(
        {
            "matchId": 930001,
            "matchNumStr": "周三001",
            "matchDate": BUSINESS_DATE,
            "leagueName": "英超",
            "matchResultStatus": "2",
            "poolStatus": "Normal",
            "sectionsNo999": "2:0",
            "winFlag": "H",
        }
    )
    obs.fixture_id = fid
    obs.business_date = BUSINESS_DATE
    uniform.store_observations(db, [obs], "2026-11-26T02:00:00+00:00")
    db.commit()
    counts = mapping.verify_link_evidence(
        db,
        con,
        official_finals=uniform.final_scores(db),
    )
    # 比分只定位冲突：相符只记 score_check，单侧候选仍不确认
    assert (counts["ok"], counts["confirmed"], counts["pending"]) == (1, 0, 1)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.sid) == ("candidate", None)
    meta = json.loads(
        db.execute(
            "SELECT meta FROM source_match_links WHERE fixture_id = ?", (fid,)
        ).fetchone()[0]
    )
    assert meta["score_check"] == "ok"
    con.close()


def test_inventory_audit_classifies_by_evidence(db) -> None:
    """库存复核：独立双侧证明保留、别名依赖链按独立结算三分、别名逐条出证。"""
    con = duck_universe(
        [
            ("n", "直链队", "对手二", "2026-11-26 01:00:00", 1, 0),
            ("a", "变体队", "对手三B", "2026-11-26 01:00:00", 2, 1),
            ("d", "争议队", "对手六B", "2026-11-26 01:00:00", 0, 3),
            ("u", "待核队", "对手七B", "2026-11-26 01:00:00", None, None),
        ]
    )
    f_names = seed(db, "直链队", "对手二", "940001")
    f_ok = seed(db, "变体队", "对手三", "940002")
    f_bad = seed(db, "争议队", "对手六", "940003")
    f_none = seed(db, "待核队", "对手七", "940004")
    for fid, alias in ((f_ok, "对手三B"), (f_bad, "对手六B"), (f_none, "对手七B")):
        away_id = int(
            db.execute(
                "SELECT away_team_id FROM fixtures WHERE id = ?", (fid,)
            ).fetchone()[0]
        )
        team_align.record_srct_aliases(db, [(away_id, alias)])
    legacy_link(db, f_names, "n", "primary_key", {})
    legacy_link(db, f_ok, "a", "primary_key", {"away_variant": "对手三B"})
    legacy_link(db, f_bad, "d", "primary_key", {"away_variant": "对手六B"})
    legacy_link(db, f_none, "u", "primary_key", {"away_variant": "对手七B"})
    # 独立赛果（官方来源）：相符 / 不符 / 无
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=f_ok, home_goals=2, away_goals=1, source="sporttery.cn"
            ),
            DrawResultInput(
                fixture_id=f_bad, home_goals=1, away_goals=0, source="sporttery.cn"
            ),
        ],
    )
    db.commit()

    report = identity_audit.review_links(
        db, con, trusted_aliases={}, alias_rows=team_align.nonself_srct_aliases(db)
    )
    verdicts = {link["fixture_id"]: link["verdict"] for link in report["links"]}
    assert verdicts == {
        f_names: "confirmed",
        f_ok: "corroborated",
        f_bad: "disputed",
        f_none: "unverified",
    }
    assert report["summary"]["confirmed"] == 1
    assert report["summary"]["aliases_untrusted"] == 3
    by_alias = {a["alias"]: a for a in report["aliases"]}
    assert by_alias["对手三B"]["verdicts"] == {"corroborated": 1}
    assert by_alias["对手六B"]["verdicts"] == {"disputed": 1}
    assert by_alias["对手七B"]["verdicts"] == {"unverified": 1}
    con.close()


def test_tasks_inventory_audit_apply_reverifies_whole_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI 面：--apply 全量重解析+独立结算核验后出报告，并附影响读口。

    语料树自带（当期班空表）：只读路径不再替缺席的 checkpoint 建库——缺席
    即当期班未知、报告降级，见 ``..._never_creates_the_corpus_tree``。"""
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path / "corpus"))
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ensure_tree()
    finally:
        store.close()
    con = duck_universe(
        [
            ("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1),
            ("legacy", "旧队", "旧对手B", "2026-11-26 01:00:00", 2, 2),
        ]
    )

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        f_true = seed(conn, "真队", "真对手", "950001")
        f_old = seed(conn, "旧队", "旧对手", "950002")
        # 活窗外历史场（scan_all 才会重解析）+ 不可证别名命中的旧 primary_key
        conn.execute(
            "UPDATE match_codes SET business_date = '2026-10-01' WHERE fixture_id = ?",
            (f_old,),
        )
        conn.execute(
            "UPDATE fixtures SET kickoff_utc = '2026-10-02T17:00:00+00:00'"
            " WHERE id = ?",
            (f_old,),
        )
        con.execute(
            "UPDATE fixture_universe SET kickoff = TIMESTAMP '2026-10-03 01:00:00'"
            " WHERE sid = 'legacy'"
        )
        legacy_link(conn, f_old, "legacy", "primary_key", {"away_variant": "旧对手B"})
        away_id = int(
            conn.execute(
                "SELECT away_team_id FROM fixtures WHERE id = ?", (f_old,)
            ).fetchone()[0]
        )
        team_align.record_srct_aliases(conn, [(away_id, "旧对手B")])
    report = tasks_mod.identity_inventory_audit()  # 只读：不写链面
    assert report["applied"] is None
    assert report["degraded"] is False
    with tasks_mod.task_conn() as conn:
        assert state(conn, f_true)[0] == "unlinked"  # 尚未同步
    report = tasks_mod.identity_inventory_audit(apply=True)
    assert report["applied"] is not None
    verdicts = {link["fixture_id"]: link["verdict"] for link in report["links"]}
    assert verdicts[f_true] == "confirmed"  # 活窗外同样被重解析确认
    assert verdicts[f_old] == "unverified"  # 别名不可证且无比分=暂留待核
    con.close()


def test_demoted_inventory_link_survives_recheck_and_stays_reviewable(db) -> None:
    """降级的别名依赖库存链不得在首个复核拍被撤——证据不足暂留待核：存量复核
    读得到它并保留原 sid，研究读口也不把它当成「完全无链」重新放开单侧兜底。"""
    fid = seed(db, "甲队", "乙队", "940001")
    # 库存旧链：两侧都要经已不可信的别名才对得上 universe（新规则下无任何解析路径）
    legacy_link(
        db,
        fid,
        "s1",
        "primary_key",
        {"method": "primary_key", "home_variant": "甲队B", "away_variant": "乙队B"},
    )
    con = duck_universe([("s1", "甲队B", "乙队B", "2026-11-26 01:00:00", 1, 0)])
    # 固定业务日并入扫描窗：旧链是直写行（无版本留痕），复核集够不着它，只能
    # 靠业务日进扫描窗——不固定则滑出真实当期 ±2 天后被 stale_skipped
    stats = mapping.sync_fixture_links(
        db, con, live_rows=[], live_business_dates={BUSINESS_DATE}, recheck_linked=True
    )
    assert stats.unmapped == 1
    assert state(db, fid) == ("candidate", None)
    row = db.execute(
        "SELECT source_match_id FROM source_match_links WHERE fixture_id = ?", (fid,)
    ).fetchone()
    assert row["source_match_id"] == "s1"  # 行保留，原 sid 可追溯
    assert mapping.srct_sid_for_research(db, fid) == (None, False)
    report = identity_audit.review_links(db, con)
    assert [
        (link["fixture_id"], link["sid"], link["recheck"]) for link in report["links"]
    ] == [(fid, "s1", "unresolved")]
    con.close()


def _paths(report: identity_audit.InventoryReport) -> dict[int, tuple[str, str]]:
    """fixture_id → (重解析路径, 判定)。"""
    return {
        link["fixture_id"]: (link["recheck"], link["verdict"])
        for link in report["links"]
    }


def test_tasks_inventory_audit_rechecks_live_links_with_shift_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI 面：当期班行经编排层交给复核（与生产同步同一读口）——在售链按字面名
    重解析成功=confirmed，不再混进「别名依赖」桶；只读与 --apply 同读，applied
    块照旧。"""
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path / "corpus"))
    # 固定业务日：在售窗（当期 ±1 天）不随墙钟漂
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.upsert_shift_match(
            {
                "sid": "live1",
                "league": "英超",
                "home": "在售队",
                "away": "在售对手",
                "kickoff_utc": KICKOFF_UTC,
                "in_scope": True,
                "beats": 1,
                "last_beat_at": T0,
            }
        )
    finally:
        store.close()
    # 在售场尚未进已物化全集；另一条是别名依赖的旧链（独立结算相符；开球与
    # fixture 不同刻，单侧兜底也走不通）
    con = duck_universe([("a", "变体队", "对手三B", "2026-11-26 03:00:00", 2, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        f_live = seed(conn, "在售队", "在售对手", "960001")
        f_alias = seed(conn, "变体队", "对手三", "960002")
        away_id = int(
            conn.execute(
                "SELECT away_team_id FROM fixtures WHERE id = ?", (f_alias,)
            ).fetchone()[0]
        )
        team_align.record_srct_aliases(conn, [(away_id, "对手三B")])
        legacy_link(conn, f_alias, "a", "primary_key", {"away_variant": "对手三B"})
        import_draw_results(
            conn,
            [
                DrawResultInput(
                    fixture_id=f_alias,
                    home_goals=2,
                    away_goals=1,
                    source="sporttery.cn",
                )
            ],
        )
        conn.commit()

    applied = tasks_mod.identity_inventory_audit(apply=True)
    assert applied["applied"] is not None
    assert set(applied["applied"]) == {"sync", "evidence"}  # applied 块照旧
    sync_stats = cast("dict[str, object]", applied["applied"]["sync"])
    assert sync_stats["live_linked"] == 1
    paths = {f_live: ("names", "confirmed"), f_alias: ("unresolved", "corroborated")}
    assert _paths(applied) == paths
    assert (applied["summary"]["confirmed"], applied["summary"]["corroborated"]) == (
        1,
        1,
    )

    read_only = tasks_mod.identity_inventory_audit()
    assert read_only["applied"] is None
    assert read_only["degraded"] is False
    assert _paths(read_only) == paths
    con.close()


def test_read_only_inventory_audit_never_creates_the_corpus_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint_tables
) -> None:
    """只读审计不在语料树里建库：语料根缺席时，当期班读口走到底层会 ``mkdir``
    并建出 ``checkpoint.db``——只读的 ``identity-audit`` 在语料树里留下目录和
    库文件。修后只读路径见 checkpoint 库文件不存在就不建，当期班当未知、报告
    降级；``--apply`` 照常（它本来就要写）。"""
    missing = tmp_path / "no-corpus"
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(missing))
    con = duck_universe([("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        fid = seed(conn, "真队", "真对手", "970001")

    report = tasks_mod.identity_inventory_audit()
    assert (report["applied"], report["degraded"]) == (None, True)
    assert not missing.exists()

    applied = tasks_mod.identity_inventory_audit(apply=True)
    assert applied["applied"] is not None
    assert (applied["degraded"], (missing / "checkpoint.db").exists()) == (False, True)
    built = checkpoint_tables(missing / "checkpoint.db")
    assert built is not None  # --apply 照常建库
    assert "srct_shift_matches" in built  # 也照常建表
    assert _paths(applied) == {fid: ("names", "confirmed")}
    con.close()


def test_read_only_inventory_audit_does_not_create_missing_checkpoint_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint_tables, old_checkpoint
) -> None:
    """只读审计遇「库在、表缺」的旧 checkpoint：不得幂等建表，当期班当未知、报告
    降级。修前只堵了「库不存在时建库」——库在表缺时仍走常规连接，建出全部表，
    并把空表读成「已知空」（``degraded=False``）。"""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    checkpoint = old_checkpoint(corpus / "checkpoint.db")  # 旧库：文件在、零张表
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(corpus))
    con = duck_universe([("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        seed(conn, "真队", "真对手", "970002")

    report = tasks_mod.identity_inventory_audit()

    assert (report["applied"], report["degraded"]) == (None, True)
    assert checkpoint_tables(checkpoint) == []
    con.close()


def test_live_mapping_rows_defaults_to_not_creating_the_checkpoint(
    tmp_path: Path, checkpoint_tables, old_checkpoint
) -> None:
    """``_live_mapping_rows`` 缺省不建库建表（安全缺省）：票 06 的毛病正是只读
    调用方漏传 ``allow_create=False``——修前缺省 ``True``，只读报表只要漏传就在
    语料树里建库建表。修后什么都不传即只读：库文件缺席、库在表缺都返回 None
    （未知），语料树里不留任何东西；建库旗只能按关键字显式传。"""
    missing = tmp_path / "no-corpus"
    assert tasks_mod._live_mapping_rows(missing) is None
    assert not missing.exists()

    old = tmp_path / "old-corpus"
    old.mkdir()
    checkpoint = old_checkpoint(old / "checkpoint.db")  # 旧库：零张表
    assert tasks_mod._live_mapping_rows(old) is None
    assert checkpoint_tables(checkpoint) == []

    with pytest.raises(TypeError):
        tasks_mod._live_mapping_rows(missing, True)  # 旗只能按关键字传


def _tree(root: Path) -> list[tuple[Path, int]]:
    """语料树下的文件清单（相对路径 + 字节数，排序）：只读点查前后逐项比对。"""
    return [
        (path.relative_to(root), path.stat().st_size)
        for path in sorted(root.rglob("*"))
    ]


def _seed_live_shift_match(root: Path) -> None:
    """经常规写口给当期班种一场（顺带建库建表）。"""
    store = CorpusStore(root)
    try:
        store.upsert_shift_match(
            {
                "sid": "970004",
                "league": "英超",
                "home": "在售队",
                "away": "在售对手",
                "kickoff_utc": KICKOFF_UTC,
                "in_scope": True,
                "beats": 1,
                "last_beat_at": T0,
            }
        )
    finally:
        store.close()


def test_live_mapping_rows_treats_a_corrupt_checkpoint_as_unknown(
    tmp_path: Path,
) -> None:
    """只读点查的「打不开即未知」要经得住库**损坏**：``checkpoint.db`` 是垃圾头
    （不是 SQLite 库）——只读连接连得上，第一条查询才抛 ``sqlite3.DatabaseError``。
    ``CorpusStore.shift_matches_if_present`` 自己只把「打不开」收成 None，这一类由
    ``_live_mapping_rows`` 兜成未知（None，空≠无：报表降级，不当「已知空」去撤
    链），且语料树原样：坏库不修、不截、不另建。"""
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    garbage = b"this is not a sqlite database header at all\n" * 128
    (corpus / "checkpoint.db").write_bytes(garbage)
    before = _tree(tmp_path)

    assert tasks_mod._live_mapping_rows(corpus) is None

    assert _tree(tmp_path) == before
    assert (corpus / "checkpoint.db").read_bytes() == garbage


def test_live_mapping_rows_treats_a_locked_checkpoint_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只读点查的「打不开即未知」同样要经得住库被**别的连接持锁**
    （``BEGIN EXCLUSIVE``，如夜班建档正在写）：只读连接的查询等到超时抛
    ``sqlite3.OperationalError``，``_live_mapping_rows`` 兜成未知（None），语料树
    里不多出任何文件。被测连接的等锁上限压到几十毫秒——缺省 5 秒，测试不等它；
    持锁连接先开，不受补丁影响。"""
    corpus = tmp_path / "corpus"
    _seed_live_shift_match(corpus)
    before = _tree(tmp_path)
    assert [row.sid for row in tasks_mod._live_mapping_rows(corpus) or ()] == [
        "970004"
    ]  # 库本身读得出：下面的 None 只会来自持锁

    real_connect = sqlite3.connect

    def connect_with_short_wait(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        kwargs.setdefault("timeout", 0.05)
        return real_connect(*args, **kwargs)

    holder = sqlite3.connect(corpus / "checkpoint.db")
    try:
        holder.execute("BEGIN EXCLUSIVE")
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", connect_with_short_wait)
            assert tasks_mod._live_mapping_rows(corpus) is None
            assert _tree(tmp_path) == before
    finally:
        holder.rollback()
        holder.close()


def test_mapping_sync_still_builds_the_missing_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, checkpoint_tables
) -> None:
    """生产同步是唯一要建的调用方：显式 ``allow_create=True``，缺省翻转后行为
    不变——checkpoint 库文件缺席时照旧建库建表，当期班读成「已知空」（空表，不是
    未知 ``None``）：同步不因当期班降级，在售窗内的场照常处置；建档后的当期班行
    也照常参与在售兜底。"""
    missing = tmp_path / "no-corpus"
    checkpoint = missing / "checkpoint.db"
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(missing))
    # 钉住业务日：BUSINESS_DATE 的场恒在缺省在售窗内（窗=当期 ±1 天）
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: "2026-11-26"
    )
    con = duck_universe([("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        seed(conn, "在售队", "在售对手", "970003")  # 已物化全集里没有：只能靠当期班兜底

    stats = tasks_mod.mapping_sync()

    built = checkpoint_tables(checkpoint)
    assert built is not None  # 照旧建库
    assert "srct_shift_matches" in built  # 也照旧建表
    # 已知空：窗口内的场走 live 兜底判未映射，不当「未知」降级
    assert (stats["degraded"], stats["live_linked"], stats["unmapped"]) == (None, 0, 1)

    store = CorpusStore(missing)  # 生产采集给在售场建档后的下一拍
    try:
        store.upsert_shift_match(
            {
                "sid": "970003",
                "league": "英超",
                "home": "在售队",
                "away": "在售对手",
                "kickoff_utc": KICKOFF_UTC,
                "in_scope": True,
                "beats": 1,
                "last_beat_at": T0,
            }
        )
    finally:
        store.close()
    again = tasks_mod.mapping_sync()
    assert (again["degraded"], again["live_linked"], again["unmapped"]) == (None, 1, 0)
    con.close()


def test_review_links_live_fallback_keeps_sync_gates(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在售重解析与生产同步同一判据：开球越界（>10min）或业务日出了在售窗
    （当期 ±1 天）的场不查当期班——当期班档案是累积表，不设门会把生产不会
    落的链判成 confirmed。"""
    con = duck_universe([])  # 在售场：已物化全集尚未锚定
    fid = seed(db, "在售队", "在售对手", "960001")
    on_sale = mapping.UniverseRow(
        sid="live1",
        home="在售队",
        away="在售对手",
        kickoff_bj=datetime(2026, 11, 26, 1, 0),
    )
    drifted = mapping.UniverseRow(
        sid="live1",
        home="在售队",
        away="在售对手",
        kickoff_bj=datetime(2026, 11, 26, 1, 20),
    )
    assert sync(db, con, live_rows=[on_sale]).live_linked == 1
    assert state(db, fid) == ("confirmed", "names")

    def recheck(today: str, live_rows: list[mapping.UniverseRow]) -> str:
        monkeypatch.setattr(fx_store, "beijing_business_date", lambda now=None: today)
        report = identity_audit.review_links(db, con, live_rows=live_rows)
        return report["links"][0]["recheck"]

    assert recheck(BUSINESS_DATE, [on_sale]) == "names"
    assert recheck(BUSINESS_DATE, [drifted]) == "unresolved"
    assert recheck("2026-11-23", [on_sale]) == "unresolved"
    # 空≠无：当期班未知=在售链无从重解析，报告降级；已知空才是完整读数
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    unknown = identity_audit.review_links(db, con)
    assert (unknown["degraded"], unknown["links"][0]["recheck"]) == (
        True,
        "unresolved",
    )
    known_empty = identity_audit.review_links(db, con, live_rows=[])
    assert (known_empty["degraded"], known_empty["links"][0]["recheck"]) == (
        False,
        "unresolved",
    )
    con.close()


def test_review_links_live_fallback_names_alias_and_single_side(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在售重解析的路径与 universe 路径同名同义：经可信别名双侧=manual_alias
    （独立双侧证明），单侧=single_side（候选，无比分=unverified）。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([])
    live = [
        mapping.UniverseRow(
            sid="live1",
            home="别名队",
            away="客队B",
            kickoff_bj=datetime(2026, 11, 26, 1, 0),
        ),
        mapping.UniverseRow(
            sid="live2",
            home="单侧队",
            away="客队C",
            kickoff_bj=datetime(2026, 11, 26, 1, 0),
        ),
    ]
    f_alias = seed(db, "别名队", "客队", "960001")
    f_single = seed(db, "单侧队", "另一客", "960002")
    team_align.set_manual_alias(db, "客队", "客队B")
    trusted = team_align.trusted_alias_sets(db)
    assert sync(db, con, aliases=trusted, live_rows=live).live_linked == 2

    report = identity_audit.review_links(
        db, con, trusted_aliases=trusted, live_rows=live
    )
    assert _paths(report) == {
        f_alias: ("manual_alias", "confirmed"),
        f_single: ("single_side", "unverified"),
    }
    con.close()


_ON_SALE_KICKOFF = datetime(2026, 11, 26, 1, 0)  # 北京墙钟，与 KICKOFF_UTC 同刻


def _shift_row(sid: str, kickoff_bj: datetime) -> mapping.UniverseRow:
    """在售队/在售对手的当期班行（sid 与开球由用例给）。"""
    return mapping.UniverseRow(
        sid=sid, home="在售队", away="在售对手", kickoff_bj=kickoff_bj
    )


@pytest.mark.parametrize(
    ("shift_rows", "sid_after_beat"),
    [
        pytest.param([], None, id="当期班查不到"),
        pytest.param([_shift_row("live9", _ON_SALE_KICKOFF)], "live9", id="当期班另指"),
        pytest.param(
            [_shift_row("live1", _ON_SALE_KICKOFF + timedelta(minutes=20))],
            None,
            id="开球越界",
        ),
    ],
)
def test_review_links_unreproduced_live_literal_link_is_its_own_bucket(
    db,
    monkeypatch: pytest.MonkeyPatch,
    shift_rows: list[mapping.UniverseRow],
    sid_after_beat: str | None,
) -> None:
    """在售窗内、库里按字面名确认、但按当前当期班复现不出的链不是别名依赖：
    单列 ``live_unresolved``（进 summary），不进 ``corroborated``。它只是只读
    路径的过渡读数——同一批当期班行交给生产同步，下一拍就撤链或改指。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([])
    fid = seed(db, "在售队", "在售对手", "960001")
    assert (
        sync(db, con, live_rows=[_shift_row("live1", _ON_SALE_KICKOFF)]).live_linked
        == 1
    )
    assert state(db, fid) == ("confirmed", "names")  # 在售期落下的字面确认链

    report = identity_audit.review_links(db, con, live_rows=shift_rows)
    assert _paths(report) == {fid: ("unresolved", "live_unresolved")}
    assert (
        report["summary"]["corroborated"],
        report["summary"]["live_unresolved"],
    ) == (
        0,
        1,
    )
    assert report["degraded"] is False
    # 当期班未知（空≠无）同样不进 corroborated，由 degraded=1 标明读数不作数
    unknown = identity_audit.review_links(db, con)
    assert (_paths(unknown)[fid], unknown["degraded"]) == (
        ("unresolved", "live_unresolved"),
        True,
    )

    # 过渡读数：生产同步拿同一批行跑一拍，库里随之撤链（查不到/越界）或改指（另指）
    sync(db, con, live_rows=shift_rows)
    identity = mapping.srct_identity(db, fid)
    assert (identity.state, identity.sid) == (
        ("unlinked", None) if sid_after_beat is None else ("confirmed", sid_after_beat)
    )
    after = identity_audit.review_links(db, con, live_rows=shift_rows)
    assert _paths(after) == (
        {} if sid_after_beat is None else {fid: ("names", "confirmed")}
    )
    assert after["summary"]["live_unresolved"] == 0
    con.close()


def test_review_links_alias_dependent_chains_stay_corroborated(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """别名依赖的链照旧 ``corroborated``（别把老行为改坏）：旧链经不可信自动别名
    命中、以及经可信别名确认但当前复现不出——两者都依赖别名，不进在售链桶。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([("a", "变体队", "对手三B", "2026-11-26 03:00:00", 2, 1)])
    f_auto = seed(db, "变体队", "对手三", "960002")
    away_id = int(
        db.execute(
            "SELECT away_team_id FROM fixtures WHERE id = ?", (f_auto,)
        ).fetchone()[0]
    )
    team_align.record_srct_aliases(db, [(away_id, "对手三B")])
    legacy_link(db, f_auto, "a", "primary_key", {"away_variant": "对手三B"})
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=f_auto, home_goals=2, away_goals=1, source="sporttery.cn"
            )
        ],
    )
    db.commit()
    # 经可信别名确认的在售链（证据 manual_alias）；当期班随后查不到
    f_manual = seed(db, "别名队", "客队", "960003")
    team_align.set_manual_alias(db, "客队", "客队B")
    trusted = team_align.trusted_alias_sets(db)
    live = [
        mapping.UniverseRow(
            sid="live2", home="别名队", away="客队B", kickoff_bj=_ON_SALE_KICKOFF
        )
    ]
    assert sync(db, con, aliases=trusted, live_rows=live).live_linked == 1
    assert state(db, f_manual) == ("confirmed", "manual_alias")

    report = identity_audit.review_links(
        db,
        con,
        trusted_aliases=trusted,
        alias_rows=team_align.nonself_srct_aliases(db),
        live_rows=[],
    )
    assert _paths(report) == {
        f_auto: ("unresolved", "corroborated"),
        f_manual: ("unresolved", "corroborated"),
    }
    assert (
        report["summary"]["corroborated"],
        report["summary"]["live_unresolved"],
    ) == (
        2,
        0,
    )
    con.close()


def _rechecks(report: identity_audit.InventoryReport) -> dict[int, str]:
    """fixture_id → 重解析路径。"""
    return {link["fixture_id"]: link["recheck"] for link in report["links"]}


def _linked_on_sale_fixture(
    db, con: duckdb.DuckDBPyConnection
) -> tuple[int, mapping.UniverseRow]:
    """在售场经当期班落一条字面确认链；返回 (fixture_id, 当期班行)。"""
    fid = seed(db, "在售队", "在售对手", "960001")
    on_sale = _shift_row("live1", _ON_SALE_KICKOFF)
    assert sync(db, con, live_rows=[on_sale]).live_linked == 1
    return fid, on_sale


def _universe_add(con: duckdb.DuckDBPyConnection, *rows: tuple[Any, ...]) -> None:
    """已物化全集里加行（列同 ``duck_universe`` 的插入形态）。"""
    for row in rows:
        con.execute(
            "INSERT INTO fixture_universe (sid, home, away, kickoff, home_goals,"
            " away_goals) VALUES (?, ?, ?, ?::TIMESTAMP, ?, ?)",
            row,
        )


def _fix_business_date(monkeypatch: pytest.MonkeyPatch, day: str) -> None:
    """把当期业务日钉住（在售窗/扫描窗都不随墙钟漂）。"""
    monkeypatch.setattr(fx_store, "beijing_business_date", lambda now=None: day)


def test_literal_live_link_repointed_by_the_universe_is_live_unresolved(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审查例①：在售字面链落定后，已物化全集出现同日同名的另一场——重解析
    ``other_sid``。库里这条链的证据仍是字面名，不是别名依赖，不得落进
    ``corroborated``。修前判据只认 ``unresolved``，这类链被兜底成
    ``corroborated``。"""
    _fix_business_date(monkeypatch, BUSINESS_DATE)
    con = duck_universe([])
    fid, on_sale = _linked_on_sale_fixture(db, con)
    _universe_add(con, ("u1", "在售队", "在售对手", "2026-11-26 01:00:00", 1, 0))

    report = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert _paths(report) == {fid: ("other_sid", "live_unresolved")}
    assert report["summary"]["corroborated"] == 0
    # 过渡读数：生产同步拿同一批输入跑一拍即改指，读数随之收敛
    sync(db, con, live_rows=[on_sale], now=T1)
    assert mapping.srct_identity(db, fid).sid == "u1"
    after = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert (_paths(after), after["summary"]["live_unresolved"]) == (
        {fid: ("names", "confirmed")},
        0,
    )
    con.close()


def test_literal_live_link_made_ambiguous_by_the_universe_is_live_unresolved(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审查例②：全集出现两场同名不同开球——重解析 ``ambiguous_candidates``。
    同例①，不是别名依赖，不进 ``corroborated``。"""
    _fix_business_date(monkeypatch, BUSINESS_DATE)
    con = duck_universe([])
    fid, on_sale = _linked_on_sale_fixture(db, con)
    _universe_add(
        con,
        ("u1", "在售队", "在售对手", "2026-11-26 02:00:00", 1, 0),
        ("u2", "在售队", "在售对手", "2026-11-26 03:00:00", 0, 0),
    )

    report = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert _paths(report) == {fid: ("ambiguous_candidates", "live_unresolved")}
    assert report["summary"]["corroborated"] == 0
    # 过渡读数：生产同步拿同一批输入跑一拍即落歧义候选，读数随之离开本桶
    sync(db, con, live_rows=[on_sale], now=T1)
    assert mapping.srct_identity(db, fid).state == "ambiguous"
    after = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert after["summary"]["live_unresolved"] == 0
    con.close()


def test_literal_live_link_outside_the_live_window_is_live_unresolved(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """审查例③：业务日滑到当期 +2 天——出了在售窗，审计不再查当期班，重解析
    ``unresolved``。修前判据以在售窗为条件，这类链落进 ``corroborated``。"""
    con = duck_universe([])
    fid, on_sale = _linked_on_sale_fixture(db, con)
    next_but_one = (date.fromisoformat(BUSINESS_DATE) + timedelta(days=2)).isoformat()
    _fix_business_date(monkeypatch, next_but_one)

    report = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert _paths(report) == {fid: ("unresolved", "live_unresolved")}
    assert report["summary"]["corroborated"] == 0
    # 过渡读数：生产同步按同一缺省窗跑一拍——窗外不兜底，已确认链撤除
    mapping.sync_fixture_links(db, con, live_rows=[on_sale], now=T1)
    assert mapping.srct_identity(db, fid).state == "unlinked"
    after = identity_audit.review_links(db, con, live_rows=[on_sale])
    assert (_paths(after), after["summary"]["live_unresolved"]) == ({}, 0)
    con.close()


def test_review_links_agrees_with_sync_on_default_live_window(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对照：同一批当期班行，审计的重解析结论 == 生产同步的解析结果。缺省在售窗
    （当期 ±1 天）与开球硬门（±10min，含界）在两侧是同一份判据——逐日各一场钉
    窗的边界（±1 天内重解析得出、±2 天不查当期班）；审计读数先于生产同步指出
    窗外两场会被撤，那一拍跑完两侧仍逐场一致。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([])
    kickoff_bj = datetime(2026, 11, 26, 1, 0)
    today = date.fromisoformat(BUSINESS_DATE)
    live: list[mapping.UniverseRow] = []
    by_day: dict[int, int] = {}
    for offset in (-2, -1, 0, 1, 2):
        home = f"窗{offset}队"
        fid = seed(db, home, "对手", f"96100{offset + 2}")
        business_date = (today + timedelta(days=offset)).isoformat()
        db.execute(
            "UPDATE match_codes SET business_date = ? WHERE fixture_id = ?",
            (business_date, fid),
        )
        live.append(
            mapping.UniverseRow(
                sid=f"L{offset}", home=home, away="对手", kickoff_bj=kickoff_bj
            )
        )
        by_day[offset] = fid
    gate: dict[str, int] = {}
    for label, drift in (
        ("界内", timedelta(minutes=10)),
        ("界外", timedelta(minutes=10, seconds=1)),
    ):
        home = f"门{label}队"
        fid = seed(db, home, "对手", f"96101{len(gate)}")
        live.append(
            mapping.UniverseRow(
                sid=f"G{label}", home=home, away="对手", kickoff_bj=kickoff_bj + drift
            )
        )
        gate[label] = fid
    db.commit()

    # 在售期：各场业务日都曾在窗内，窗内各场经当期班落链（开球越界那场不落）
    every_day = {(today + timedelta(days=o)).isoformat() for o in (-2, -1, 0, 1, 2)}
    first = mapping.sync_fixture_links(
        db, con, live_rows=live, live_business_dates=every_day, now=T0
    )
    assert (first.live_linked, first.live_kickoff_rejected) == (6, 1)
    assert mapping.srct_identity(db, gate["界外"]).state == "unlinked"

    # 缺省在售窗：±1 天内的场查当期班（重解析得出），±2 天的不查（复现不出）
    inside = {fid: "names" for o, fid in by_day.items() if abs(o) <= 1}
    outside = {fid: "unresolved" for o, fid in by_day.items() if abs(o) == 2}
    before = _rechecks(identity_audit.review_links(db, con, live_rows=live))
    assert before == {**inside, **outside, gate["界内"]: "names"}

    # 生产同步按同一缺省窗跑一拍：窗外两场撤链，其余照旧——与审计的预读一致
    beat = mapping.sync_fixture_links(db, con, live_rows=live, recheck_linked=True)
    assert (beat.live_linked, beat.live_kickoff_rejected) == (4, 1)
    assert [mapping.srct_identity(db, by_day[o]).state for o in (-2, 2)] == [
        "unlinked",
        "unlinked",
    ]
    after = _rechecks(identity_audit.review_links(db, con, live_rows=live))
    assert after == {**inside, gate["界内"]: "names"}
    con.close()


def test_live_gate_is_shared_by_sync_and_audit(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """开球硬门只此一份（``mapping.resolve_live``）：生产同步与身份审计都经它取
    结论——在同一处把门收紧，同步不再落在售链、审计也不再判 names。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([])
    fid, on_sale = _linked_on_sale_fixture(db, con)
    assert _rechecks(identity_audit.review_links(db, con, live_rows=[on_sale])) == {
        fid: "names"
    }
    resolve = mapping.resolve_live

    def gate_shut(live_index, home_variants, away_variants, kickoff_utc):
        resolution, _within_gate = resolve(
            live_index, home_variants, away_variants, kickoff_utc
        )
        return resolution, False

    monkeypatch.setattr(mapping, "resolve_live", gate_shut)
    assert _rechecks(identity_audit.review_links(db, con, live_rows=[on_sale])) == {
        fid: "unresolved"
    }
    beat = mapping.sync_fixture_links(
        db, con, live_rows=[on_sale], recheck_linked=True, now=T0
    )
    assert (beat.live_linked, beat.live_kickoff_rejected) == (0, 1)
    assert mapping.srct_identity(db, fid).state == "unlinked"
    con.close()


def test_default_live_window_is_shared_by_sync_and_audit(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缺省在售窗只此一份（``mapping.default_live_window``）：在同一处把窗清空，
    同步把在售场当窗外（不兜底、撤链），审计同样不查当期班。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: BUSINESS_DATE
    )
    con = duck_universe([])
    fid, on_sale = _linked_on_sale_fixture(db, con)
    monkeypatch.setattr(mapping, "default_live_window", lambda today: frozenset())
    assert _rechecks(identity_audit.review_links(db, con, live_rows=[on_sale])) == {
        fid: "unresolved"
    }
    beat = mapping.sync_fixture_links(
        db, con, live_rows=[on_sale], recheck_linked=True, now=T0
    )
    assert (beat.live_linked, beat.unmapped) == (0, 1)
    assert mapping.srct_identity(db, fid).state == "unlinked"
    con.close()


def test_ambiguous_link_without_sid_is_not_counted_as_manual(db) -> None:
    """歧义行（``status='ambiguous'``、``sid`` 为空）无从重解析：修前跳过重解析的行
    落缺省的 ``recheck="manual"``，被记进「人工链」桶——``manual`` 虚高、
    ``ambiguous`` 虚低。修后给明确的 ``no_sid``，判定归 ``ambiguous``。"""
    con = duck_universe(
        [
            ("u1", "同名队", "同名对手", "2026-11-26 02:00:00", 1, 0),
            ("u2", "同名队", "同名对手", "2026-11-26 03:00:00", 0, 0),
        ]
    )
    fid = seed(db, "同名队", "同名对手", "962013")
    assert sync(db, con).ambiguous == 1  # 全集同名两场 → 落歧义行
    row = db.execute(
        "SELECT source_match_id, status FROM source_match_links WHERE fixture_id = ?",
        (fid,),
    ).fetchone()
    assert (row["source_match_id"], row["status"]) == (None, "ambiguous")

    report = identity_audit.review_links(db, con, live_rows=[])
    assert _paths(report) == {fid: ("no_sid", "ambiguous")}
    assert (report["summary"]["ambiguous"], report["summary"]["manual"]) == (1, 0)
    con.close()


def test_manual_link_stays_in_the_manual_bucket(db) -> None:
    """人工链（``method='manual'``）不经重解析，判定仍是 ``manual``（别改坏）。"""
    con = duck_universe([])
    fid = seed(db, "手工队", "对手四", "962014")
    mapping.link_fixture_sid(db, fid, "m1", method="manual", now=T0)

    report = identity_audit.review_links(db, con, live_rows=[])
    assert _paths(report) == {fid: ("manual", "manual")}
    assert report["summary"]["manual"] == 1
    con.close()


def test_without_the_corpus_bridge_unrechecked_links_are_not_manual(db) -> None:
    """语料桥缺席（``duck_con=None``，报告降级）：所有行都没重解析。修前非人工链
    落缺省的 ``recheck="manual"``、连同歧义行一起被记成人工链；修后单列
    ``not_rechecked``——没复核不是证据结论，既不进 ``manual``，也不冒充
    ``unverified``（那是待人工裁决的清单）。人工链与歧义链的判定不依赖桥，
    各归各桶。"""
    con = duck_universe(
        [
            ("n", "直链队", "对手二", "2026-11-26 01:00:00", 1, 0),
            ("u1", "同名队", "同名对手", "2026-11-26 02:00:00", 1, 0),
            ("u2", "同名队", "同名对手", "2026-11-26 03:00:00", 0, 0),
        ]
    )
    f_names = seed(db, "直链队", "对手二", "962011")
    f_ambiguous = seed(db, "同名队", "同名对手", "962013")
    f_manual = seed(db, "手工队", "对手四", "962014")
    assert sync(db, con).linked == 1  # 直链队落字面确认链；同名队落歧义行
    mapping.link_fixture_sid(db, f_manual, "m1", method="manual", now=T0)

    report = identity_audit.review_links(db, None, live_rows=[])
    assert report["degraded"] is True
    assert _paths(report) == {
        f_names: ("not_rechecked", "not_rechecked"),
        f_ambiguous: ("no_sid", "ambiguous"),
        f_manual: ("manual", "manual"),
    }
    summary = report["summary"]
    assert (
        summary["not_rechecked"],
        summary["manual"],
        summary["ambiguous"],
        summary["unverified"],
    ) == (1, 1, 1, 0)
    con.close()


def test_review_links_degrades_when_the_universe_is_empty_but_links_depend_on_it(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语料桥在、比赛全集却读成空，而库里有依赖它的链：生产同步对同一份输入按
    降级零动作（``mapping.sync_fixture_links`` 的空库护栏）——不撤链、不改指。
    修前审计的 ``degraded`` 只看桥缺席与当期班未知，照样逐行「重解析」：字面
    确认链落 ``live_unresolved``、人工别名确认链落 ``corroborated``，报告却
    ``degraded=False``——读数暗示「下一拍会撤链」，那一拍却什么都不会做。修后
    审计与同步用同一份判据（``mapping.empty_universe_degraded``）：报告降级，
    本该重解析的行走不经重解析的路径。"""
    _fix_business_date(monkeypatch, BUSINESS_DATE)
    con = duck_universe(
        [
            ("n", "直链队", "对手二", "2026-11-26 01:00:00", 1, 0),
            ("a", "变体队", "对手三B", "2026-11-26 02:00:00", 2, 1),
        ]
    )
    f_names = seed(db, "直链队", "对手二", "962015")
    f_alias = seed(db, "变体队", "对手三", "962016")
    team_align.set_manual_alias(db, "对手三", "对手三B")
    trusted = team_align.trusted_alias_sets(db)
    assert sync(db, con, aliases=trusted).linked == 2
    assert state(db, f_names) == ("confirmed", "names")
    assert state(db, f_alias) == ("confirmed", "manual_alias")
    healthy = identity_audit.review_links(
        db, con, trusted_aliases=trusted, live_rows=[]
    )
    assert (healthy["degraded"], _paths(healthy)) == (
        False,
        {f_names: ("names", "confirmed"), f_alias: ("manual_alias", "confirmed")},
    )

    # 同一份输入（桥在、全集读空）交给生产同步：整次降级、零动作
    empty = duck_universe([])
    beat = mapping.sync_fixture_links(
        db, empty, team_aliases=trusted, live_rows=[], recheck_linked=True
    )
    assert beat.degraded == "fixture_universe empty with 2 universe-backed links"
    assert (beat.fixtures, beat.unmapped) == (0, 0)
    assert (state(db, f_names), state(db, f_alias)) == (
        ("confirmed", "names"),
        ("confirmed", "manual_alias"),
    )

    report = identity_audit.review_links(
        db, empty, trusted_aliases=trusted, live_rows=[]
    )
    assert report["degraded"] is True
    assert _paths(report) == {
        f_names: ("not_rechecked", "not_rechecked"),
        f_alias: ("not_rechecked", "not_rechecked"),
    }
    summary = report["summary"]
    assert (
        summary["not_rechecked"],
        summary["confirmed"],
        summary["corroborated"],
        summary["live_unresolved"],
    ) == (2, 0, 0, 0)
    empty.close()
    con.close()


def test_review_links_reads_an_empty_universe_nothing_depends_on(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """对照：判据是同一份，不是「全集读空即降级」。全集读空而库里没有依赖它的
    链——在售期只有 live 来源的链，合法形态——生产同步不降级、拿已知空的当期班
    照常撤链；审计同样不降级，``live_unresolved`` 的过渡读数如实：下一拍确实会撤。"""
    _fix_business_date(monkeypatch, BUSINESS_DATE)
    con = duck_universe([])
    fid, _on_sale = _linked_on_sale_fixture(db, con)
    assert state(db, fid) == ("confirmed", "names")

    report = identity_audit.review_links(db, con, live_rows=[])
    assert (report["degraded"], _paths(report)) == (
        False,
        {fid: ("unresolved", "live_unresolved")},
    )
    beat = mapping.sync_fixture_links(db, con, live_rows=[], recheck_linked=True)
    assert beat.degraded is None
    assert mapping.srct_identity(db, fid).state == "unlinked"
    con.close()


# --- 赛果核验的输入护栏（空≠无）：调用方拿到的结果与链面 ---


def _all_links(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """链面全表逐行（调用前后逐字节比对用）。"""
    return [
        dict(row)
        for row in conn.execute(
            "SELECT * FROM source_match_links ORDER BY fixture_id, source"
        )
    ]


def _no_requests(**_: Any) -> httpx.Client:
    """赛果同步的 HTTP 口：本组测试不该发任何请求，发了就地失败。"""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"不应发请求: {request.url}")

    return httpx.Client(transport=httpx.MockTransport(refuse))


def test_draw_results_sync_on_an_empty_universe_reports_the_reason_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生产每 30 分钟的赛果同步（``tasks.draw_results_sync``）：桥在而已物化
    全集读成空、库里有依赖它的链——映射同步整次零动作（既有空库护栏），随车的
    赛果核验同样只报数不写（票 08：修前它照常落账，已确认链的核对被刷成
    unsettled）。两段结果带同一条降级原因，链面逐字节不变。"""
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path / "corpus"))
    _fix_business_date(monkeypatch, BUSINESS_DATE)
    con = duck_universe([("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    monkeypatch.setattr(tasks_mod, "polite_client", _no_requests)
    with tasks_mod.task_conn() as conn:
        f_true = seed(conn, "真队", "真对手", "970001")
        import_draw_results(
            conn,
            [
                DrawResultInput(
                    fixture_id=f_true,
                    home_goals=1,
                    away_goals=1,
                    source="sporttery.cn",
                )
            ],
        )
        conn.commit()

    tasks_mod.draw_results_sync()  # 健康那一拍：落链 + 核验照常落账
    with tasks_mod.task_conn() as conn:
        before = _all_links(conn)
        assert state(conn, f_true) == ("confirmed", "names")
    assert json.loads(before[0]["meta"])["score_check"] == "ok"

    con.execute("DELETE FROM fixture_universe")  # 桥在，全集读成空
    degraded = tasks_mod.draw_results_sync()

    # 链面逐字节不变：这一拍同步零动作（既有护栏），核验没写（票 08）
    with tasks_mod.task_conn() as conn:
        assert _all_links(conn) == before
        assert state(conn, f_true) == ("confirmed", "names")
    reason = "fixture_universe empty with 1 universe-backed links"
    links = cast("dict[str, Any]", degraded["links"])
    evidence = cast("dict[str, Any]", degraded["link_evidence"])
    assert (links["degraded"], evidence["degraded"]) == (reason, reason)
    assert (evidence["links"], evidence["unsettled"], evidence["ok"]) == (1, 1, 0)
    json.dumps(degraded, ensure_ascii=False)  # 定拍结果照常可序列化
    con.close()


def test_apply_audit_on_an_empty_universe_reports_the_reason_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``identity-audit --apply``：桥在而已物化全集读成空、库里有依赖它的链——
    全量重解析整次零动作（既有空库护栏），随车的赛果核验同样只报数不写。
    ``applied`` 里两段结果带同一条降级原因（都是普通字典：None 只是「未降级」
    的取值），报告 ``degraded``，CLI 照常序列化；链面逐字节不变。"""
    monkeypatch.setenv("GOALX_DB_PATH", str(tmp_path / "goalx.db"))
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path / "corpus"))
    store = CorpusStore(tmp_path / "corpus")
    try:
        store.ensure_tree()
    finally:
        store.close()
    con = duck_universe([("true", "真队", "真对手", "2026-11-26 01:00:00", 1, 1)])

    @contextlib.contextmanager
    def fake_anchor():
        yield con

    monkeypatch.setattr(tasks_mod, "corpus_anchor", fake_anchor)
    with tasks_mod.task_conn() as conn:
        f_true = seed(conn, "真队", "真对手", "980001")
        import_draw_results(
            conn,
            [
                DrawResultInput(
                    fixture_id=f_true,
                    home_goals=1,
                    away_goals=1,
                    source="sporttery.cn",
                )
            ],
        )
        conn.commit()

    tasks_mod.identity_inventory_audit(apply=True)  # 健康那一次：落链 + 核验落账
    with tasks_mod.task_conn() as conn:
        before = _all_links(conn)
        assert state(conn, f_true) == ("confirmed", "names")
    assert json.loads(before[0]["meta"])["score_check"] == "ok"

    con.execute("DELETE FROM fixture_universe")  # 桥在，全集读成空
    report = tasks_mod.identity_inventory_audit(apply=True)

    # 链面逐字节不变：这一次全量重解析零动作（既有护栏），核验没写（票 08）
    with tasks_mod.task_conn() as conn:
        assert _all_links(conn) == before
    reason = "fixture_universe empty with 1 universe-backed links"
    applied = cast("dict[str, Any]", report["applied"])
    sync_stats = cast("dict[str, Any]", applied["sync"])
    evidence = cast("dict[str, Any]", applied["evidence"])
    assert (sync_stats["degraded"], evidence["degraded"]) == (reason, reason)
    assert (evidence["links"], evidence["unsettled"], evidence["ok"]) == (1, 1, 0)
    assert report["degraded"] is True
    json.dumps(report, ensure_ascii=False)  # CLI 照常出报告
    con.close()


def test_review_links_names_a_kickoff_conflict_candidate_not_confirmed(db) -> None:
    """quant-data-repair 票 02：同名同日而开球差 15 小时的链——同步落候选，审计
    与同步同一判据（不报 confirmed，也不因比分恰好相符落 corroborated）。"""
    fid = seed(db, "甲队", "乙队", "周三001")
    con = duck_universe([("far", "甲队", "乙队", "2026-11-26 16:00:00", 0, 0)])
    sync(db, con, live_rows=[])
    assert mapping.srct_identity(db, fid).state == "candidate"
    # 独立赛果恰好相符：仍只是候选，不落 corroborated
    import_draw_results(
        db, [DrawResultInput(fixture_id=fid, home_goals=0, away_goals=0, source="x")]
    )
    db.commit()
    report = identity_audit.review_links(db, con, live_rows=[])
    (link,) = [link for link in report["links"] if link["fixture_id"] == fid]
    assert (link["recheck"], link["verdict"]) == ("kickoff_conflict", "candidate")
    con.close()


def test_review_links_names_a_competition_conflict_candidate_not_confirmed(db) -> None:
    """quant-data-repair 票 02：同名同日、开球也对得上，但两侧是两个不同赛事
    （联赛杯场对上联赛场）——审计与同步同一判据，不报 confirmed；标签不可比
    （scope 外）与归一后同一赛事（欧冠↔欧冠杯）= 佐证。"""
    fid = seed(db, "甲队", "乙队", "周三002")
    cup = fx_store.upsert_competition(db, "英联赛杯", tier=Tier.TIER2)
    db.execute("UPDATE fixtures SET competition_id = ? WHERE id = ?", (cup, fid))
    db.commit()
    con = duck_universe([("cup", "甲队", "乙队", "2026-11-26 01:00:00", 1, 0)])
    sync(db, con, live_rows=[])
    assert mapping.srct_identity(db, fid).state == "candidate"
    # 独立赛果恰好相符：仍只是候选
    import_draw_results(
        db, [DrawResultInput(fixture_id=fid, home_goals=1, away_goals=0, source="x")]
    )
    db.commit()

    def reviewed() -> identity_audit.LinkReview:
        report = identity_audit.review_links(db, con, live_rows=[])
        json.dumps(report, ensure_ascii=False)  # CLI 照常出报告
        (link,) = [link for link in report["links"] if link["fixture_id"] == fid]
        return link

    link = reviewed()
    assert (link["recheck"], link["verdict"], link["competition"]) == (
        "competition_conflict",
        "candidate",
        "conflict",
    )
    con.execute("UPDATE fixture_universe SET league = '巴西甲' WHERE sid = 'cup'")
    link = reviewed()
    assert (link["recheck"], link["verdict"], link["competition"]) == (
        "names",
        "confirmed",
        "unknown",
    )
    ucl = fx_store.upsert_competition(db, "欧冠", tier=Tier.TIER1)
    db.execute("UPDATE fixtures SET competition_id = ? WHERE id = ?", (ucl, fid))
    db.execute("UPDATE source_match_links SET meta = '{}' WHERE fixture_id = ?", (fid,))
    db.commit()
    con.execute("UPDATE fixture_universe SET league = '欧冠杯' WHERE sid = 'cup'")
    link = reviewed()
    assert (link["recheck"], link["verdict"], link["competition"]) == (
        "names",
        "confirmed",
        "same",
    )
    con.close()
