"""批 2（srct-identity-repair）：终态闸 + 结算补拍证据面 + 彩池治愈测试。

覆盖四线（spec §二 批 2）：

- **终态闸**：数字比分须开奖组合佐证（170 早收口根因）——无佐证判
  ``unsettled``，同分假佐证不再给派生链 strict；
- **h8 面同门**：赛中截面行拒收 + 覆盖账 ``n_unsettled``；
- **彩池治愈**：v68 日精度（假零点→published_date）、GOALS4 错键 22 期
  推导/治愈/隔离、隔离登记往返；
- **四节证据模块**：170/88/24/23 合态端到端（run+研究+bronze+duck）。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import httpx

from goalx_backend import db as gdb
from goalx_backend.data import jc_settlement
from goalx_backend.data import jc_srct_identity as ib
from goalx_backend.data import pool as pool_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import zucai_official
from goalx_backend.evaluation import h8_drift

# ---------------------------------------------------------------------------
# 脚手架（test_jc_srct_catalog 同款：内存 duck + tmp bronze + 内存研究库）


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
) -> None:
    day = kickoff[:10]
    con.execute(
        "INSERT INTO day_catalog VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 1)",
        [sid, league, kickoff, home, away, home_goals, away_goals, day, day],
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
    home_id: int = 1,
    away_id: int = 2,
    fetched_at: str | None = None,
) -> None:
    store.append_bronze(
        "jc",
        "sp_history",
        [
            {
                "provider": "jc",
                "dataset": "sp_history",
                "sid": match_id,
                "fetched_at": fetched_at
                or f"2026-11-01T00:00:0{len(match_id) % 10}+00:00",
                "parser_version": "jc_sp_v1",
                "raw_sha": "",
                "payload": {
                    "isCancel": 0,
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


# ---------------------------------------------------------------------------
# 终态谓词与身份面闸


def test_jc_result_published_predicate_shapes() -> None:
    assert ib.jc_result_published(
        {"matchResultList": [{"poolCode": "HAD", "code": "H", "combination": "3"}]}
    )
    assert not ib.jc_result_published({"matchResultList": []})
    assert not ib.jc_result_published({})
    assert not ib.jc_result_published({"matchResultList": [{"code": "H"}]})


def test_v3_numeric_score_without_settlement_is_unsettled(
    tmp_path: Path,
) -> None:
    """170 根因钉：数字比分×无开奖组合=赛中截面——score_check=unsettled
    （不是 ok 也不是 mismatch），tier1 直链 strict 不动（report-only）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900100",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=1,
    )
    # 同分（2:1）但无开奖组合——旧口径会判 ok
    seed_jc(
        store,
        "800100",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        league="瑞超",
        dates=["2026-04-18"],
        score="2:1",
        settled=False,
    )
    rconn = gdb.connect_research(":memory:")
    try:
        report = ib.materialize_jc_srct_catalog(rconn, store, duck_con)
        assert (
            report["face_version"] == "jc_srct_catalog_v10"
        )  # v9=中立场反向探针+兜底开球纪元门（v6=uniform 第二结算佐证源）
        row = rconn.execute(
            "SELECT score_check, strict FROM jc_srct_catalog WHERE jc_match_id='800100'"
        ).fetchone()
        assert row["score_check"] == "unsettled"
        assert row["strict"] == 1  # tier1 联赛门直链：strict 不因比分审计动
        # 同场带组合佐证 → ok（对照组）
        seed_jc(
            store,
            "800101",
            home="埃尔夫斯堡",
            away="哥德堡盖斯",
            league="瑞超",
            dates=["2026-04-18"],
            score="2:1",
            settled=True,
            home_id=3,
            away_id=4,
        )
        ib.materialize_jc_srct_catalog(rconn, store, duck_con, force=True)
        row2 = rconn.execute(
            "SELECT score_check FROM jc_srct_catalog WHERE jc_match_id='800101'"
        ).fetchone()
        assert row2["score_check"] == "ok"
    finally:
        rconn.close()


