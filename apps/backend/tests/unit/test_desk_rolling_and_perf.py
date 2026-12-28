"""工作台滚动多日窗、官方完场比分 PIT 守门与无 N+1 批查回归单测。"""

from __future__ import annotations

import errno
import gzip
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

import duckdb
import pytest

from goalx_backend import migrations, storage_schemas
from goalx_backend.config import Settings
from goalx_backend.data import (
    corpus_duckdb,
    kernel_reads,
    mapping,
    quote_evidence,
    today,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_odds
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import forward_validation as fwd
from goalx_backend.models import DrawResultInput, MatchCodeInput, SnapshotInput, Tier

_SID_A = "96001"
_SID_B = "96002"
_SID_EMPTY = "96999"
_KICKOFF = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
_FETCHED = "2026-12-26T06:00:00+00:00"
_ROW_SHARP_A = "2.10|3.30|3.40|12-26 13:30|0.9|0.9|0.9|2026"
_ROW_SHARP_B = "2.15|3.25|3.35|12-26 13:40|0.9|0.9|0.9|2026"


def _envelope(sid: str) -> dict[str, object]:
    return {
        "provider": srct.SRCT_PROVIDER,
        "dataset": srct.ODDS_DATASET,
        "sid": sid,
        "fetched_at": _FETCHED,
        "parser_version": srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        "raw_sha": "0" * 64,
        "payload": {
            "meta": {},
            "game": [
                "9501|800001|TestSharpA|2.10|3.30|3.40|",
                "9502|800002|TestSharpB|2.15|3.25|3.35|",
            ],
            "game_detail": [
                f"800001^{_ROW_SHARP_A};",
                f"800002^{_ROW_SHARP_B};",
            ],
        },
    }


def _seed_fixture(
    db: sqlite3.Connection,
    *,
    label: str,
    business_date: str = "2026-12-26",
    kickoff: str = "2026-12-26T08:00:00+00:00",
) -> int:
    comp = fx_store.upsert_competition(db, "澳超", tier=Tier.TIER2)
    home = fx_store.upsert_team(db, f"主队{label}")
    away = fx_store.upsert_team(db, f"客队{label}")
    fid = fx_store.upsert_fixture(db, comp, kickoff, home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=business_date,
            code=f"周六{fid:03d}",
        ),
    )
    for sel, odd in (("h", 1.95), ("d", 3.45), ("a", 3.20)):
        fx_store.insert_odds_snapshot(
            db,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="sporttery",
                odds=odd,
                captured_at="2026-12-26T05:00:00+00:00",
                observed_at="2026-12-26T05:00:00+00:00",
            ),
        )
    db.commit()
    return fid


def test_connect_lockfree_never_opens_or_creates_checkpoint_db(tmp_path: Path) -> None:
    """只读 `:memory:` Parquet 连接不得在语料根下触碰或创建 `checkpoint.db`。"""
    corpus_root = tmp_path / "corpus"
    silver_dir = CorpusStore.silver_dir(corpus_root, "srct", "odds_change_event")
    silver_dir.mkdir(parents=True, exist_ok=True)
    part_path = silver_dir / "part-0.parquet"
    seed_con = duckdb.connect(":memory:")
    try:
        seed_con.execute(
            f"COPY (SELECT '1' AS sid, '1x2' AS market) TO '{part_path.as_posix()}'"
            " (FORMAT PARQUET)"
        )
    finally:
        seed_con.close()

    db_path = tmp_path / "workstation.sqlite"
    mig_conn = connect(db_path)
    migrate(mig_conn)
    mig_conn.close()

    settings = Settings(db_path=db_path, corpus_root=corpus_root)
    con = corpus_duckdb.connect_lockfree(settings)
    try:
        row = con.execute("SELECT count(*) FROM odds_change_event").fetchone()
        assert row is not None
        assert int(row[0]) == 1
        assert not (corpus_root / "checkpoint.db").exists()
    finally:
        con.close()


