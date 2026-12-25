"""prematch_standings 派生表测试（票 12 / E-48 D 线 H13 先行）。

内容 PIT 准入=fixture_universe 已结算赛果构造性重建（票 29 设计稿条 3-4）；
match_analysis 快照只作构建期 cross-validation（逐格一致率 ≥0.90，fail→
quarantine）；observed_at 不作准入键、只随行 audit。
"""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from goalx_backend import db
from goalx_backend.data import prematch_standings as ps
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct

# —— v63 迁移：表形状 + 幂等 ——


def test_v63_creates_table_idempotent() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    assert db.migrate(conn) == 79
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "prematch_standings" in tables
    assert db.migrate(conn) == 79  # 重跑幂等
    cols = {
        row["name"] for row in conn.execute("PRAGMA table_info(prematch_standings)")
    }
    # 票 29 设计稿 L72-75 字段面 + audit 列（observed_at 随行不作准入键）
    assert {
        "sid",
        "league",
        "season",
        "kickoff",
        "team_id",
        "team_name",
        "pts_home_pre",
        "pts_away_pre",
        "pts_total_pre",
        "played_pre",
        "matchday_index",
        "rank_total_pre",
        "tie_flag",
        "snapshot_observed_at",
        "rebuilt_at",
    } <= cols
    conn.close()


# —— 纯函数：轮次聚类 ——


def _m(
    sid: str,
    kickoff: dt.datetime,
    home: str,
    away: str,
    *,
    hg: int = 1,
    ag: int = 0,
    league: str = "英超",
    season: str = "2024-25",
) -> ps.LeagueMatch:
    return ps.LeagueMatch(
        sid=sid,
        league=league,
        season=season,
        kickoff=kickoff,
        home=home,
        away=away,
        home_goals=hg,
        away_goals=ag,
    )


def test_cluster_matchdays_gap_and_team_repeat() -> None:
    """隔 96h 断轮；窗口内队重复（补赛/跨轮）也断轮。"""
    matches = [
        _m("s1", dt.datetime(2024, 8, 17, 19, 45), "甲", "乙"),
        _m("s2", dt.datetime(2024, 8, 18, 15, 0), "丙", "丁"),  # 同轮
        _m(
            "s3",
            dt.datetime(2024, 8, 24, 19, 45),
            "乙",
            "丙",
        ),  # 距上轮 >96h → 新轮
        _m("s4", dt.datetime(2024, 8, 25, 15, 0), "甲", "丁"),  # 同轮
        _m(
            "s5",
            dt.datetime(2024, 8, 25, 18, 0),
            "甲",
            "乙",
        ),  # 窗口内但甲已在轮内 → 新轮
    ]
    assert ps.cluster_matchdays(matches) == [1, 1, 2, 2, 3]


def test_cluster_matchdays_empty() -> None:
    assert ps.cluster_matchdays([]) == []


def test_cluster_fragmentation_wednesday_makeup_saturday_split() -> None:
    """
    钉住合成「周三补赛+周六整轮拆两号」现行行为：[1,1,1,1,2,2,3] 型。

    聚类=敏感性臂（末两轮判读主判读面=队相对口径，prereg-e48 §1.4）——
    本测试只钉碎裂度口径（cluster_count/cluster_overshoot 随 stats 冻结
    进 prereg）；改聚类算法须先过 prereg 修订，不得静默漂移。
    """
    base = dt.datetime(2024, 10, 12, 15, 0)
    matches = [
        # 周六整轮（4 场同轮）
        _m("r5a", base, "甲", "乙"),
        _m("r5b", base, "丙", "丁"),
        _m("r5c", dt.datetime(2024, 10, 12, 17, 0), "戊", "己"),
        _m("r5d", dt.datetime(2024, 10, 12, 19, 0), "庚", "辛"),
        # 周三补赛：距上轮末场 >96h → 新簇 2（甲再出场）
        _m("mk", dt.datetime(2024, 10, 16, 19, 45), "甲", "壬"),
        # 次周六整轮被拆两号：早场无重复并入簇 2；壬再出场 → 拆出簇 3
        _m("r6a", dt.datetime(2024, 10, 19, 15, 0), "丑", "寅"),
        _m("r6b", dt.datetime(2024, 10, 19, 20, 0), "壬", "卯"),
    ]
    assert ps.cluster_matchdays(matches) == [1, 1, 1, 1, 2, 2, 3]
    rows, cv = ps.reconstruct_cell_rows(
        matches, league="英超", season="2024-25", snapshots={}, rebuilt_at="t0"
    )
    assert cv["cluster_count"] == 3
    # 期望轮数=每队场数/2 的整数近似：12 队 7 场 → 2*7/12≈1 → 超出 +2
    assert cv["cluster_overshoot"] == 2
    # 每场两队一行：r5×4 → 簇 1；mk/r6a → 簇 2；r6b → 簇 3
    assert [r["matchday_index"] for r in rows] == [
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        1,
        2,
        2,
        2,
        2,
        3,
        3,
    ]