def test_v3_fake_same_score_corroboration_no_longer_strict(tmp_path: Path) -> None:
    """派生链的"佐证"若来自赛中同分截面（170 同族），strict 不得给：
    settled=False 的 2:0 旧口径判 ok→strict=1，终态闸后 unsettled→候选。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # 场 A：主队锚单侧推导 tier3（客名不同）
    seed_catalog(
        duck_con,
        "900110",
        home="埃尔夫斯堡",
        away="哥德堡盖斯",
        kickoff="2026-04-18 21:00:00",
        league="瑞典超",
        home_goals=2,
        away_goals=0,
    )
    seed_jc(
        store,
        "800110",
        home="埃尔夫斯堡",
        away="尤尔加登",
        league="瑞超",
        dates=["2026-04-18"],
        score="2:0",
        settled=False,
        home_id=31,
        away_id=32,
    )
    # 场 B：同 away_team_id，同窗同主队+同刻诱饵逼 tier3 死——tier4 回放
    # 唯一路径；比分 0:3"相符"但无佐证 → 候选
    seed_catalog(
        duck_con,
        "900111",
        home="北雪平",
        away="哥德堡盖斯",
        kickoff="2026-05-02 21:00:00",
        league="瑞典超",
        home_goals=0,
        away_goals=3,
    )
    seed_catalog(
        duck_con,
        "900112",
        home="北雪平",
        away="瓦尔贝里",
        kickoff="2026-05-02 21:00:00",
        league="瑞典超",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(
        store,
        "800111",
        home="北雪平",
        away="尤尔加登",
        league="瑞超",
        dates=["2026-05-02"],
        score="0:3",
        settled=False,
        home_id=33,
        away_id=32,
    )
    rconn = gdb.connect_research(":memory:")
    try:
        ib.materialize_jc_srct_catalog(rconn, store, duck_con)
        row = rconn.execute(
            "SELECT tier, score_check, strict FROM jc_srct_catalog"
            " WHERE jc_match_id='800111'"
        ).fetchone()
        assert row["tier"] == "tier4"
        assert row["score_check"] == "unsettled"
        assert row["strict"] == 0  # 假佐证闸住——历史链保留但禁入严格消费
    finally:
        rconn.close()


# ---------------------------------------------------------------------------
# h8 面同门


def test_h8_jc_face_rejects_in_play_snapshot_rows() -> None:
    payloads = [
        {
            "oddsHistory": {
                "hadList": [{"updateDate": "2026-11-10", "h": 2.2, "d": 3.5, "a": 3.4}]
            },
            "matchResultList": [{"poolCode": "HAD", "code": "H", "combination": "3"}],
            "sectionsNo999": "2:0",
        },
        {  # 赛中截面：数字比分无组合——拒收
            "oddsHistory": {
                "hadList": [{"updateDate": "2026-11-11", "h": 2.2, "d": 3.5, "a": 3.4}]
            },
            "matchResultList": [],
            "sectionsNo999": "0:0",
        },
    ]
    win_rows, _, _, cov = h8_drift.jc_face_from_payloads(
        payloads, window_from="2026-11-08", window_end="2026-11-15"
    )
    assert cov["n_unsettled"] == 1
    assert cov["n_scored"] == 1
    assert len(win_rows) == 3  # 只有结算行入面


# ---------------------------------------------------------------------------
# 彩池：v68 日精度治愈 + 隔离登记 + GOALS4 错键治愈


def _cst_midnight_pool_row(conn: sqlite3.Connection) -> int:
    """v67 形态：published_at=北京零点展开的假时刻（533 泄漏形态）。"""
    conn.execute(
        "INSERT INTO pool_periods (market_code, period_no, sales_deadline)"
        " VALUES ('htft6', '26001', '2026-06-14T11:00:00+00:00')"
    )
    pid = int(
        conn.execute(
            "SELECT id FROM pool_periods WHERE market_code='htft6'"
            " AND period_no='26001'"
        ).fetchone()[0]
    )
    conn.execute(
        "INSERT INTO pool_states (pool_period_id, sales_amount, rollover_in,"
        " prize_tiers, published_at) VALUES (?, 1.0, 0.0, '{}',"
        " '2026-06-13T16:00:00+00:00')",
        (pid,),
    )
    return pid


def test_v68_heal_moves_cst_midnight_to_day_precision(
    db: sqlite3.Connection,
) -> None:
    """假零点 → published_at 置空 + published_date（北京日历日）；带真时刻
    行与既有 NULL 行不动。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE pool_states (
            id INTEGER PRIMARY KEY, pool_period_id INTEGER NOT NULL,
            sales_amount REAL, rollover_in REAL, prize_tiers TEXT,
            published_at TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO pool_states (pool_period_id, published_at) VALUES"
        " (1, '2026-06-13T16:00:00+00:00'), (2, '2026-06-14T11:30:00+00:00'),"
        " (3, NULL)"
    )
    from goalx_backend import migrations

    migrations._apply_v68(conn)
    rows = {
        int(r["pool_period_id"]): (r["published_at"], r["published_date"])
        for r in conn.execute("SELECT * FROM pool_states")
    }
    assert rows[1] == (None, "2026-06-14")  # CST 零点 → 北京日历日
    assert rows[2] == ("2026-06-14T11:30:00+00:00", None)  # 真时刻不动
    assert rows[3] == (None, None)