def test_forward_skill_report_batches_cutoffs_without_asof_batch(
    tmp_path: Path,
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`asof_batch=None` 时走单次批查，绝不退化为 N+1 全表扫。"""
    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        [_envelope(_SID_A), _envelope(_SID_B)],
    )
    srct_odds.build_odds_change_events(
        store,
        meta={
            _SID_A: {"sid": _SID_A, "kickoff": _KICKOFF, "league": "澳超"},
            _SID_B: {"sid": _SID_B, "kickoff": _KICKOFF, "league": "澳超"},
        },
    )
    con = duckdb.connect(str(corpus_duckdb.build_corpus_duckdb(store)), read_only=True)

    f1 = _seed_fixture(db, label="A")
    f2 = _seed_fixture(db, label="B")
    for fid, sid in ((f1, _SID_A), (f2, _SID_B)):
        mapping.link_fixture_sid(
            db, fid, sid, method="manual", now="2026-12-25T00:00:00+00:00"
        )
        db.execute(
            "INSERT INTO forecasts (fixture_id, track, model_version, issued_at,"
            " content_hash, payload) VALUES (?, 'ml', 'dc-a', ?, ?, ?)",
            (
                fid,
                "2026-12-26T06:30:00+00:00",
                f"hash-{fid}",
                json.dumps({"had_probs": {"h": 0.44, "d": 0.28, "a": 0.28}}),
            ),
        )
        rs_store.upsert_draw_result(
            db, DrawResultInput(fixture_id=fid, home_goals=2, away_goals=1)
        )
    db.commit()

    def _forbid_per_sid(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("forward_skill_report must not fall back to N+1 asof scan")

    monkeypatch.setattr(quote_evidence, "srct_snapshot_rows_asof", _forbid_per_sid)
    try:
        report = fwd.forward_skill_report(db, duck_con=con, asof_batch=None)
        assert report.coverage.scored == 2
        assert report.coverage.no_market_baseline == 0

        # asof_batch 对 Silver 快路径 / 0 行 sid 返回 None 时，同样一次批查不回退 N+1
        f_empty = _seed_fixture(db, label="Empty")
        mapping.link_fixture_sid(
            db, f_empty, _SID_EMPTY, method="manual", now="2026-12-25T00:00:00+00:00"
        )
        db.execute(
            "INSERT INTO forecasts (fixture_id, track, model_version, issued_at,"
            " content_hash, payload) VALUES (?, 'ml', 'dc-a', ?, ?, ?)",
            (
                f_empty,
                "2026-12-26T06:30:00+00:00",
                f"hash-{f_empty}",
                json.dumps({"had_probs": {"h": 0.44, "d": 0.28, "a": 0.28}}),
            ),
        )
        rs_store.upsert_draw_result(
            db, DrawResultInput(fixture_id=f_empty, home_goals=1, away_goals=1)
        )
        db.commit()

        report_fastpath = fwd.forward_skill_report(
            db,
            duck_con=con,
            asof_batch=lambda reqs: [None for _ in reqs],
        )
        assert report_fastpath.coverage.scored == 2
        assert report_fastpath.coverage.no_market_baseline == 1
    finally:
        con.close()
        store.close()


def test_build_today_view_avoids_empty_sid_fallback_and_enforces_pit_scores(
    tmp_path: Path,
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0 行已链 sid 传空列表不回退全扫；官方比分遵守开球与首见双 PIT 门。"""
    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(srct.SRCT_PROVIDER, srct.ODDS_DATASET, [_envelope(_SID_A)])
    srct_odds.build_odds_change_events(
        store,
        meta={_SID_A: {"sid": _SID_A, "kickoff": _KICKOFF, "league": "澳超"}},
    )
    con = duckdb.connect(str(corpus_duckdb.build_corpus_duckdb(store)), read_only=True)

    f_played = _seed_fixture(db, label="played", kickoff="2026-12-26T08:00:00+00:00")
    f_void = _seed_fixture(db, label="void", kickoff="2026-12-26T12:00:00+00:00")
    # 链接一个在 Silver 中 0 行的 sid，验证 bulk 缺键时不触发 srct_snapshot_rows_asof
    mapping.link_fixture_sid(
        db, f_played, _SID_EMPTY, method="manual", now="2026-12-25T00:00:00+00:00"
    )

    rs_store.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=f_played,
            home_goals=4,
            away_goals=2,
            half_home_goals=2,
            half_away_goals=1,
        ),
    )
    db.execute(
        "UPDATE draw_results SET first_seen_at = ?, created_at = ?"
        " WHERE fixture_id = ?",
        ("2026-12-26T10:30:00+00:00", "2026-12-26T10:30:00+00:00", f_played),
    )
    rs_store.upsert_draw_result(
        db,
        DrawResultInput(
            fixture_id=f_void,
            home_goals=0,
            away_goals=0,
            void=True,
            void_reason="postponed",
        ),
    )
    db.execute(
        "UPDATE draw_results SET first_seen_at = ?, created_at = ?"
        " WHERE fixture_id = ?",
        ("2026-12-26T09:00:00+00:00", "2026-12-26T09:00:00+00:00", f_void),
    )
    db.commit()

    def _forbid_per_sid(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("build_today_view must not fall back to per-sid scan")

    monkeypatch.setattr(quote_evidence, "srct_snapshot_rows_asof", _forbid_per_sid)
    try:
        # 1. 开球前且取消公告首见前：两场比分与取消态全部隐藏
        pre = {
            v.fixture_id: v
            for v in today.build_today_view(
                db, "2026-12-26", as_of="2026-12-26T07:30:00+00:00", duck_con=con
            )
        }
        assert pre[f_played].home_goals is None
        assert pre[f_played].away_goals is None
        assert pre[f_played].result_void is None
        assert pre[f_void].result_void is None

        # 2. 已过 f_played 开球但早于彩果本机首见（09:30 < 10:30）：严禁泄露完场比分；
        #    但 f_void 已于 09:00 首见赛前取消公告 → 允许展示取消态
        mid = {
            v.fixture_id: v
            for v in today.build_today_view(
                db, "2026-12-26", as_of="2026-12-26T09:30:00+00:00", duck_con=con
            )
        }
        assert mid[f_played].home_goals is None
        assert mid[f_played].away_goals is None
        assert mid[f_void].result_void is True
        assert mid[f_void].home_goals is None

        # 3. 到达/晚于彩果首见（10:30）：完整投影全场与半场比分
        post = {
            v.fixture_id: v
            for v in today.build_today_view(
                db, "2026-12-26", as_of="2026-12-26T10:30:00+00:00", duck_con=con
            )
        }
        assert post[f_played].home_goals == 4
        assert post[f_played].away_goals == 2
        assert post[f_played].half_home_goals == 2
        assert post[f_played].half_away_goals == 1
        assert post[f_played].result_void is False

        # 4. 首见时点损坏/不可解析时必须 fail-closed（即使已过开球时刻也绝不泄露比分）
        db.execute(
            "UPDATE draw_results SET first_seen_at = '', created_at = ''"
            " WHERE fixture_id = ?",
            (f_played,),
        )
        db.commit()
        corrupted = {
            v.fixture_id: v
            for v in today.build_today_view(
                db, "2026-12-26", as_of="2026-12-26T10:30:00+00:00", duck_con=con
            )
        }
        assert corrupted[f_played].home_goals is None
        assert corrupted[f_played].result_void is None
    finally:
        con.close()
        store.close()


def test_spill_uses_gzip_evicts_handles_and_unlinks_chunks_immediately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spill 写多成员 `.ndjson.gz`、逐块 unlink，且 `ENOSPC` 下句柄全关零泄漏。"""
    assert srct_odds._spill_name(0) == "000000.ndjson.gz"
    # 4 个 sid 分 2 块，上限=1 且按 0→1→0→1 交错 → 关后再开追加第 2 个 gzip member
    sids = ["96101", "96103", "96102", "96104"]
    kickoffs = {
        "96101": datetime(2026, 12, 26, 8, 0, tzinfo=UTC),
        "96102": datetime(2026, 12, 26, 8, 10, tzinfo=UTC),
        "96103": datetime(2026, 12, 26, 9, 0, tzinfo=UTC),
        "96104": datetime(2026, 12, 26, 9, 10, tzinfo=UTC),
    }
    meta = {
        sid: {"sid": sid, "kickoff": kickoffs[sid], "league": "澳超"} for sid in sids
    }
    store = CorpusStore(tmp_path / "corpus")
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        [_envelope(sid) for sid in sids],
    )
    monkeypatch.setattr(srct_odds, "_MAX_OPEN_SPILL_HANDLES", 1)

    remaining_at_last_emit: list[int] = []
    orig_emit = srct_odds._emit_sid

    def _spy_emit(sid: str, *args: object, **kwargs: object) -> None:
        if sid == "96104":
            spill_base = store.root / "tmp" / "srct_odds_spill"
            gz_files = list(spill_base.rglob("*.ndjson.gz"))
            remaining_at_last_emit.append(len(gz_files))
        orig_emit(sid, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(srct_odds, "_emit_sid", _spy_emit)
    try:
        rep_chunked = srct_odds.build_odds_change_events(store, chunk_sids=2, meta=meta)
        assert remaining_at_last_emit == [0]
        assert rep_chunked.events_1x2 == 8

        # 注入 ENOSPC：首句柄 close 抛错时，finally 仍必须关掉其余全部句柄
        monkeypatch.setattr(srct_odds, "_MAX_OPEN_SPILL_HANDLES", 4)
        opened: list[TextIO] = []
        orig_gzip_open = gzip.open

        class _EnospcWrapper:
            def __init__(self, inner: TextIO, fail_on_close: bool) -> None:
                self._inner = inner
                self._fail = fail_on_close
                self.closed = False

            def write(self, data: str) -> int:
                return self._inner.write(data)

            def close(self) -> None:
                self._inner.close()
                self.closed = True
                if self._fail:
                    raise OSError(errno.ENOSPC, "No space left on device")

        def _fake_gzip_open(*args: object, **kwargs: object) -> TextIO:
            raw = orig_gzip_open(*args, **kwargs)  # type: ignore[arg-type]
            if len(args) >= 2 and args[1] == "at":
                wrapped = _EnospcWrapper(raw, fail_on_close=(len(opened) == 2))  # type: ignore[arg-type]
                opened.append(wrapped)  # type: ignore[arg-type]
                return wrapped  # type: ignore[return-value]
            return raw  # type: ignore[return-value]

        monkeypatch.setattr(gzip, "open", _fake_gzip_open)
        spill_dir = tmp_path / "enospc_spill"
        spill_dir.mkdir()
        with pytest.raises(OSError, match="No space left"):
            srct_odds._spill_selected(
                store,
                srct.ODDS_DATASET,
                {"96101": 0, "96103": 1, "96102": 2},
                {"96101": 0, "96103": 1, "96102": 2},
                spill_dir,
            )
        assert len(opened) == 3
        assert all(h.closed for h in opened)
    finally:
        store.close()


def test_v80_post_iteration_adds_sale_statuses_index_and_batches_sale_anchor(
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v80 与 v2 均含新索引，整窗单次锚查且排除未确认候选链。"""
    assert any(
        "idx_sale_statuses_state_observed" in ddl
        for ddl in storage_schemas._CATALOG_INDEX_DDL
    )
    db.execute("DROP INDEX IF EXISTS idx_sale_statuses_state_observed")
    db.commit()
    assert migrations.v80_post_iteration_needs_upgrade(db) is True

    migrations.ensure_v80_post_iteration_schema(db)
    db.commit()
    assert migrations.v80_post_iteration_needs_upgrade(db) is False

    plan_rows = db.execute(
        "EXPLAIN QUERY PLAN SELECT MIN(observed_at) FROM sale_statuses "
        "WHERE sale_state = 'on_sale' AND observed_at >= ? AND observed_at < ?",
        ("2026-12-26T00:00:00+00:00", "2026-12-27T00:00:00+00:00"),
    ).fetchall()
    plan_text = " ".join(str(tuple(r)) for r in plan_rows)
    assert "idx_sale_statuses_state_observed" in plan_text

    f1 = _seed_fixture(db, label="nosale1", kickoff="2026-12-26T18:00:00+00:00")
    f2 = _seed_fixture(db, label="nosale2", kickoff="2026-12-26T19:00:00+00:00")
    # f1=已确认链，f2=未确认候选链 → window_srct_sids 只返回已确认链
    mapping.link_fixture_sid(
        db, f1, _SID_A, method="manual", now="2026-12-25T00:00:00+00:00"
    )
    db.execute(
        "INSERT INTO source_match_links (fixture_id, source, source_match_id,"
        " method, status, mapped_at, confirmed_at) VALUES (?, 'srct', ?,"
        " 'kickoff_exact', 'linked', '2026-12-25T00:00:00+00:00', NULL)",
        (f2, _SID_B),
    )
    for fid in (f1, f2):
        db.execute(
            "INSERT INTO sale_statuses (fixture_id, market_code, sale_state,"
            " single_eligible, observed_at, created_at) VALUES (?, 'had',"
            " 'not_on_sale', 0, '2026-12-26T05:00:00+00:00',"
            " '2026-12-26T05:00:00+00:00')",
            (fid,),
        )
    db.commit()

    sids, _ = today.window_srct_sids_and_seasons(
        db, "2026-12-26", days=1, as_of_iso="2026-12-26T06:00:00+00:00"
    )
    assert sids == [_SID_A]

    calls = 0
    orig_anchor = fx_store.sale_window_anchor_for

    def _counted_anchor(conn: sqlite3.Connection, as_of: str) -> str | None:
        nonlocal calls
        calls += 1
        return orig_anchor(conn, as_of)

    monkeypatch.setattr(fx_store, "sale_window_anchor_for", _counted_anchor)
    views = today.build_today_view(db, "2026-12-26", as_of="2026-12-26T06:00:00+00:00")
    assert len(views) == 2
    assert calls == 1


def test_pinned_odds_change_events_restores_view_across_sequential_windows(
    tmp_path: Path,
) -> None:
    """`connect_lockfree` 钉表零跨目录内省，非子集嵌套自动重钉并恢复外层。"""
    corpus_root = tmp_path / "corpus"
    store = CorpusStore(corpus_root)
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        [_envelope(_SID_A), _envelope(_SID_B)],
    )
    srct_odds.build_odds_change_events(
        store,
        meta={
            _SID_A: {"sid": _SID_A, "kickoff": _KICKOFF, "league": "澳超"},
            _SID_B: {"sid": _SID_B, "kickoff": _KICKOFF, "league": "澳超"},
        },
    )
    store.close()

    db_path = tmp_path / "workstation.sqlite"
    mig_conn = connect(db_path)
    migrate(mig_conn)
    mig_conn.close()

    con = corpus_duckdb.connect_lockfree(
        Settings(db_path=db_path, corpus_root=corpus_root)
    )
    try:
        with quote_evidence.pinned_odds_change_events(
            con, [_SID_A], seasons=["2026-27"]
        ):
            pinned_sids = {
                str(r[0])
                for r in con.execute(
                    "SELECT DISTINCT sid FROM odds_change_event"
                ).fetchall()
            }
            assert pinned_sids == {_SID_A}
            # 子集嵌套：零开销 no-op 保持外层临时表
            with quote_evidence.pinned_odds_change_events(
                con, [_SID_A], seasons=["2026-27"]
            ):
                still_a = {
                    str(r[0])
                    for r in con.execute(
                        "SELECT DISTINCT sid FROM odds_change_event"
                    ).fetchall()
                }
                assert still_a == {_SID_A}
            # 非子集嵌套：自动重钉暴露 _SID_B，退出内层后精确恢复外层 {_SID_A}
            with quote_evidence.pinned_odds_change_events(
                con, [_SID_B], seasons=["2026-27"]
            ):
                inner_b = {
                    str(r[0])
                    for r in con.execute(
                        "SELECT DISTINCT sid FROM odds_change_event"
                    ).fetchall()
                }
                assert inner_b == {_SID_B}
            after_inner = {
                str(r[0])
                for r in con.execute(
                    "SELECT DISTINCT sid FROM odds_change_event"
                ).fetchall()
            }
            assert after_inner == {_SID_A}

        restored_sids = {
            str(r[0])
            for r in con.execute(
                "SELECT DISTINCT sid FROM odds_change_event"
            ).fetchall()
        }
        assert restored_sids == {_SID_A, _SID_B}
    finally:
        con.close()