# —— 纯函数：快照解析 ——


def test_parse_score_table() -> None:
    rows = ["[1,25,'利物浦',45", "[2,25,'阿森纳',43", "garbage-row"]
    assert ps.parse_score_table(rows) == {"利物浦": 45, "阿森纳": 43}


# —— 纯函数：赛前状态重建（12h 赛日窗 + 主客拆分 + 排名/并列） ——


def test_reconstruct_cell_rows_states_and_rank() -> None:
    """四队小联赛：12h 窗内已赛场次不入赛前态；拆分/总分/出场/排名/并列齐。"""
    base = dt.datetime(2024, 8, 1)
    matches = [
        # R1：周六 15:00 两场
        _m("r1a", base, "甲", "乙", hg=2, ag=0),  # 甲主胜
        _m("r1b", base, "丙", "丁", hg=1, ag=1),  # 平
        # R2：下周六 15:00
        _m("r2a", base + dt.timedelta(days=7), "丙", "甲", hg=0, ag=1),
        # R3：再下周六；r2b 是 r3a 同日早场（相隔 7h<12h）→ r2b 不入 r3a 赛前态
        _m("r2b", base + dt.timedelta(days=14, hours=0), "戊", "丁", hg=3, ag=0),
        _m(
            "r3a",
            base + dt.timedelta(days=14, hours=7),
            "戊",
            "甲",
            hg=0,
            ag=0,
        ),
    ]
    rows, cell_cv = ps.reconstruct_cell_rows(
        matches, league="英超", season="2024-25", snapshots={}, rebuilt_at="t0"
    )
    by_sid_team = {(r["sid"], r["team_name"]): r for r in rows}
    # r1：全零榜（四队并列 0 分 → tie_flag=1；名序按 Unicode 码点定长规则）
    row = by_sid_team[("r1a", "甲")]
    assert row["pts_home_pre"] == 0
    assert row["pts_away_pre"] == 0
    assert row["pts_total_pre"] == 0
    assert row["played_pre"] == 0
    assert row["matchday_index"] == 1
    # 码点序 丁<丙<乙<戊<甲 → 五队全零：甲名序第 5
    assert row["rank_total_pre"] == 5
    assert row["tie_flag"] == 1
    # r2a 赛前（R1 已入，>12h）：甲=客场 0 场但主胜 3 分；丙=主平 1 分
    row = by_sid_team[("r2a", "甲")]
    assert (row["pts_home_pre"], row["pts_away_pre"], row["played_pre"]) == (3, 0, 1)
    assert row["rank_total_pre"] == 1
    assert row["tie_flag"] == 0  # 3 分独占头名
    row = by_sid_team[("r2a", "丙")]
    assert (row["pts_home_pre"], row["pts_away_pre"], row["played_pre"]) == (1, 0, 1)
    assert row["matchday_index"] == 2
    # r3a 赛前：r2b（同日早场，7h<12h）不入 → 戊（仅踢过 r2b）仍 0 分 0 场
    row = by_sid_team[("r3a", "戊")]
    assert (row["pts_home_pre"], row["pts_away_pre"], row["played_pre"]) == (0, 0, 0)
    assert by_sid_team[("r3a", "甲")]["pts_total_pre"] == 6
    # 每场两队一行
    assert len(rows) == len(matches) * 2
    assert cell_cv["n_obs"] == 0  # 无快照 → 交叉验证覆盖为零
    assert all(r["snapshot_observed_at"] is None for r in rows)


def test_reconstruct_cell_rank_tiebreak_deterministic() -> None:
    """同分同场次的并列：名序（Unicode 码点）定长 tie-break + tie_flag=1。"""
    base = dt.datetime(2024, 8, 1)
    matches = [
        _m("a1", base, "乙", "丁", hg=1, ag=0),
        _m("a2", base, "丙", "戊", hg=1, ag=0),
        _m("a3", dt.datetime(2024, 8, 8), "甲", "丙", hg=1, ag=1),
    ]
    rows, _cv = ps.reconstruct_cell_rows(
        matches, league="英超", season="2024-25", snapshots={}, rebuilt_at="t0"
    )
    by_sid_team = {(r["sid"], r["team_name"]): r for r in rows}
    # a3 赛前：乙/丙 各 3 分并列 → tie_flag=1；码点序 丙(U+4E19)<乙(U+4E59)
    row_c = by_sid_team[("a3", "丙")]
    assert row_c["tie_flag"] == 1  # 与乙（不在本场）并列——并列判定是全宇宙口径
    assert row_c["rank_total_pre"] == 1  # 3 分并列头名；码点序丙先于乙（乙 rank 2）


# —— 纯函数：cross-validation 一致率与 quarantine ——