def test_day_precision_rows_never_leak_into_pre_sale_window(
    db: sqlite3.Connection,
) -> None:
    """验收口径：published_at IS NOT NULL AND <= deadline 的行数 = 0；
    COALESCE 日期过滤不丢日精度行。"""
    pid = pool_store.upsert_pool_period(
        db, "htft6", "26001", "2026-06-14T11:00:00+00:00"
    )
    pool_store.upsert_pool_state(
        db,
        pid,
        sales_amount=1.0,
        rollover_in=0.0,
        prize_tiers={"bqc": {"tiers": [{}]}},
        published_at=None,
        source="sporttery-official",
        published_date="2026-06-14",
    )
    leak = db.execute(
        "SELECT COUNT(*) FROM pool_states s JOIN pool_periods p"
        " ON p.id=s.pool_period_id"
        " WHERE s.published_at IS NOT NULL AND s.published_at <= p.sales_deadline"
    ).fetchone()[0]
    assert leak == 0
    rows = pool_store.settled_state_rows(
        db, published_from="2026-06-01", published_to="2026-06-30"
    )
    assert [r["period_no"] for r in rows] == ["26001"]  # COALESCE 不丢行


def test_pool_state_quarantine_round_trip(db: sqlite3.Connection) -> None:
    pool_store.quarantine_pool_state(
        db, "goals4", "26112", reason="goals4_wrong_key_heal", detail="no_original"
    )
    pool_store.quarantine_pool_state(
        db,
        "goals4",
        "26112",
        reason="goals4_wrong_key_heal",
        detail="重复登记以最新为准",
    )
    pool_store.resolve_pool_quarantine(db, "goals4", "26112", detail="原证核验通过")
    rows = pool_store.pool_quarantine_rows(db, unresolved_only=False)
    assert len(rows) == 1
    assert rows[0]["resolved_at"] is not None
    assert "原证核验通过" in rows[0]["detail"]
    assert pool_store.pool_quarantine_rows(db, unresolved_only=True) == []


def _goals4_state(db: sqlite3.Connection, period_no: str, tiers: str) -> None:
    pid = pool_store.upsert_pool_period(db, "goals4", period_no, None)
    pool_store.upsert_pool_state(
        db,
        pid,
        sales_amount=1.0,
        rollover_in=None,
        prize_tiers=json.loads(tiers),
        published_at=None,
        source="sporttery-official",
        published_date="2026-06-01",
    )