def test_kernel_reads_qualify_skips_invalid_latest_tick_and_filters_sharp_books() -> (
    None
):
    """`QUALIFY` 下推前先过滤非法赔率/超界返还率，确保回退至前一条合法报价。"""
    con = duckdb.connect(":memory:")
    try:
        con.execute(
            """
            CREATE TABLE odds_change_event (
                sid VARCHAR,
                bookmaker_id VARCHAR,
                market VARCHAR,
                kickoff TIMESTAMPTZ,
                published_at TIMESTAMPTZ,
                observed_at TIMESTAMPTZ,
                source_order INTEGER,
                odds_home DOUBLE,
                odds_draw DOUBLE,
                odds_away DOUBLE,
                line DOUBLE,
                home_water DOUBLE,
                away_water DOUBLE,
                season VARCHAR,
            published_read_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at),
            identity_confirmed_at TIMESTAMPTZ GENERATED ALWAYS AS (observed_at)
            )
            """
        )
        con.execute(
            """
            INSERT INTO odds_change_event VALUES
            -- 1x2: 旧合法 tick (2.10/3.30/3.40) + 新非法 tick (1.00/3.30/3.40)
            ('97001', 'srct:1x2:177', '1x2', '2026-12-27T14:00:00Z',
             '2026-12-27T04:00:00Z', '2026-12-27T04:00:00Z', 1,
             2.10, 3.30, 3.40, NULL, NULL, NULL, '2026-27'),
            ('97001', 'srct:1x2:177', '1x2', '2026-12-27T14:00:00Z',
             '2026-12-27T05:00:00Z', '2026-12-27T05:00:00Z', 2,
             1.00, 3.30, 3.40, NULL, NULL, NULL, '2026-27'),
            -- 软书商 tick：不进 sharp trajectory
            ('97001', 'srct:1x2:999', '1x2', '2026-12-27T14:00:00Z',
             '2026-12-27T04:30:00Z', '2026-12-27T04:30:00Z', 1,
             2.05, 3.35, 3.45, NULL, NULL, NULL, '2026-27'),
            -- ah: 旧合法水位 (0.92/0.94) + 新超界水位 (0.02/0.02, overround=1.96)
            ('97001', 'srct:ah:47', 'ah', '2026-12-27T14:00:00Z',
             '2026-12-27T04:10:00Z', '2026-12-27T04:10:00Z', 1,
             NULL, NULL, NULL, 0.5, 0.92, 0.94, '2026-27'),
            ('97001', 'srct:ah:47', 'ah', '2026-12-27T14:00:00Z',
             '2026-12-27T05:00:00Z', '2026-12-27T05:00:00Z', 2,
             NULL, NULL, NULL, 0.5, 0.02, 0.02, '2026-27')
            """
        )
        cutoff = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)
        inputs = kernel_reads.fetch_kernel_market_inputs_bulk(
            con, ["97001"], as_of_utc=cutoff, seasons=["2026-27"]
        )["97001"]
        by_book_1x2 = {q.bookmaker_id: q for q in inputs.quotes_1x2}
        assert by_book_1x2["srct:1x2:177"].home_odds == pytest.approx(2.10)
        assert len(inputs.quotes_ah) == 1
        assert inputs.quotes_ah[0].line == pytest.approx(-0.5)
        assert inputs.quotes_ah[0].side_a_odds == pytest.approx(1.92)

        trajs = kernel_reads.fetch_sharp_trajectories_bulk(
            con, ["97001"], as_of_utc=cutoff, seasons=["2026-27"]
        )["97001"]
        assert [t.kind for t in trajs] == [
            "pinnacle_1x2",
            "pinnacle_ah",
            "pinnacle_ah",
        ]
    finally:
        con.close()