def _snap_payload(home: dict[str, int], away: dict[str, int]) -> dict[str, object]:
    def rows(table: dict[str, int]) -> list[str]:
        return [
            f"[{i + 1},{25},'{name}',{pts}"
            for i, (name, pts) in enumerate(table.items())
        ]

    return {"arrays": {"homeScoreStr": rows(home), "guestScoreStr": rows(away)}}


def test_cross_validation_quarantine_on_disagreement() -> None:
    """快照与重建分歧 <0.90 → 该格 quarantine（行不入表、stats 记录可查）。"""
    base = dt.datetime(2024, 8, 1)
    matches = [
        _m("g1", base, "甲", "乙", hg=1, ag=0),
        _m("g2", dt.datetime(2024, 8, 8), "丙", "甲", hg=0, ag=3),
        _m("g3", dt.datetime(2024, 8, 15), "乙", "丙", hg=2, ag=0),
    ]
    # g1 赛前全零：快照队未出场 → 不入分母（票 29 agree 同口径）→ n_obs=0
    uncovered = ps.Snapshot(
        observed_at="2026-10-01T00:00:00+00:00", home={"甲": 0}, away={"乙": 0}
    )
    rows, cv = ps.reconstruct_cell_rows(
        matches,
        league="英超",
        season="2024-25",
        snapshots={"g1": uncovered},
        rebuilt_at="t0",
    )
    assert cv["n_obs"] == 0
    assert cv["agreement"] is None
    assert cv["admitted"]  # 无可比对 → 构造性 PIT 主从仍准入（cv_uncovered）
    assert len(rows) == 6
    # g2 赛前真值：甲主胜 3 分；快照错标 0 → 一致率 0.5 < 0.90 → quarantine
    disagree = ps.Snapshot(
        observed_at="2026-10-01T00:00:00+00:00",
        home={"甲": 0, "丙": 9},  # 丙=9 未出场不入分母
        away={"乙": 0},
    )
    rows2, cv2 = ps.reconstruct_cell_rows(
        matches,
        league="英超",
        season="2024-25",
        snapshots={"g2": disagree},
        rebuilt_at="t0",
    )
    assert cv2["n_obs"] == 2  # 甲（主拆分）/乙（客拆分）两队可比
    assert cv2["agreement"] == 0.5  # 乙 0 分一致、甲 3→0 分歧
    assert not cv2["admitted"]
    assert rows2 == []


def test_cell_observed_at_travels_as_audit_only() -> None:
    """快照 observed_at 随行作 audit trail；内容准入不看抓取时刻（条 4）。"""
    base = dt.datetime(2024, 8, 1)
    matches = [_m("h1", base, "甲", "乙", hg=1, ag=0)]
    # observed_at 晚 kickoff 两年（票 29 证据面常态）——无比对基准不拒行
    late = ps.Snapshot(
        observed_at="2026-10-01T00:00:00+00:00", home={"甲": 0}, away={"乙": 0}
    )
    rows, cv = ps.reconstruct_cell_rows(
        matches,
        league="英超",
        season="2024-25",
        snapshots={"h1": late},
        rebuilt_at="t0",
    )
    assert cv["admitted"]
    assert all(r["snapshot_observed_at"] == "2026-10-01T00:00:00+00:00" for r in rows)


# —— 重建闭环（合成 corpus → sqlite） ——


@pytest.fixture
def face_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.migrate(conn)
    yield conn
    conn.close()


def _seed_fixture_universe(
    duck_con: duckdb.DuckDBPyConnection, rows: list[tuple[object, ...]]
) -> None:
    duck_con.execute(
        """
        CREATE OR REPLACE TABLE fixture_universe (
            sid VARCHAR, league VARCHAR, season VARCHAR,
            kickoff TIMESTAMP, home VARCHAR, away VARCHAR,
            home_goals SMALLINT, away_goals SMALLINT, stage VARCHAR, day VARCHAR
        )
        """
    )
    if rows:
        duck_con.executemany(
            "INSERT INTO fixture_universe VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
        )


def _fixture_row(
    sid: str,
    league: str,
    season: str,
    kickoff: str,
    home: str,
    away: str,
    hg: int,
    ag: int,
    *,
    stage: str = "league",
) -> tuple[object, ...]:
    return (
        sid,
        league,
        season,
        dt.datetime.fromisoformat(kickoff),
        home,
        away,
        hg,
        ag,
        stage,
        kickoff[:10],
    )


def _seed_analysis_bronze(store: CorpusStore, entries: list[dict[str, object]]) -> None:
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ANALYSIS_DATASET,
        entries,
    )


def _bronze_row(
    sid: str, payload: dict[str, object], fetched_at: str = "2026-10-01T00:00:00+00:00"
) -> dict[str, object]:
    return {
        "provider": srct.SRCT_PROVIDER,
        "dataset": srct.ANALYSIS_DATASET,
        "sid": sid,
        "fetched_at": fetched_at,
        "parser_version": srct.BRONZE_VERSIONS[srct.ANALYSIS_DATASET],
        "raw_sha": "deadbeef",
        "payload": payload,
    }


