"""错链已传播的逐条定位（quant-data-repair 票 02）：identity-impact 只读读口。

合成运行库 + 研究库 + 语料树：一条链确认 → 旧版本有效窗内各消费读口落下
事实 → 撤回/降级/改指 → 逐条列全。只定位不更正；真源网络永不进测试。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from goalx_backend import db, tasks
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping, results
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.modelling import forecast, team_align
from goalx_backend.models import DrawResultInput, MatchCodeInput, Tier

#: 旧链版本的生效与终点（窗 [T_CONFIRMED, T_ENDED)）
T_CONFIRMED = "2026-11-01T00:00:00+00:00"
T_ENDED = "2026-12-05T00:00:00+00:00"
#: 窗内各事实的产生时刻
T_IN_WINDOW = "2026-11-15T12:00:00+00:00"
OFFICIAL_ID = "777001"
OLD_SID, NEW_SID = "990001", "990002"


@contextmanager
def _env(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Settings, CorpusStore]]:
    """迁移后的运行库（连接保持打开——只读连接靠在场的 WAL 面读）+ 研究库 + 语料树。"""
    settings = Settings(
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
        corpus_root=tmp_path / "corpus",
    )
    conn = db.connect(settings.db_path)
    db.migrate(conn)
    research = db.connect_research(settings.research_db_path)
    research.close()
    store = CorpusStore(settings.corpus_root)
    try:
        yield conn, settings, store
    finally:
        store.close()
        conn.close()


def _fixture(
    conn: sqlite3.Connection,
    *,
    official_id: str | None = OFFICIAL_ID,
    day: str = "2026-11-28",
) -> tuple[int, int, int]:
    competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    home, away = (
        fx_store.upsert_team(conn, "主队代称"),
        fx_store.upsert_team(conn, "客队代称"),
    )
    fid = fx_store.upsert_fixture(
        conn, competition, f"{day}T12:00:00+00:00", home, away
    )
    if official_id is not None:
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid, kind="jingcai", business_date=day, code="周六001"
            ),
        )
        conn.execute(
            "UPDATE match_codes SET source_match_id = ? WHERE fixture_id = ?",
            (official_id, fid),
        )
    conn.commit()
    return fid, home, away


def _version_event(
    conn: sqlite3.Connection,
    fid: int,
    *,
    recorded_at: str,
    sid: str | None,
    status: str,
    confirmed_at: str | None,
    reason: str,
) -> None:
    """直接落一粒版本事件（模拟同步写入口之外的一次改链；事件表 append-only）。"""
    conn.execute(
        """
        INSERT INTO source_match_link_events
            (fixture_id, source, recorded_at, source_match_id, method, status,
             confirmed_at, evidence, reason)
        VALUES (?, 'srct', ?, ?, 'kickoff_exact', ?, ?, 'names', ?)
        """,
        (fid, recorded_at, sid, status, confirmed_at, reason),
    )
    conn.commit()


def _seed_facts(conn: sqlite3.Connection, fid: int, home: int, at: str) -> None:
    """旧链有效窗内各消费读口落下的事实（每口一条）。"""
    team_align.record_srct_aliases(conn, [(home, "源T旧主队名")])
    forecast.insert_forecast(
        conn,
        fixture_id=fid,
        track="ml",
        model_version="m-in",
        content_hash="c" * 64,
        payload={"had_probs": {"h": 0.4, "d": 0.3, "a": 0.3}},
        issued_at=at,
    )
    # 窗外的预测（确认之前发的）不该被列
    forecast.insert_forecast(
        conn,
        fixture_id=fid,
        track="ml",
        model_version="m-out",
        content_hash="d" * 64,
        payload={"had_probs": {"h": 0.5, "d": 0.25, "a": 0.25}},
        issued_at="2026-10-15T00:00:00+00:00",
    )
    results.upsert_draw_result(
        conn,
        DrawResultInput(
            fixture_id=fid, home_goals=2, away_goals=1, source="srct", published_at=at
        ),
    )
    conn.execute(
        "UPDATE draw_results SET first_seen_at = ?, created_at = ?"
        " WHERE fixture_id = ?",
        (at, at, fid),
    )
    conn.execute(
        """
        INSERT INTO market_baseline_snapshots
            (business_date, fixture_id, anchor_label, cutoff_at, source, market,
             prices, observed_at, sale_state, created_at, evidence)
        VALUES ('2026-11-28', ?, '16:30', ?, 'eu_consensus', 'had', '{}', NULL,
                NULL, ?, ?)
        """,
        (
            fid,
            at,
            at,
            json.dumps(
                {"schema": 1, "sid": OLD_SID, "books": {"b": [1, 2, 3, "x", "y"]}}
            ),
        ),
    )
    conn.execute(
        """
        INSERT INTO frozen_decisions
            (business_date, fixture_id, selection_code, decision, reason_code,
             rule_version, as_of)
        VALUES ('2026-11-28', ?, 'h', 'not', 'x', 'v1', ?)
        """,
        (fid, at),
    )
    conn.execute(
        "INSERT INTO bets (mode, market_kind, stake_cents, created_at)"
        " VALUES ('paper', 'fixed', 100, ?)",
        (at,),
    )
    conn.execute(
        """
        INSERT INTO bet_legs
            (bet_id, fixture_id, market_code, selection_code, locked_odds)
        VALUES (last_insert_rowid(), ?, 'had', 'h', 2.0)
        """,
        (fid,),
    )
    conn.execute(
        """
        INSERT INTO price_deviation_ledger
            (fixture_id, market_code, selection_code, jc_odds, observed_at, snapshot_id,
             p_sharp_h, created_at)
        VALUES (?, 'had', 'h', 2.0, ?, 1, 0.5, ?)
        """,
        (fid, at, at),
    )
    conn.commit()


def _seed_fold(research_path: Path, store: CorpusStore, sid: str) -> dict[str, Any]:
    """研究库里一折成员含 ``sid`` 的训练折（成员清单 sidecar 按生产形状落盘）。"""
    payload = (
        json.dumps(
            {"schema": 1}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        + "\n"
        + json.dumps(
            ["2016-08-06", "甲", "乙", 1, 0, sid],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    rel = f"reports/backtest-folds/members/{digest[:2]}/{digest}.jsonl.gz"
    path = store.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(payload, mtime=0))
    research = db.connect(research_path)
    try:
        research.execute(
            "INSERT INTO backtest_runs (label, params, status, created_at)"
            " VALUES ('synthetic', '{}', 'done', ?)",
            (T_IN_WINDOW,),
        )
        run_id = int(
            research.execute("SELECT max(id) FROM backtest_runs").fetchone()[0]
        )
        research.execute(
            """
            INSERT INTO backtest_folds
                (run_id, competition, week_key, status, cutoff, n_train,
                 feature_version, label_version, input_versions, members_sha256,
                 members_ref, reason, created_at)
            VALUES (?, 'E0', '2016-W31', 'fit', '2016-08-05', 1, 'f', '{}', '{}', ?, ?,
                    NULL, ?)
            """,
            (run_id, digest, rel, T_IN_WINDOW),
        )
        research.commit()
        return {"run_id": run_id, "members_ref": rel}
    finally:
        research.close()


def test_demoted_chain_lists_every_fact_in_the_old_version_window(
    tmp_path: Path,
) -> None:
    """确认 → 各读口落事实 → 降级：逐条列全，每条带五要素；窗外的、别的链的不列。"""
    with _env(tmp_path) as (conn, settings, store):
        fid, home, _away = _fixture(conn)
        mapping.link_fixture_sid(conn, fid, OLD_SID, method="manual", now=T_CONFIRMED)
        conn.commit()
        _seed_facts(conn, fid, home, T_IN_WINDOW)
        fold = _seed_fold(settings.research_db_path, store, OLD_SID)
        # 另一场（与旧链无关）的折成员：不列
        _seed_fold(settings.research_db_path, store, "880008")
        _version_event(
            conn,
            fid,
            recorded_at=T_ENDED,
            sid=OLD_SID,
            status="linked",
            confirmed_at=None,
            reason="demoted_candidate",
        )
        # 另一场链的终点：不在这个 sid 名下
        other, _, _ = _fixture(conn, official_id=None, day="2026-11-29")
        mapping.link_fixture_sid(
            conn, other, "880009", method="manual", now=T_CONFIRMED
        )
        _version_event(
            conn,
            other,
            recorded_at=T_ENDED,
            sid=None,
            status="unlinked",
            confirmed_at=None,
            reason="withdrawn",
        )
        conn.commit()

        report = tasks.identity_impact(sid=OLD_SID, settings=settings)
        by_official = tasks.identity_impact(official_id=OFFICIAL_ID, settings=settings)

    assert report["chains"] == 1
    assert report["by_kind"] == {"demoted": 1}
    (chain,) = report["impacts"]
    assert (chain["fixture_id"], chain["old_sid"], chain["new_sid"]) == (
        fid,
        OLD_SID,
        None,
    )
    assert (chain["confirmed_at"], chain["ended_at"], chain["reason"]) == (
        T_CONFIRMED,
        T_ENDED,
        "demoted_candidate",
    )
    assert report["by_port"] == {
        "team_aliases": 1,
        "price_deviation_ledger": 1,
        "draw_results": 1,
        "market_baseline_snapshots": 1,
        "forecasts": 1,
        "frozen_decisions": 1,
        "bets": 1,
        "backtest_folds": 1,
    }
    assert report["degraded"] == []
    facts = {fact["port"]: fact for fact in chain["facts"]}
    assert set(facts) == set(report["by_port"])
    for fact in chain["facts"]:
        assert set(fact) >= {
            "port",
            "key",
            "produced_at",
            "identity_version",
            "disposition",
        }
        assert fact["produced_at"] in (None, T_IN_WINDOW)  # 别名表无时间列
    assert facts["team_aliases"]["alias"] == "源T旧主队名"
    assert facts["team_aliases"]["disposition"] == "人裁"
    assert facts["draw_results"]["identity_version"] == "none"
    assert facts["draw_results"]["disposition"] == "人裁"
    assert facts["market_baseline_snapshots"]["identity_version"] == "recorded"
    assert facts["market_baseline_snapshots"]["disposition"] == "沿用更正"
    assert facts["forecasts"]["disposition"] == "排除"
    assert facts["forecasts"]["key"].startswith("forecasts.id=")
    assert facts["frozen_decisions"]["disposition"] == "沿用更正"
    assert facts["bets"]["disposition"] == "人裁"
    assert facts["backtest_folds"]["key"] == f"run={fold['run_id']}/E0/2016-W31"
    assert facts["backtest_folds"]["disposition"] == "排除"
    assert report["by_disposition"] == {"人裁": 4, "排除": 2, "沿用更正": 2}
    # 官方 ID 定位到同一场、同一份清单
    assert by_official["fixture_id"] == fid
    assert by_official["by_port"] == report["by_port"]
    assert chain["counts"] == report["by_port"]


def test_version_ends_distinguish_withdrawn_repointed_and_window(
    tmp_path: Path,
) -> None:
    """终点三态分得清；不带 sid 的时间窗列窗内全部终点（半开区间）。"""
    with _env(tmp_path) as (conn, settings, _store):
        first, _, _ = _fixture(conn)
        second, _, _ = _fixture(conn, official_id=None, day="2026-11-29")
        mapping.link_fixture_sid(conn, first, OLD_SID, method="manual", now=T_CONFIRMED)
        mapping.link_fixture_sid(
            conn, second, OLD_SID, method="manual", now=T_CONFIRMED
        )
        # first：改指到 NEW_SID（确认仍在）；second：撤回
        mapping.link_fixture_sid(conn, first, NEW_SID, method="manual", now=T_ENDED)
        _version_event(
            conn,
            second,
            recorded_at=T_ENDED,
            sid=None,
            status="unlinked",
            confirmed_at=None,
            reason="withdrawn",
        )
        conn.commit()
        by_sid = mapping.link_version_ends(conn, source_match_id=OLD_SID)
        window = tasks.identity_impact(
            recorded_from="2026-12-01T00:00:00+00:00",
            recorded_to="2026-12-10T00:00:00+00:00",
            settings=settings,
        )
        after = tasks.identity_impact(
            recorded_from="2026-12-05T00:00:01+00:00",
            settings=settings,
        )
        outside = tasks.identity_impact(
            recorded_from="2026-11-01T00:00:00+00:00",
            recorded_to=T_ENDED,
            settings=settings,
        )
    assert [(e.fixture_id, e.old_sid, e.kind, e.new_sid, e.reason) for e in by_sid] == [
        (first, OLD_SID, "repointed", NEW_SID, "relinked"),
        (second, OLD_SID, "withdrawn", None, "withdrawn"),
    ]
    assert (window["chains"], window["by_kind"]) == (
        2,
        {"repointed": 1, "withdrawn": 1},
    )
    assert {item["old_sid"] for item in window["impacts"]} == {OLD_SID}
    # to 是开区间：终点恰在 T_ENDED 的不入 [.., T_ENDED)；from 之后才到的不入
    assert (outside["chains"], after["chains"]) == (0, 0)
    # 只看一场：另一场的终点不进清单


def test_single_fixture_scope(tmp_path: Path) -> None:
    """``fixture_id`` 只看那一场的终点。"""
    with _env(tmp_path) as (conn, settings, _store):
        first, _, _ = _fixture(conn)
        second, _, _ = _fixture(conn, official_id=None, day="2026-11-29")
        for fid in (first, second):
            mapping.link_fixture_sid(
                conn, fid, OLD_SID, method="manual", now=T_CONFIRMED
            )
            _version_event(
                conn,
                fid,
                recorded_at=T_ENDED,
                sid=None,
                status="unlinked",
                confirmed_at=None,
                reason="withdrawn",
            )
        conn.commit()
        report = tasks.identity_impact(fixture_id=second, settings=settings)
    assert [(i["fixture_id"], i["kind"]) for i in report["impacts"]] == [
        (second, "withdrawn")
    ]


def test_window_without_sid_also_covers_repointed_targets(tmp_path: Path) -> None:
    """改指后新版本的后续终点（旧 sid 是 NEW_SID）也在时间窗清单里。"""
    with _env(tmp_path) as (conn, settings, _store):
        fid, _, _ = _fixture(conn)
        mapping.link_fixture_sid(conn, fid, OLD_SID, method="manual", now=T_CONFIRMED)
        mapping.link_fixture_sid(conn, fid, NEW_SID, method="manual", now=T_CONFIRMED)
        _version_event(
            conn,
            fid,
            recorded_at=T_ENDED,
            sid=NEW_SID,
            status="linked",
            confirmed_at=None,
            reason="demoted_candidate",
        )
        conn.commit()
        window = tasks.identity_impact(
            recorded_from="2026-12-01T00:00:00+00:00", settings=settings
        )
        only_old = tasks.identity_impact(sid=OLD_SID, settings=settings)
    assert [(i["old_sid"], i["kind"]) for i in window["impacts"]] == [
        (NEW_SID, "demoted")
    ]
    # 按 sid：旧 sid 的终点是那次改指本身（新版本后来的终点不算在它名下）
    assert [(i["old_sid"], i["kind"], i["new_sid"]) for i in only_old["impacts"]] == [
        (OLD_SID, "repointed", NEW_SID)
    ]


def test_missing_research_tables_are_named_not_fatal(tmp_path: Path) -> None:
    """研究库没有折表（空库）：训练折那一路具名进 degraded，其余读口照常列。"""
    with _env(tmp_path) as (conn, base, _store):
        sqlite3.connect(tmp_path / "empty-research.db").close()  # 空库：一张表都没有
        settings = base.model_copy(
            update={"research_db_path": tmp_path / "empty-research.db"}
        )
        fid, home, _away = _fixture(conn)
        mapping.link_fixture_sid(conn, fid, OLD_SID, method="manual", now=T_CONFIRMED)
        _seed_facts(conn, fid, home, T_IN_WINDOW)
        _version_event(
            conn,
            fid,
            recorded_at=T_ENDED,
            sid=OLD_SID,
            status="linked",
            confirmed_at=None,
            reason="demoted_candidate",
        )
        conn.commit()
        report = tasks.identity_impact(sid=OLD_SID, settings=settings)
    assert "backtest_folds" not in report["by_port"]
    assert len(report["degraded"]) == 1
    assert report["degraded"][0].startswith("backtest_folds: ")
    assert "backtest_folds" in report["degraded"][0]
    assert report["by_port"]["draw_results"] == 1


def test_same_sid_reconfirmation_is_not_a_version_end(tmp_path: Path) -> None:
    """同一个 sid 只是确认时刻刷新：链还是那条链，不算终点（生产里这是大头）。"""
    with _env(tmp_path) as (conn, _settings, _store):
        fid, _, _ = _fixture(conn)
        mapping.link_fixture_sid(conn, fid, OLD_SID, method="manual", now=T_CONFIRMED)
        _version_event(
            conn,
            fid,
            recorded_at=T_IN_WINDOW,
            sid=OLD_SID,
            status="linked",
            confirmed_at="2026-11-20T00:00:00+00:00",
            reason="confirmed",
        )
        conn.commit()
        assert mapping.link_version_ends(conn) == []
        # 之后的撤回仍是终点，且窗口从最初的确认时刻起算
        _version_event(
            conn,
            fid,
            recorded_at=T_ENDED,
            sid=None,
            status="unlinked",
            confirmed_at=None,
            reason="withdrawn",
        )
        conn.commit()
    with db.connect(Path(tmp_path) / "run.db") as conn:
        (end,) = mapping.link_version_ends(conn)
    assert (end.old_sid, end.kind, end.confirmed_at, end.ended_at) == (
        OLD_SID,
        "withdrawn",
        T_CONFIRMED,
        T_ENDED,
    )


def test_official_id_without_fixture_is_rejected(tmp_path: Path) -> None:
    with _env(tmp_path) as (_conn, settings, _store):
        with pytest.raises(ValueError, match="没有对应的竞彩场次"):
            tasks.identity_impact(official_id="nope", settings=settings)