def _goals4_v2_value(period_no: str, *, game: str = "94") -> dict[str, Any]:
    return {
        "lotteryGameNum": game,
        "lotteryDrawNum": period_no,
        "lotteryDrawTime": "2026-06-01",
        "lotterySaleEndtime": "2026-05-31 22:00:00",
        "totalSaleAmount": "1000",
        "prizeLevelList": [
            {"prizeLevel": "一等奖", "stakeCount": "1", "totalPrizeamount": "999"}
        ],
        "matchList": [
            {
                "matchNum": i,
                "matchName": "英超",
                "masterTeamAllName": f"主{i}",
                "guestTeamAllName": f"客{i}",
                "startTime": "2026-05-31",
            }
            for i in range(1, 5)
        ],
    }


def test_goals4_wrong_key_derivation_and_skip_semantics(
    db: sqlite3.Connection,
) -> None:
    _goals4_state(db, "26112", json.dumps({"sfc": {"tiers": [{}]}}))  # 错键
    _goals4_state(db, "26140", json.dumps({"jqc": {"tiers": [{}]}}))  # 正键
    assert zucai_official.goals4_wrong_key_periods(db) == ["26112"]
    # 键语义即回填跳过判据：错键期不再被"奖级非空"永久绕开
    assert not zucai_official._has_official_state(db, "goals4", "26112")
    assert zucai_official._has_official_state(db, "goals4", "26140")