def test_rebuild_round_trip_and_idempotent(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    duck_con = duckdb.connect(":memory:")
    base = "2024-08-17 15:00:00"
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row("s1", "英超", "2024-25", base, "甲", "乙", 2, 0),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 1, 1
            ),
            # 非准入联赛/季前/杯赛/未结算：四类都不入
            _fixture_row("x1", "比甲", "2024-25", base, "甲", "乙", 1, 0),
            _fixture_row("x2", "英超", "2014-15", base, "甲", "乙", 1, 0),
            _fixture_row(
                "x3",
                "欧冠杯",
                "2024-25",
                base,
                "甲",
                "乙",
                1,
                0,
                stage="main",
            ),
            _fixture_row("x4", "英超", "2024-25", base, "丙", "丁", None, None),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T00:00:00+00:00"
    )
    # 两场准入 × 每场两队；无快照 → cv_uncovered 但仍入表（构造性 PIT 主从）
    assert report["rows"] == 4
    assert report["cells_admitted"] == 1
    assert report["cells_cv_uncovered"] == 1
    rows = face_db.execute(
        """
        SELECT sid, team_name, pts_total_pre, matchday_index, rebuilt_at
        FROM prematch_standings ORDER BY sid, team_name
        """
    ).fetchall()
    assert [r["sid"] for r in rows] == ["s1", "s1", "s2", "s2"]
    assert rows[0]["rebuilt_at"] == "2024-08-30T00:00:00+00:00"
    # s2 赛前：甲 3 分
    s2 = {r["team_name"]: r["pts_total_pre"] for r in rows if r["sid"] == "s2"}
    assert s2 == {"丙": 0, "甲": 3}
    # 派生现态落 face_derive_state（惯例）
    state = face_db.execute(
        "SELECT stats FROM face_derive_state WHERE face = ?",
        (ps.FACE_NAME,),
    ).fetchone()
    assert state is not None
    # 重跑幂等
    again = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T01:00:00+00:00"
    )
    assert again["rows"] == 4
    assert face_db.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0] == 4
    store.close()
    duck_con.close()


def test_rebuild_admits_2016_17_era_with_pit_window(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """票 11 E-70 扩窗勘正（correctness F2）：SEASON_FROM=2016-17——「corpus
    赛果 2015-16 全量在库」前提证伪（10 准入联赛 2015-16 格全部 2016-01
    起半季，票 07 盘点把「455 场起」误读为全量）；2016-17 起逐格全量经
    审查验证。旧季构造性 PIT 语义随行：同日早场（<12h 赛日窗）不入晚场
    赛前态、隔周场全累计；2015-16 边界下不入。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "o1", "英超", "2016-17", "2016-08-08 12:45:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "o2", "英超", "2016-17", "2016-08-08 19:00:00", "丙", "甲", 1, 1
            ),
            _fixture_row(
                "o3", "英超", "2016-17", "2016-08-15 19:00:00", "甲", "丁", 0, 3
            ),
            _fixture_row(
                "x1", "英超", "2015-16", "2015-08-08 15:00:00", "甲", "乙", 1, 0
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    # now=季内（在途季豁免场次判据；小 fixture 场次远低于双循环下界）
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2016-08-16T00:00:00+00:00"
    )
    assert report["season_from"] == "2016-17"
    assert report["rows"] == 6  # 三场×两队；2015-16 边界下不入
    assert report["cells_admitted"] == 1
    assert report["cells_incomplete_rejected"] == 0
    # o2 与 o1 同日隔 6h15m < 12h 窗：甲赛前态不含 o1 战果（无快照→cv_uncovered
    # 仍准入——构造性 PIT 主从，旧季快照缺席同语义）
    o2 = face_db.execute(
        "SELECT pts_total_pre, played_pre FROM prematch_standings"
        " WHERE sid='o2' AND team_name='甲'"
    ).fetchone()
    assert (o2["pts_total_pre"], o2["played_pre"]) == (0, 0)
    # o3 隔周：甲含 o1（主胜 3）+o2（客平 1）=4 分 2 场
    o3 = face_db.execute(
        "SELECT pts_total_pre, played_pre FROM prematch_standings"
        " WHERE sid='o3' AND team_name='甲'"
    ).fetchone()
    assert (o3["pts_total_pre"], o3["played_pre"]) == (4, 2)
    store.close()
    duck_con.close()


def test_rebuild_completeness_guard_rejects_half_season_cell(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """edge-correct 票 11 correctness F2 回归：corpus 2015-16 格实为
    2016-01 起半季（10 准入联赛全部如此——英超 190/380、英冠 265/552，
    半季格 pts_pre=「1 月起零起点累计」非真实季内累计，~4,030 行无标记
    语义错误）。逐格完整性守卫两判据：季始窗（首行 kickoff 月 ∉ 7-9 月
    =格头缺）拒入；已完结季场次 <2/3×双循环下界拒入（在途季豁免——
    尾部进行中非缺口）；命中行不入表+stats 单列可查。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            # 半季格形态：首行 kickoff 在 1 月（corpus 2015-16 格实态同构）
            _fixture_row(
                "h1", "英超", "2016-17", "2017-01-02 20:45:00", "甲", "乙", 2, 0
            ),
            # 完结季场次短缺：季始窗正常但 3 场 << 2/3×双循环（4 队下界 8）
            _fixture_row(
                "c1", "英冠", "2016-17", "2016-08-06 19:00:00", "丙", "丁", 1, 0
            ),
            _fixture_row(
                "c2", "英冠", "2016-17", "2016-08-13 19:00:00", "戊", "丙", 0, 1
            ),
            _fixture_row(
                "c3", "英冠", "2016-17", "2016-08-20 19:00:00", "丁", "戊", 1, 1
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2026-11-18T00:00:00+00:00"
    )
    assert report["rows"] == 0
    assert report["cells_incomplete_rejected"] == 2
    reasons = {
        (cell["league"], cell["season"]): cell["reason"]
        for cell in report["incomplete_rejected"]
    }
    assert "season_head_gap" in reasons[("英超", "2016-17")]
    assert "match_count_short" in reasons[("英冠", "2016-17")]
    assert face_db.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0] == 0
    # 在途季豁免：同一短缺格 now=季内 ⇒ 场次判据不触发、正常准入
    duck_con2 = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con2,
        [
            _fixture_row(
                "c1", "英冠", "2016-17", "2016-08-06 19:00:00", "丙", "丁", 1, 0
            ),
            _fixture_row(
                "c2", "英冠", "2016-17", "2016-08-13 19:00:00", "戊", "丙", 0, 1
            ),
        ],
    )
    try:
        report2 = ps.rebuild_prematch_standings(
            face_db, store, duck_con2, now="2016-08-14T00:00:00+00:00"
        )
        assert report2["cells_incomplete_rejected"] == 0
        assert report2["rows"] == 4
    finally:
        duck_con2.close()
    store.close()
    duck_con.close()


