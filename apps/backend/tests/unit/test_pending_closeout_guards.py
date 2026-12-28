"""回归测试：只读 SQLite URI 编码、晨检 scope 供给面与实盘帧反转护栏。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from goalx_backend import morning_check as mc
from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import (
    fixtures as fx_store,
)
from goalx_backend.data import (
    jc_hhad_features,
    jc_srct_identity,
    ops_sentinel,
    silver,
)
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import held_audit
from goalx_backend.db import (
    connect,
    connect_research,
    migrate,
    migrate_research,
    readonly_sqlite_uri,
)
from goalx_backend.models import MatchCodeInput, Tier

_INSERT_SHIFT_SQL = """
INSERT INTO srct_shift_matches (
    sid, league, home, away, kickoff_utc, in_scope,
    capture_reason, first_seen_at, beats, last_beat_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@pytest.mark.parametrize(
    "dir_name",
    [
        "dir#hash",
        "dir?query=1",
        "dir%25pct",
        "dir with spaces",
        "目录_中文#1?x",
    ],
)
def test_readonly_sqlite_uri_preserves_reserved_characters(
    tmp_path: Path, dir_name: str
) -> None:
    """票 07：路径含 #, ?, %, 空格, 中文时，只读连接不截断 URI、不新建幽灵空库。"""
    parent = tmp_path / dir_name
    parent.mkdir(parents=True, exist_ok=True)
    db_file = parent / "goalx#1?test%db.sqlite"

    rw = sqlite3.connect(db_file)
    rw.execute("CREATE TABLE probe (v INTEGER NOT NULL)")
    rw.execute("INSERT INTO probe (v) VALUES (42)")
    rw.commit()
    rw.close()

    before_entries = sorted(p.name for p in tmp_path.rglob("*"))

    ro = connect(db_file, readonly=True)
    try:
        val = ro.execute("SELECT v FROM probe").fetchone()[0]
        assert val == 42
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("INSERT INTO probe (v) VALUES (99)")
    finally:
        ro.close()

    snap_target = tmp_path / "snap.sqlite"
    tasks._snapshot_db(db_file, snap_target)
    snap_conn = sqlite3.connect(readonly_sqlite_uri(snap_target), uri=True)
    try:
        assert snap_conn.execute("SELECT v FROM probe").fetchone()[0] == 42
    finally:
        snap_conn.close()
    snap_target.unlink()

    store = CorpusStore(parent / "corpus#root?v=1")
    store.ingest_raw("srct", "day_page", "2026-11-01", b"<html></html>", ext=".htm")
    cp_ro = held_audit.open_checkpoint_readonly(store)
    try:
        count = cp_ro.execute("SELECT COUNT(*) FROM raw_artifacts").fetchone()[0]
        assert count == 1
    finally:
        cp_ro.close()
    assert store.quarantine_records_if_present() == []
    store.close()

    r_file = parent / "research#1?ro.sqlite"
    r_rw = connect_research(r_file)
    migrate_research(r_rw)
    r_rw.close()
    r_ro = connect_research(r_file, readonly=True)
    r_ro.close()
    rows_n, _digest = jc_hhad_features.bridge_rows_digest(r_file)
    assert rows_n == 0

    ghost_candidates = [
        p
        for p in tmp_path.rglob("*")
        if p.name not in before_entries
        and "corpus#root?v=1" not in p.as_posix()
        and not p.name.startswith("research#1?ro.sqlite")
    ]
    assert ghost_candidates == []


def test_morning_check_corpus_scope_supply_visibility(tmp_path: Path) -> None:
    """票 02 & F4：区分采集断供、shift 停摆(红)、国际比赛周(黄)与非 UTC 时区。"""
    store = CorpusStore(tmp_path / "corpus")
    nov_now = datetime(2026, 11, 15, 1, 5, tzinfo=UTC)
    feb_now = datetime(2026, 2, 15, 1, 5, tzinfo=UTC)
    cst = timezone(timedelta(hours=8))

    def _set_raw_fetched(ts: datetime, provider: str = "srct") -> None:
        store.ingest_raw(provider, "bfdata", "live", b"payload", ext=".js")
        store._checkpoint().execute(
            "UPDATE raw_artifacts SET fetched_at = ?",
            (ts.isoformat(timespec="seconds"),),
        )
        store._checkpoint().commit()

    _set_raw_fetched(nov_now - timedelta(hours=40))
    assert mc.check_corpus(store, now=nov_now).status == mc.FAIL

    # F4-A：其它源写 raw 使 fetched_at 新鲜，但 srct-shift >36h 无拍点 -> FAIL
    _set_raw_fetched(nov_now - timedelta(hours=1), provider="news_pit")
    cp = store._checkpoint()
    cp.execute(
        _INSERT_SHIFT_SQL,
        (
            "1001",
            "英超",
            "阿森纳",
            "切尔西",
            "2026-11-08T15:00:00+00:00",
            1,
            "corpus_scope",
            (nov_now - timedelta(hours=96)).isoformat(timespec="seconds"),
            4,
            (nov_now - timedelta(hours=90)).isoformat(timespec="seconds"),
        ),
    )
    cp.commit()
    dead_shift = mc.check_corpus(store, now=nov_now)
    assert dead_shift.status == mc.FAIL
    assert "srct-shift 停摆" in dead_shift.detail

    # out-of-scope 持续建档（shift 活着），in_scope 断流 >48h（11 月）-> 黄态预期注记
    cp.execute(
        _INSERT_SHIFT_SQL,
        (
            "1002",
            "国际友谊",
            "日本",
            "巴西",
            "2026-11-15T10:00:00+00:00",
            0,
            "",
            (nov_now - timedelta(hours=2)).isoformat(timespec="seconds"),
            1,
            (nov_now - timedelta(hours=1)).isoformat(timespec="seconds"),
        ),
    )
    cp.commit()

    item_nov = mc.check_corpus(store, now=nov_now)
    assert item_nov.status == mc.DEGRADED
    assert "scope 间歇（国际比赛周预期）" in item_nov.detail
    assert "in_scope近24h新建=0" in item_nov.detail

    # 非国际比赛周（2 月）同款枯竭 -> 黄态通用 scope 供给间歇
    _set_raw_fetched(feb_now - timedelta(hours=1))
    cp.execute(
        "UPDATE srct_shift_matches SET first_seen_at = ?, last_beat_at = ? "
        "WHERE sid = '1002'",
        (
            (feb_now - timedelta(hours=2)).isoformat(timespec="seconds"),
            (feb_now - timedelta(hours=1)).isoformat(timespec="seconds"),
        ),
    )
    cp.execute(
        "UPDATE srct_shift_matches SET first_seen_at = ? WHERE sid = '1001'",
        ((feb_now - timedelta(hours=72)).isoformat(timespec="seconds"),),
    )
    cp.commit()
    item_feb = mc.check_corpus(store, now=feb_now)
    assert item_feb.status == mc.DEGRADED
    assert "scope 供给间歇" in item_feb.detail

    # F4-B：20h 前有新 in_scope 建档，以 +08:00 CST 查询仍识别 in_scope_new=1 -> OK
    cp.execute(
        _INSERT_SHIFT_SQL,
        (
            "1003",
            "英超",
            "利物浦",
            "曼城",
            "2026-11-21T12:30:00+00:00",
            1,
            "corpus_scope",
            (nov_now - timedelta(hours=20)).isoformat(timespec="seconds"),
            1,
            (nov_now - timedelta(hours=1)).isoformat(timespec="seconds"),
        ),
    )
    cp.commit()
    _set_raw_fetched(nov_now - timedelta(hours=1))
    item_recovered = mc.check_corpus(store, now=nov_now.astimezone(cst))
    assert item_recovered.status == mc.OK
    assert "in_scope近24h新建=1" in item_recovered.detail
    store.close()


def _write_day_catalog_parquet(
    store: CorpusStore, rows: list[dict[str, object]]
) -> None:
    root = store.silver_path("srct", "day_catalog")
    root.mkdir(parents=True, exist_ok=True)
    schema = pa.schema(
        [
            pa.field("sid", pa.string()),
            pa.field("home_goals", pa.int16()),
            pa.field("away_goals", pa.int16()),
        ]
    )
    pq.write_table(
        pa.Table.from_pylist(rows, schema=schema),
        root / "data.parquet",
        compression="zstd",
    )


def _seed_live_frame_fixtures(
    conn: sqlite3.Connection, rconn: sqlite3.Connection, store: CorpusStore
) -> tuple[int, int, int]:
    comp_id = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    teams = {
        name: fx_store.upsert_team(conn, name)
        for name in ("阿森纳", "切尔西", "利物浦", "曼城", "热刺", "曼联", "埃弗顿")
    }
    f_ok = fx_store.upsert_fixture(
        conn, comp_id, "2026-12-20T15:00:00+00:00", teams["阿森纳"], teams["切尔西"]
    )
    f_mirror = fx_store.upsert_fixture(
        conn, comp_id, "2026-12-20T17:30:00+00:00", teams["利物浦"], teams["曼城"]
    )
    f_pool_rev = fx_store.upsert_fixture(
        conn, comp_id, "2026-12-21T16:30:00+00:00", teams["热刺"], teams["曼联"]
    )
    f_voided = fx_store.upsert_fixture(
        conn, comp_id, "2026-12-20T19:00:00+00:00", teams["阿森纳"], teams["埃弗顿"]
    )
    for fid, code, bdate, jid in (
        (f_ok, "周六001", "2026-12-20", "900001"),
        (f_mirror, "周六002", "2026-12-20", "900002"),
        (f_pool_rev, "周日003", "2026-12-21", "900003"),
        (f_voided, "周六004", "2026-12-20", "900004"),
    ):
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                code=code,
                business_date=bdate,
                source_match_id=jid,
            ),
        )
    now_iso = "2026-12-20T20:00:00+00:00"
    later_iso = "2026-12-20T21:00:00+00:00"
    for mid, fid, hg, ag, wflag in (
        (900001, f_ok, 2, 1, "H"),
        (900002, f_mirror, 1, 2, "A"),
        (900004, f_voided, 1, 2, "A"),
    ):
        conn.execute(
            """
            INSERT INTO uniform_result_observations
                (match_id, match_num_str, match_date, fixture_id, result_status,
                 pool_status, full_score_raw, home_goals, away_goals, win_flag,
                 void_flag, observed_at, parse_version, created_at)
            VALUES (
                ?, '周六', '2026-12-20', ?, '2', 'Payout', ?, ?, ?, ?, 0, ?, 'v1', ?
            )
            """,
            (mid, fid, f"{hg}:{ag}", hg, ag, wflag, now_iso, now_iso),
        )
    # F2-B：900004 后续追加 Refund void 行 -> fail-closed 剔除，不得误报镜像
    conn.execute(
        """
        INSERT INTO uniform_result_observations
            (match_id, match_num_str, match_date, fixture_id, result_status,
             pool_status, full_score_raw, home_goals, away_goals, win_flag,
             void_flag, observed_at, parse_version, created_at)
        VALUES (900004, '周六', '2026-12-20', ?, '2', 'Refund', '1:2', 1, 2, 'A',
                1, ?, 'v1', ?)
        """,
        (f_voided, later_iso, later_iso),
    )
    # F2-A：即便 draw_results 已被源T先行写入 2:1，不得遮蔽 uniform 1:2 的镜像告警
    conn.execute(
        """
        INSERT INTO draw_results
            (fixture_id, home_goals, away_goals, void, source, created_at)
        VALUES (?, 2, 1, 0, 'srct', ?)
        """,
        (f_mirror, now_iso),
    )
    conn.execute(
        "INSERT INTO pool_periods (market_code, period_no) VALUES ('ttt14', '26199')"
    )
    period_id = int(
        conn.execute("SELECT id FROM pool_periods WHERE period_no='26199'").fetchone()[
            0
        ]
    )
    conn.execute(
        """
        INSERT INTO pool_matches (
            pool_period_id, match_seq, source_match_id, league,
            kickoff_utc, home_team, away_team
        ) VALUES
            (?, 1, '900001', '英超', ?, '阿森纳', '切尔西'),
            (?, 2, '900003', '英超', ?, '曼联', '热刺')
        """,
        (period_id, now_iso, period_id, now_iso),
    )
    conn.commit()

    rconn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY, sid TEXT,
            league_jc TEXT NOT NULL, league_srct TEXT NOT NULL,
            season TEXT NOT NULL, home_jc TEXT NOT NULL, away_jc TEXT NOT NULL,
            home_srct TEXT, away_srct TEXT, last_change_date TEXT NOT NULL,
            kickoff_date TEXT, method TEXT, tier TEXT, status TEXT NOT NULL,
            cause TEXT, score_check TEXT, strict INTEGER,
            meta TEXT NOT NULL, built_at TEXT NOT NULL
        )
        """
    )
    for jid, sid, hj, aj in (
        ("900001", "5001", "阿森纳", "切尔西"),
        ("900002", "5002", "利物浦", "曼城"),
        ("900004", "5004", "阿森纳", "埃弗顿"),
    ):
        rconn.execute(
            """
            INSERT INTO jc_srct_catalog (
                jc_match_id, sid, league_jc, league_srct, season,
                home_jc, away_jc, home_srct, away_srct, last_change_date,
                kickoff_date, method, tier, status, cause, score_check,
                strict, meta, built_at
            ) VALUES (
                ?, ?, '英超', '英超', '2026-27', ?, ?, ?, ?, '2026-12-20',
                '2026-12-20', 'exact', 'tier1', 'linked', NULL, 'unsettled',
                1, '{}', ?
            )
            """,
            (jid, sid, hj, aj, hj, aj, now_iso),
        )
    # 塞入两条历史 miss 行，验证 F3 limit=1 时 open_sale 反序候选置顶不被截断
    for idx in (1, 2):
        rconn.execute(
            """
            INSERT INTO jc_srct_catalog (
                jc_match_id, sid, league_jc, league_srct, season,
                home_jc, away_jc, home_srct, away_srct, last_change_date,
                kickoff_date, method, tier, status, cause, score_check,
                strict, meta, built_at
            ) VALUES (
                ?, NULL, '葡超', '葡超', '2026-27', '甲', '乙', NULL, NULL,
                '2026-12-25', NULL, NULL, NULL, 'miss', 'league_day_empty',
                NULL, NULL, '{}', ?
            )
            """,
            (f"80000{idx}", now_iso),
        )
    rconn.commit()
    _write_day_catalog_parquet(
        store,
        [
            {"sid": "5001", "home_goals": 2, "away_goals": 1},
            {"sid": "5002", "home_goals": 2, "away_goals": 1},
            {"sid": "5004", "home_goals": 2, "away_goals": 1},
        ],
    )
    return f_mirror, teams["利物浦"], teams["曼城"]


def test_live_frame_guard_surfaces_mirrored_and_pool_reversed_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """票 04 & F2/F3/F5/F6：镜像与足彩反序进人工通道，正常场与后续 void 零误报。"""
    settings = Settings(
        db_path=tmp_path / "ops.db",
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
    )
    conn = connect(settings.db_path)
    migrate(conn)
    rconn = connect_research(settings.research_db_path)
    migrate_research(rconn)
    store = CorpusStore(settings.corpus_root)

    try:
        f_mirror, t_liv, t_mci = _seed_live_frame_fixtures(conn, rconn, store)

        cli_queue = tasks.identity_adjudication_queue(settings=settings)
        live_cands = cli_queue["live_frame_candidates"]
        assert [c["subject"] for c in live_cands] == ["900002", "900003"]
        by_subj = {c["subject"]: c for c in live_cands}
        assert by_subj["900002"]["mirrored_score"] is True
        assert by_subj["900002"]["signals"] == ["uniform_srct_score_mirrored"]
        assert by_subj["900003"]["pool_order"] == "reversed"

        # F3：limit=1 时在售未入目录的 900003 置顶，不被 800001/800002 历史 miss 挤掉
        top1 = ops_sentinel.adjudication_queue_snapshot(
            conn, rconn, limit=1, store=store
        )
        assert [i["jc_match_id"] for i in top1["items"]] == ["900003"]

        ops_snap = ops_sentinel.adjudication_queue_snapshot(
            conn, rconn, limit=50, store=store
        )
        ids = {item["jc_match_id"] for item in ops_snap["items"]}
        assert {"900002", "900003"} <= ids
        assert "900001" not in ids
        assert "900004" not in ids

        # F5：catalog_link: confirm 不得静默摘除方向反序候选 900003
        jc_srct_identity.record_adjudication(
            rconn,
            subject="900003",
            kind=jc_srct_identity.KIND_CATALOG_LINK,
            decision="confirm",
            reason="仅记账链状态，未核方向",
            evidence_ref="link-note",
            decided_by="human-reviewer",
        )
        still_there = tasks.identity_adjudication_queue(settings=settings)
        assert "900003" in [c["subject"] for c in still_there["live_frame_candidates"]]

        # 确认未自动翻转运行库 fixtures 主客
        fx_row = conn.execute(
            "SELECT home_team_id, away_team_id FROM fixtures WHERE id = ?",
            (f_mirror,),
        ).fetchone()
        assert (int(fx_row["home_team_id"]), int(fx_row["away_team_id"])) == (
            t_liv,
            t_mci,
        )

        # F6：当所有已链行已落定 score_check='ok' 时，哨兵轮询零 Parquet 读取
        rconn.execute(
            "UPDATE jc_srct_catalog SET score_check = 'ok' WHERE status = 'linked'"
        )
        rconn.commit()
        parquet_calls: list[list[str]] = []
        orig_read = silver.read_parquet_sid_scores

        def _spy_parquet(path: Path, sids: object) -> dict[str, tuple[int, int]]:
            sid_list = list(sids) if isinstance(sids, (list, tuple, set)) else []
            if sid_list:
                parquet_calls.append(sid_list)
            return orig_read(path, sid_list)

        monkeypatch.setattr(silver, "read_parquet_sid_scores", _spy_parquet)
        ops_sentinel.ops_sentinel_snapshot(conn, rconn, store, settings)
        assert parquet_calls == []
    finally:
        store.close()
        rconn.close()
        conn.close()