def test_goals4_heal_verified_quarantined_and_idempotent(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    from goalx_backend.config import Settings

    _goals4_state(db, "26112", json.dumps({"sfc": {"tiers": [{}]}}))
    _goals4_state(db, "26113", json.dumps({"sfc": {"tiers": [{}]}}))

    def handler(request: httpx.Request) -> httpx.Response:
        draw = str(request.url.params["lotteryDrawNum"])
        if draw == "26113":
            return httpx.Response(
                200,
                json={"success": True, "value": {}},  # 官方无该期数据
            )
        return httpx.Response(
            200,
            json={
                "success": True,
                "value": _goals4_v2_value("26112") | {"lotteryDrawNum": draw},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = zucai_official.heal_goals4_wrong_keys(
        db, Settings(), client, evidence_dir=tmp_path / "ev", apply=True, sleeper=0
    )
    assert result["candidates"] == ["26112", "26113"]
    assert result["verified"] == ["26112"]
    assert result["healed"] == ["26112"]
    assert list(result["quarantined"]) == ["26113"]
    assert "no_original_available" in result["quarantined"]["26113"]
    pid = pool_store.pool_period_id(db, "goals4", "26112")
    state = pool_store.pool_state_for_period(db, pid)
    tiers = json.loads(str(state["prize_tiers"]))
    assert "jqc" in tiers  # 错键被治愈覆盖
    assert "sfc" not in tiers
    quarantine = {r["period_no"]: r for r in pool_store.pool_quarantine_rows(db)}
    assert "26113" in quarantine
    # 原证归档在盘（请求游戏号+期号+响应全文）
    assert (tmp_path / "ev" / "goals4-94-26112.json").exists()
    # 候选集动态推导：治愈期出列；隔离期保留错键数据（不删）+ 登记在案，
    # 重跑只重试隔离期（官方补数后可愈，隔离史经 resolved_at 解除）
    assert zucai_official.goals4_wrong_key_periods(db) == ["26113"]


# ---------------------------------------------------------------------------
# 四节证据模块（170/88/24/23）mini 端到端


def _seed_run_side(
    db: sqlite3.Connection, fixture_id: int, mid: str, kickoff: str, hg: int, ag: int
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO teams (id, canonical_name, created_at)"
        " VALUES (1, '主', '2026-01-01T00:00:00+00:00'),"
        " (2, '客', '2026-01-01T00:00:00+00:00')"
    )
    db.execute(
        "INSERT OR IGNORE INTO competitions (name, tier, created_at)"
        " VALUES ('英超', 'tier1', '2026-01-01T00:00:00+00:00')"
    )
    comp = int(
        db.execute("SELECT id FROM competitions WHERE name = '英超'").fetchone()[0]
    )
    db.execute(
        "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id,"
        " away_team_id) VALUES (?, ?, ?, 1, 2)",
        (fixture_id, comp, kickoff),
    )
    db.execute(
        "INSERT INTO match_codes (fixture_id, kind, source_match_id, business_date,"
        " code) VALUES (?, 'jingcai', ?, ?, '')",
        (fixture_id, mid, kickoff[:10]),
    )
    db.execute(
        "INSERT INTO draw_results (fixture_id, home_goals, away_goals, source,"
        " created_at) VALUES (?, ?, ?, 'sporttery.cn', '2026-11-01T00:00:00+00:00')",
        (fixture_id, hg, ag),
    )


def test_settlement_audit_four_sections_mini_e2e(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    """170 复现链 + 88 另表族 + 24 真冲突行政判罚族 + 23 双挂 void_resale。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    # ①170 形态：赛中截面 vs DrawResult 终场（开球后 62 分钟抓取、无组合）
    seed_catalog(
        duck_con,
        "900200",
        home="埃弗顿",
        away="切尔西",
        kickoff="2026-10-17 11:30:00",
        league="英超",
        home_goals=0,
        away_goals=2,
    )
    seed_jc(
        store,
        "800200",
        home="埃弗顿",
        away="切尔西",
        league="英超",
        dates=["2026-10-17"],
        score="0:0",
        settled=False,
        fetched_at="2026-10-17T12:02:00+00:00",  # 开球后 62min（170 形态）
    )
    _seed_run_side(db, 501, "800200", "2026-10-17T11:30:00+00:00", 0, 2)
    # 已结算仍分歧（correctness F2 闸语义钉）：合法族，不与 170 复现互斥
    _seed_run_side(db, 502, "800202", "2026-10-18T20:00:00+00:00", 0, 2)
    seed_catalog(
        duck_con,
        "900202",
        home="阿森纳",
        away="切尔西",
        kickoff="2026-10-18 20:00:00",
        league="英超",
        home_goals=0,
        away_goals=2,
    )
    seed_jc(
        store,
        "800202",
        home="阿森纳",
        away="切尔西",
        league="英超",
        dates=["2026-10-18"],
        score="1:1",
        settled=True,
        home_id=5,
        away_id=6,
    )
    # ②88 形态：同一例进基线（linked×mismatch）
    baseline_rows: list[list[object]] = [
        ["800200", 1, "900200", "linked", "tier1", "mismatch", None]
    ]
    # ③24 形态：行政判罚钉例（83809 竞彩 2:1 vs 源T 判罚 0:3，有组合）
    seed_catalog(
        duck_con,
        "900201",
        home="萨索洛",
        away="佩斯卡拉",
        kickoff="2016-08-29 20:00:00",
        league="意甲",
        home_goals=0,
        away_goals=3,
    )
    seed_jc(
        store,
        "83809",
        home="萨索洛",
        away="佩斯卡拉",
        league="意甲",
        dates=["2016-08-29"],
        score="2:1",
        settled=True,
        home_id=7,
        away_id=8,
    )
    # ④23 形态：双挂 void_resale（80817 无效场次 / 80932 3–1 同 sid）
    seed_catalog(
        duck_con,
        "1130588",
        home="曼彻斯特联",
        away="伯恩茅斯",
        kickoff="2016-05-18 03:00:00",
        league="英超",
        home_goals=3,
        away_goals=1,
    )
    seed_jc(
        store,
        "80817",
        home="曼彻斯特联",
        away="伯恩茅斯",
        league="英超",
        dates=["2016-05-12", "2016-05-15"],
        score="无效场次",
        settled=False,
        home_id=11,
        away_id=12,
    )
    seed_jc(
        store,
        "80932",
        home="曼彻斯特联",
        away="伯恩茅斯",
        league="英超",
        dates=["2016-05-16", "2016-05-17"],
        score="3:1",
        settled=True,
        home_id=13,
        away_id=14,
    )
    rconn = gdb.connect_research(":memory:")
    try:
        ib.materialize_jc_srct_catalog(rconn, store, duck_con)
        report = jc_settlement.settlement_audit_report(
            db, rconn, store, duck_con, baseline_rows=baseline_rows
        )
        finalize = report["finalize_conflicts"]
        assert finalize["with_jc_id"] == 2
        assert finalize["conflicts"] == 2
        assert finalize["conflicts_missing_settlement"] == 1
        assert finalize["dispositions"] == {
            "in_play_snapshot": 1,
            "settled_conflict_review": 1,
        }
        # 闸语义（F2）：缺佐证族三值自洽（与已结算真冲突数无关）
        assert (
            finalize["dispositions"]["in_play_snapshot"]
            == finalize["conflicts_missing_settlement"]
            == finalize["conflicts_within_120min"]
        )
        item = finalize["items"][0]
        assert item["official_score"] == "0:2"
        assert item["snapshot_score"] == "0:0"
        assert item["settlement_published"] is False
        bridge = report["bridge_conflicts"]
        assert bridge["baseline_conflicts"] == 1
        assert bridge["families"] == {
            "in_play_mid_capture": 1,
            "settled_agree": 0,
            "settled_conflict_review": 0,
            "admin_judgment": 0,
        }
        assert bridge["draw_result_cross_check"] == {"linked": 1, "srct_agree": 1}
        assert bridge["items"][0]["new_score_check"] == "unsettled"
        mismatches = report["settled_mismatches"]
        assert mismatches["total"] == 2
        assert mismatches["families"] == {"admin_judgment": 1, "review": 1}
        by_mid = {i["jc_match_id"]: i for i in mismatches["items"]}
        assert by_mid["83809"]["jc_settled_score"] == "2:1"
        assert by_mid["83809"]["srct_final_score"] == "0:3"
        assert by_mid["800202"]["jc_settled_score"] == "1:1"
        assert by_mid["800202"]["srct_final_score"] == "0:2"
        dual = report["dual_claims"]
        assert dual["dual_claim_sids"] == 1
        assert dual["families"] == {"void_resale": 1}
        assert dual["pin_check"] == {} or dual["pin_check"].get("sid") == "1130588"
    finally:
        rconn.close()


def test_settled_mismatches_uniform_evidenced_not_dropped(tmp_path: Path) -> None:
    """票 16 correctness F3：佐证=uniform（bronze 无开奖组合）的真冲突
    单列 ``uniform_evidenced`` 家族——不静默丢（裁决队列引用本工件作
    证据），归档截面与 settled 比分分列。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    duck_con = make_duck()
    seed_catalog(
        duck_con,
        "900831",
        home="甲队",
        away="乙队",
        kickoff="2026-09-26 21:00:00",
        league="英超",
        home_goals=1,
        away_goals=1,
    )
    seed_jc(  # 归档无组合佐证，截面 0:0；uniform 终场 0:3 ≠ 源T 1:1 → mismatch
        store,
        "800831",
        home="甲队",
        away="乙队",
        league="英超",
        dates=["2026-09-26"],
        score="0:0",
        settled=False,
    )
    rconn = gdb.connect_research(":memory:")
    try:
        ib.materialize_jc_srct_catalog(
            rconn, store, duck_con, uniform_finals={800831: (0, 3)}
        )
        row = rconn.execute(
            "SELECT score_check FROM jc_srct_catalog WHERE jc_match_id='800831'"
        ).fetchone()
        assert row["score_check"] == "mismatch"

        section = jc_settlement.settled_mismatches_section(rconn, store, duck_con)
        assert section["families"].get("uniform_evidenced") == 1
        item = next(i for i in section["items"] if i["jc_match_id"] == "800831")
        assert item["settle_evidence"] == "uniform"
        assert item["jc_settled_score"] is None  # bronze 截面不作 settled 分数
        assert item["jc_archive_score"] == "0:0"
        assert item["srct_final_score"] == "1:1"
    finally:
        rconn.close()