def test_rebuild_resolves_team_id_via_club_seasons(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """team_id 经 srct_club_seasons 同站折（GB 双联赛覆盖面）；非 GB 诚实 NULL。"""
    face_db.execute(
        """
        INSERT INTO srct_club_seasons (
            league_id, season, team_id, team_name_cn, team_name_tw,
            team_name_en, league_name_cn, league_name_en, source_key,
            parse_version, materialized_at)
        VALUES (36, '2024-2025', 18, '甲', '甲', 'Jia', '英格兰超级联赛',
                'English Premier League', 'k', 'srct_league_season_v1', 't'),
               (36, '2024-2025', 19, '乙', '乙', 'Yi', '英格兰超级联赛',
                'English Premier League', 'k', 'srct_league_season_v1', 't')
        """
    )
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "s1b", "土超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-18T00:00:00+00:00"
    )
    assert report["team_id_resolved"] == 2  # 英超两行
    assert report["team_id_missing"] == 2  # 土超无队籍面 → NULL 诚实缺
    rows = {
        (r["league"], r["team_name"]): r["team_id"]
        for r in face_db.execute(
            "SELECT league, team_name, team_id FROM prematch_standings"
        ).fetchall()
    }
    assert rows[("英超", "甲")] == 18
    assert rows[("土超", "甲")] is None
    store.close()
    duck_con.close()


def test_rebuild_quarantines_disagreeing_cell(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """格级一致率 <0.90 → 该格行不入表、quarantine 记录在 stats 可查。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 0, 3
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    # s2 赛前真值：甲主胜 3 分；快照错标 0 → 一致率 0.5 < 0.90
    _seed_analysis_bronze(
        store,
        [
            _bronze_row("s2", _snap_payload({"甲": 0}, {"乙": 0})),
        ],
    )
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T00:00:00+00:00"
    )
    assert report["cells_quarantined"] == 1
    assert report["rows"] == 0
    quarantined = report["quarantined"]
    assert quarantined[0]["league"] == "英超"
    assert quarantined[0]["season"] == "2024-25"
    assert quarantined[0]["agreement"] == 0.5
    store.close()
    duck_con.close()


def test_rebuild_cv_degraded_parse_on_all_rows_dropped(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """correctness F1 回归：快照格式全不匹配 → n_obs=0 不冒充真无快照
    （cv_uncovered）——标 cv_degraded_parse 单列、仍准入、拒行计数可见。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 0, 3
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    # _ROW_RE 全拒形态（源格式漂移）：bronze 有快照但一行都解析不出
    _seed_analysis_bronze(
        store,
        [
            _bronze_row(
                "s2",
                {
                    "arrays": {
                        "homeScoreStr": ["not|a|row", "###"],
                        "guestScoreStr": [""],
                    }
                },
            ),
        ],
    )
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T00:00:00+00:00"
    )
    assert report["cells_admitted"] == 1
    assert report["cells_cv_uncovered"] == 0  # 有快照痕迹，不静默当真无快照
    assert report["cells_cv_degraded_parse"] == 1
    assert report["snapshot_rows_dropped"] == 3
    degraded = report["cv_degraded_parse_cells"][0]
    assert degraded["league"] == "英超"
    assert degraded["n_obs"] == 0
    assert degraded["snapshot_rows_dropped"] == 3
    assert report["rows"] == 4  # 仍准入（特征值主从=构造性重建）
    store.close()
    duck_con.close()


