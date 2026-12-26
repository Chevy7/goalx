"""工作台滚动多日窗、官方完场比分 PIT 守门与无 N+1 批查回归单测。"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb, mapping, quote_evidence, today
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