def test_rebuild_snapshot_teams_unmatched_denominator_shrink(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """correctness F1 回归：系统性队名漂移（差一名）从分母静默消失——
    snapshot_teams_unmatched 计数可见，分母缩水如实显形。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 0, 3
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    # s2 赛前真值：甲主胜 3 分；快照把「甲」写成「甲甲」（漂移）且带积分
    _seed_analysis_bronze(
        store,
        [_bronze_row("s2", _snap_payload({"甲甲": 3, "丙": 0}, {"乙": 0}))],
    )
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T00:00:00+00:00"
    )
    assert report["snapshot_teams_unmatched"] == 1  # 甲甲：不在任何 fixture 行
    assert report["snapshot_rows_dropped"] == 0
    # 分母缩水可见：n_obs=1（只剩乙客拆分可比；丙=真未出场不计），1.0 准入
    assert report["cv_observations"] == 1
    assert report["cv_hits"] == 1
    assert report["cells_admitted"] == 1
    assert report["cells_cv_uncovered"] == 0
    assert report["cells_cv_degraded_parse"] == 0  # n_obs>0 不触发塌缩标
    assert report["rows"] == 4
    store.close()
    duck_con.close()


def test_standings_stale_reason_tracks_universe_digest(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """赛前积分榜保鲜：输入面无实物无从比较；有实物而从未派生=missing。

    派生后记下完赛语料摘要，语料变了=stale（与自算 Elo 同口径）。
    """
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            ),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 1, 1
            ),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    part = (
        store.silver_path("srct", "fixture_universe")
        / "season=2024-25"
        / "competition=英超"
    )
    part.mkdir(parents=True)
    try:
        assert ps.standings_stale_reason(store, face_db) is None
        pq.write_table(pa.table({"sid": ["s1"]}), part / "data.parquet")
        assert ps.standings_stale_reason(store, face_db) == "standings_missing"
        ps.rebuild_prematch_standings(face_db, store, duck_con)
        assert ps.standings_stale_reason(store, face_db) is None
        pq.write_table(pa.table({"sid": ["s1", "s2"]}), part / "data.parquet")
        reason = ps.standings_stale_reason(store, face_db)
        assert reason is not None
        assert reason.startswith("standings_stale:")
    finally:
        store.close()
        duck_con.close()


def test_rebuild_empty_corpus_no_crash(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(duck_con, [])
    store = CorpusStore(tmp_path / "corpus")
    report = ps.rebuild_prematch_standings(face_db, store, duck_con)
    assert report["rows"] == 0
    assert face_db.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0] == 0
    store.close()
    duck_con.close()


def test_rebuild_degraded_duck_keeps_old_rows(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """duck 桥缺席=degraded：零动作不清旧面（fail-loud 哲学，materialize 先例）。"""
    duck_con = duckdb.connect(":memory:")
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row(
                "s1", "英超", "2024-25", "2024-08-17 15:00:00", "甲", "乙", 2, 0
            )
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-18T00:00:00+00:00"
    )
    assert face_db.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0] == 2
    degraded = ps.rebuild_prematch_standings(face_db, store, None)
    assert degraded["rows"] == 0
    assert "degraded" in degraded
    # 旧行保留
    assert face_db.execute("SELECT COUNT(*) FROM prematch_standings").fetchone()[0] == 2
    store.close()
    duck_con.close()


def test_stream_snapshots_latest_per_sid(tmp_path: Path) -> None:
    """bronze 重复捕获取 fetched_at 最新；payload 解析成主/客拆分榜。"""
    store = CorpusStore(tmp_path / "corpus")
    _seed_analysis_bronze(
        store,
        [
            _bronze_row(
                "s1",
                _snap_payload({"甲": 3}, {"乙": 1}),
                fetched_at="2026-10-01T00:00:00+00:00",
            ),
            _bronze_row(
                "s1",
                _snap_payload({"甲": 6}, {"乙": 1}),
                fetched_at="2026-10-02T00:00:00+00:00",
            ),
            _bronze_row("s1", {"arrays": {}}, fetched_at="2026-09-30T00:00:00+00:00"),
        ],
    )
    snapshots = ps.load_standings_snapshots(store)
    assert set(snapshots) == {"s1"}
    snap = snapshots["s1"]
    assert snap.home == {"甲": 6}
    assert snap.away == {"乙": 1}
    assert snap.observed_at == "2026-10-02T00:00:00+00:00"
    store.close()


def test_stream_snapshots_mixed_offsets_pick_true_latest(tmp_path: Path) -> None:
    """correctness F4：Z 后缀与 +08:00 偏移混排——原串字典序会选错行，
    解析成 datetime 后比较选真正最新捕获。"""
    store = CorpusStore(tmp_path / "corpus")
    _seed_analysis_bronze(
        store,
        [
            # 字典序更大（T20>T15）但实为 2026-10-01T12:00Z——非最新
            _bronze_row(
                "s1",
                _snap_payload({"甲": 3}, {"乙": 1}),
                fetched_at="2026-10-01T20:00:00+08:00",
            ),
            # 字典序更小但实为 2026-10-01T15:00Z——真正最新
            _bronze_row(
                "s1",
                _snap_payload({"甲": 6}, {"乙": 1}),
                fetched_at="2026-10-01T15:00:00Z",
            ),
        ],
    )
    snapshots = ps.load_standings_snapshots(store)
    snap = snapshots["s1"]
    assert snap.observed_at == "2026-10-01T15:00:00Z"
    assert snap.home == {"甲": 6}
    store.close()


def test_stream_snapshots_bad_fetched_at_fails_loud(tmp_path: Path) -> None:
    """correctness F4：fetched_at 坏串 fail-loud——ValueError 带 bronze 行号。"""
    store = CorpusStore(tmp_path / "corpus")
    _seed_analysis_bronze(
        store,
        [
            _bronze_row(
                "s1", _snap_payload({"甲": 3}, {"乙": 1}), fetched_at="not-a-time"
            ),
        ],
    )
    with pytest.raises(ValueError, match="第 1 行"):
        ps.load_standings_snapshots(store)
    store.close()


# —— CLI 接线（silver fixture_universe → corpus.duckdb → 命令闭环） ——


def test_cli_prematch_standings_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """prematch-standings 命令注册 + silver 派生闭环（conftest 隔离路径内）。"""
    from goalx_backend import cli
    from goalx_backend.config import Settings
    from goalx_backend.data import corpus_duckdb, silver
    from goalx_backend.data.ingest import srct_silver

    args = cli.build_parser().parse_args(["prematch-standings"])
    settings = Settings(corpus_root=tmp_path / "corpus", db_path=tmp_path / "goalx.db")
    store = CorpusStore(settings.corpus_root)
    root = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    # 4 队完整双循环（12 场=每对主客两遇）：满足逐格完整性守卫场次下界
    # （≥2/3×n(n−1)=8）——CLI 无 now 注入口，季完结后重跑亦不误拒
    pairs = [
        ("甲", "乙", 2, 0),
        ("丙", "丁", 1, 1),
        ("甲", "丙", 0, 3),
        ("乙", "丁", 1, 1),
        ("甲", "丁", 2, 2),
        ("乙", "丙", 0, 1),
    ]
    matches = []
    day = dt.datetime(2024, 8, 17, 15, 0)
    for r, (h, a, hg, ag) in enumerate(pairs):
        for leg, (hh, aa, gh, ga) in enumerate(((h, a, hg, ag), (a, h, ag, hg))):
            kickoff = day + dt.timedelta(days=7 * r, hours=3 * leg)
            matches.append(
                {
                    "sid": f"m{r}{leg}",
                    "league": "英超",
                    "kickoff": kickoff,
                    "home": hh,
                    "away": aa,
                    "home_goals": gh,
                    "away_goals": ga,
                    "stage": "league",
                    "day": kickoff.date().isoformat(),
                }
            )
    silver.write_partition(
        root / "season=2024-25" / "competition=英超",
        matches,
        srct_silver._FIXTURE_SCHEMA,
    )
    silver.write_dataset_meta(
        root,
        {"silver_version": srct_silver.SILVER_VERSION, "built_at": "t", "rows": 12},
    )
    corpus_duckdb.build_corpus_duckdb(store)
    store.close()

    cli._cmd_prematch_standings(args, settings=settings)
    payload = json.loads(capsys.readouterr().out)
    assert payload["rows"] == 24
    assert payload["cells_incomplete_rejected"] == 0

    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT sid, team_name, pts_total_pre FROM prematch_standings"
        ).fetchall()
        assert len(rows) == 24
        # m20=甲 0-3 丙（第 3 轮 leg0）：甲赛前=R0 两腿（m00 主胜+m01 客胜）
        # =6 分；丙=R1 两腿两平=2 分
        totals = {r["team_name"]: r["pts_total_pre"] for r in rows if r["sid"] == "m20"}
        assert totals == {"甲": 6, "丙": 2}
    finally:
        conn.close()


# —— 逐联赛积分榜水位（quant-data-repair 票 04）——


def test_standings_watermark_reasons_pure() -> None:
    """纯计算：应有/现有/仍缺与逐原因——联赛不在准入面、季前于下界、格拒入、
    格隔离、格已准入却无行（单列待查）。"""
    expected = [
        ("a", "英超", "2015-16"),
        ("b", "土超", "2020-21"),
        ("c", "荷甲", "2024-25"),
        ("d", "英超", "2024-25"),
        ("e", "瑞超", "2024-25"),
    ]
    state: dict[str, object] = {
        "incomplete_rejected": [
            {"league": "英超", "season": "2015-16", "reason": "season_head_gap:x"}
        ],
        "quarantined": [{"league": "土超", "season": "2020-21"}],
    }
    report = ps.standings_watermark(expected, have={"c"}, state=state)
    by_league = report["by_league"]
    assert by_league is not None
    assert by_league["英超"] == {
        "expected": 2,
        "have": 0,
        "missing": 2,
        # 2015-16 格虽被完整性守卫拒，但先归到更上游的「季前于下界」
        "reasons": {ps.REASON_BEFORE_FLOOR: 1, ps.REASON_UNEXPLAINED: 1},
    }
    assert by_league["土超"]["reasons"] == {ps.REASON_QUARANTINED: 1}
    assert by_league["荷甲"] == {"expected": 1, "have": 1, "missing": 0, "reasons": {}}
    assert by_league["瑞超"]["reasons"] == {ps.REASON_NOT_ADMITTED: 1}
    assert report["total"] == {"expected": 5, "have": 1, "missing": 4}
    # 无从归属（没有那次派生的 stats）：仍缺只计数
    blind = ps.standings_watermark([("d", "英超", "2024-25")], have=set(), state=None)
    assert blind["by_league"]["英超"]["reasons"] == {ps.REASON_UNEXPLAINED: 1}


def test_rebuild_records_watermark_before_and_after(
    tmp_path: Path, face_db: sqlite3.Connection
) -> None:
    """重建把重算前/后两侧水位随 stats 落 face_derive_state：前=空表，后=本轮补齐；
    再跑一次时「前」即上一轮的「后」。"""
    duck_con = duckdb.connect(":memory:")
    base = "2024-08-17 15:00:00"
    _seed_fixture_universe(
        duck_con,
        [
            _fixture_row("s1", "英超", "2024-25", base, "甲", "乙", 2, 0),
            _fixture_row(
                "s2", "英超", "2024-25", "2024-08-24 15:00:00", "丙", "甲", 1, 1
            ),
            _fixture_row("x1", "比甲", "2024-25", base, "甲", "乙", 1, 0),
            _fixture_row("x2", "英超", "2014-15", base, "甲", "乙", 1, 0),
            _fixture_row(
                "x3", "欧冠杯", "2024-25", base, "甲", "乙", 1, 0, stage="main"
            ),
            _fixture_row("x4", "英超", "2024-25", base, "丙", "丁", None, None),
        ],
    )
    store = CorpusStore(tmp_path / "corpus")
    report = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T00:00:00+00:00"
    )
    watermark = report["watermark"]
    assert watermark is not None
    before, after = watermark["before"], watermark["after"]
    assert before["by_league"]["英超"]["have"] == 0
    assert before["by_league"]["英超"]["reasons"] == {
        ps.REASON_BEFORE_FLOOR: 1,
        ps.REASON_UNEXPLAINED: 2,
    }
    assert after["by_league"]["英超"] == {
        "expected": 3,
        "have": 2,
        "missing": 1,
        "reasons": {ps.REASON_BEFORE_FLOOR: 1},
    }
    assert after["by_league"]["比甲"]["reasons"] == {ps.REASON_NOT_ADMITTED: 1}
    assert after["total"] == {"expected": 4, "have": 2, "missing": 2}
    # 落账可查（JSON 可序列化）
    stored = ps.derive_state(face_db)
    assert stored is not None
    assert stored["watermark"] == watermark
    again = ps.rebuild_prematch_standings(
        face_db, store, duck_con, now="2024-08-30T01:00:00+00:00"
    )
    assert again["watermark"]["before"] == after
    store.close()
    duck_con.close()


def test_standings_watermark_view_degrades_without_running_face(tmp_path: Path) -> None:
    """运行面桥缺席（未 ATTACH goalx）：只报应有数并如实标降级，不炸覆盖审计。"""
    from goalx_backend import tasks
    from goalx_backend.data.ingest import coverage_reads

    duck_con = duckdb.connect(":memory:")
    duck_con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, league VARCHAR,"
        " season VARCHAR, kickoff TIMESTAMP, day VARCHAR, stage VARCHAR)"
    )
    duck_con.execute(
        "INSERT INTO fixture_universe VALUES"
        " ('s1', '英超', '2024-25', NULL, 'd', 'league')"
    )
    try:
        finished = coverage_reads.load_finished(duck_con)
        view = tasks.standings_watermark_view(duck_con, finished)
    finally:
        duck_con.close()
    assert view["total"] == {"expected": 1}
    assert "degraded" in view
