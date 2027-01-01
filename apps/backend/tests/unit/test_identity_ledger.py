"""身份日账与结案窗（srct-identity-followup 批 3）：报告不能误绿。"""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import duckdb
import pytest

from goalx_backend import schedules, tasks
from goalx_backend.betting.bets import BetDraft, create_bet_with_legs
from goalx_backend.config import Settings
from goalx_backend.data import cutover_recompute as cr
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import identity_ledger, jc_srct_identity, mapping, publications
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import connect, connect_research, migrate
from goalx_backend.models import (
    PRICE_SOURCE_SYSTEM_PAPER,
    BetMode,
    DrawResultInput,
    LegInput,
    MatchCodeInput,
    ObservationInput,
    SaleStatusInput,
    SnapshotInput,
    Tier,
)

NOW = datetime(2026, 11, 26, 0, 50, tzinfo=UTC)  # 北京 11-26 08:50：出 11-25 的账
DAY = "2026-11-25"  # 周三
START, END = identity_ledger.day_bounds_utc(DAY)
SILVER_CRON = "40 3 * * 2"
IN_WINDOW = "2026-11-25T02:00:00+00:00"


def _write_ledger(store_root: Path, day: str, payload: dict[str, Any]) -> None:
    path = identity_ledger.batch5_observe_path(store_root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _green_ledger(day: str, **overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": identity_ledger.LEDGER_VERSION,
        "business_date": day,
        "complete": True,
        "errors": [],
        "gates": dict.fromkeys(identity_ledger.REQUIRED_GATES, 0),
        **overrides,
    }


def _bronze(
    first_seen: dict[str, str],
    changes: dict[str, str],
    by_play: dict[str, set[str]],
) -> identity_ledger.BronzeIdSets:
    return {
        "ids": set(first_seen),
        "skipped": set(),
        "first_seen": first_seen,
        "last_change": changes,
        "by_play": by_play,
    }


def _facts(**overrides: Any) -> identity_ledger.LedgerFacts:
    facts: identity_ledger.LedgerFacts = {
        "untrusted": [],
        "odds_api": {"http_attempts": 0, "failed_requests": 0},
        "unaccounted": 0,
        "runs": {"runs": [], "missed": []},
    }
    cast("dict[str, Any]", facts).update(overrides)
    return facts


def test_closed_day_is_the_finished_beijing_day() -> None:
    """封账日=北京昨日；窗口为该自然日的 UTC 左闭右开界。"""
    assert identity_ledger.previous_day(NOW) == DAY
    assert (START, END) == (
        "2026-11-24T16:00:00+00:00",
        "2026-11-25T16:00:00+00:00",
    )
    # 跨午夜：UTC 11-25 17:00 = 北京 11-26 01:00——封账日按北京日历推进
    late_night = datetime(2026, 11, 25, 17, 0, tzinfo=UTC)
    assert identity_ledger.previous_day(late_night) == "2026-11-25"


def test_next_cron_after_handles_hour_lists_and_weekdays() -> None:
    """下一可运行时点：小时列表、周定拍（cron 周二）；不支持的形态返回 None。"""
    thursday = NOW  # 北京周四 08:50
    assert identity_ledger.next_cron_after("15 8,13 * * *", thursday) == (
        "2026-11-26T05:15:00+00:00"  # 当天北京 13:15
    )
    assert identity_ledger.next_cron_after(SILVER_CRON, thursday) == (
        "2026-11-30T19:40:00+00:00"  # 下周二 03:40 北京 = UTC 周一 19:40
    )
    assert identity_ledger.next_cron_after("*/30 0-5,18-23 * * *", thursday) is None
    assert identity_ledger.cron_matches_weekday(SILVER_CRON, "2026-11-24")  # 周二
    assert not identity_ledger.cron_matches_weekday(SILVER_CRON, DAY)
    assert identity_ledger.cron_matches_weekday("0 1 * * *", DAY)


def test_same_count_different_ids_is_a_gap() -> None:
    """反例①：面表总数与 Bronze 对平但成员不同——按集合核对必须显形。"""
    seen = "2026-11-01T00:00:00+00:00"
    bronze = _bronze(
        dict.fromkeys("abcd", seen), dict.fromkeys("abcd", "2026-11-01"), {}
    )
    face = {"a", "b", "c", "ghost"}  # 同为 4 个：d 漏掉、ghost 多出
    ids = identity_ledger.ledger_ids(bronze, face, DAY, START, END)
    assert (ids["bronze"], ids["face"]) == (4, 4)  # 旧口径：4−4=0 判绿
    assert ids["missing_in_face"] == ["d"]
    assert ids["extra_in_face"] == ["ghost"]
    assert identity_ledger.ledger_gates(_facts(), ids)["new_id_disposal_gap"] == 2


def test_failed_http_requests_without_quotes_count_as_attempts() -> None:
    """反例②：只有失败的 Odds API 请求、零报价——HTTP 尝试数仍 >0。"""
    conn = connect(":memory:")
    migrate(conn)
    conn.execute(
        "INSERT INTO cost_ledger (occurred_at, category, units, amount_cents, note)"
        " VALUES (?, 'odds_api_credit', 1, 0, 'sport=x'),"
        " ('2026-11-25T02:00:05+00:00', 'odds_api_credit', -1, 0, 'refund: sport=x')",
        (IN_WINDOW,),
    )
    conn.commit()
    assert conn.execute("SELECT count(*) FROM quote_observations").fetchone()[0] == 0
    odds = publications.odds_api_attempts(conn, START, END)
    assert (odds["http_attempts"], odds["failed_requests"]) == (1, 1)
    gates = identity_ledger.ledger_gates(_facts(odds_api=odds), None)
    assert gates["odds_api_http_attempts"] == 1
    conn.close()


def test_raw_artifacts_without_reservation_are_undeclared_outbound(
    tmp_path: Path,
) -> None:
    """反例②b：零 HTTP 预留但语料树有新 Odds API 工件=未声明外呼（两口径取大）。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    for key in ("k1", "k2"):
        store.ingest_raw("odds_api", "h2h", key, b"body")
    checkpoint = sqlite3.connect(store.checkpoint_path)  # 落库时刻钉进封账窗
    try:
        checkpoint.execute("UPDATE raw_artifacts SET fetched_at = ?", (IN_WINDOW,))
        checkpoint.commit()
    finally:
        checkpoint.close()
    zero_http = publications.odds_api_attempts(conn, START, END, store=store)
    assert zero_http == {
        "http_attempts": 0,
        "failed_requests": 0,
        "raw_artifacts_in_window": 2,
        "outbound": 2,
    }
    assert (
        identity_ledger.ledger_gates(_facts(odds_api=zero_http), None)[
            "odds_api_http_attempts"
        ]
        == 2
    )
    quiet = publications.odds_api_attempts(
        conn, "2026-11-20T16:00:00+00:00", "2026-11-21T16:00:00+00:00", store=store
    )
    assert quiet["outbound"] == 0  # 两口径同为 0 才算零请求日
    conn.close()
    store.close()


def test_missing_fields_and_missed_runs_cannot_pass() -> None:
    """反例③⑤：缺字段日报、证据缺失均不计通过；缺证据的门计 1 不默认 0。"""
    partial: dict[str, Any] = {
        "schema_version": identity_ledger.LEDGER_VERSION,
        "complete": True,
        "gates": dict.fromkeys(("new_id_disposal_gap", "odds_api_http_attempts"), 0),
    }
    assert "缺日门:" in identity_ledger.ledger_problems(partial)[0]
    incomplete: dict[str, Any] = {
        "schema_version": identity_ledger.LEDGER_VERSION,
        "complete": False,
        "errors": ["bronze: OperationalError: locked"],
        "gates": dict.fromkeys(identity_ledger.REQUIRED_GATES, 0),
    }
    problems = identity_ledger.ledger_problems(incomplete)
    assert any("日报不完整" in p for p in problems)
    assert any("bronze: OperationalError" in p for p in problems)
    assert identity_ledger.ledger_problems(None)  # 证据件缺席
    unread: identity_ledger.LedgerFacts = {}  # 各步都没读出
    assert identity_ledger.ledger_gates(unread, None) == dict.fromkeys(
        identity_ledger.REQUIRED_GATES, 1
    )


def test_lifecycle_ignores_a_result_finalized_after_the_ledger_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """quant-data-repair 票 06（复审 Spec P1）：封账之后才入库的赛果不属于那一天——
    重跑旧日报不得读未来；晚到的那日记它走完。"""
    late = "2026-11-28T08:53:10+00:00"  # 11-25 的账三天后才入库
    monkeypatch.setattr("goalx_backend.data.results.utc_now_iso", lambda: late)
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    try:
        fid = _seed_new_sale(store, conn, jc_id="7")
        _finalize(conn, fid)
        (old_day,) = [
            row
            for row in tasks._lifecycle_rows(conn, store, END)
            if row["jc_match_id"] == "7"
        ]
        assert old_day["steps"]["finalized_at"] is None
        assert old_day["result_source"] is None  # 封账后的赛果来源同样不透出
        assert old_day["complete"] is False
        (later,) = [
            row
            for row in tasks._lifecycle_rows(conn, store, "2026-11-29T16:00:00+00:00")
            if row["jc_match_id"] == "7"
        ]
        assert later["steps"]["finalized_at"] == late
        assert later["result_source"] == "sporttery.cn"
        assert later["complete"] is True
    finally:
        conn.close()
        store.close()


def test_runs_of_day_judges_by_outcome_not_mere_evidence() -> None:
    """quant-data-repair 票 06（复审 Spec P1）：窗内只有让位/失败的尝试不算跑过；
    早拍让位/失败而后拍建成=可核恢复；不读结果的定拍仍只看有没有证据。"""
    ran_at = "2026-11-25T10:15:00+00:00"  # 北京 18:15（窗内，仅作证据时刻）
    runs = identity_ledger.runs_of_day(
        evidence={
            "srct-night": ran_at,  # 夜班摘要：没有发布账，只看证据
            "srct-remat": ran_at,
            "identity-reconcile": ran_at,
            "gold-rebuild": ran_at,
            "draw-results-sync": ran_at,
        },
        day=DAY,
        start=START,
        end=END,
        attempts={
            "srct-remat": [("2026-11-25T00:11:00+00:00", "built")],
            "identity-reconcile": [
                ("2026-11-25T00:15:00+00:00", "failed"),
                ("2026-11-25T05:16:00+00:00", "deferred"),
                ("2026-11-25T05:18:00+00:00", "built"),
            ],
            "gold-rebuild": [("2026-11-25T00:45:00+00:00", "deferred")],
            "jc-silver-rebuild": [("2026-11-25T03:40:00+00:00", "failed")],
        },
    )
    rows = {row["task"]: row for row in runs["runs"]}
    assert (rows["srct-remat"]["outcome"], rows["srct-remat"]["succeeded"]) == (
        "success",
        True,
    )
    reconcile = rows["identity-reconcile"]
    assert (reconcile["ran"], reconcile["outcome"], reconcile["succeeded"]) == (
        True,
        "recovered",
        True,
    )
    assert [a["status"] for a in reconcile["attempts"]] == [
        "failed",
        "deferred",
        "built",
    ]
    gold = rows["gold-rebuild"]
    assert (gold["ran"], gold["outcome"], gold["succeeded"]) == (
        True,  # 有证据≠跑过
        "deferred",
        False,
    )
    assert (rows["srct-night"]["outcome"], rows["srct-night"]["succeeded"]) == (
        "ran",
        True,
    )
    assert runs["missed"] == ["gold-rebuild"]  # 周三不核 jc-silver-rebuild
    nothing = identity_ledger.runs_of_day(
        evidence={},
        day=DAY,
        start=START,
        end=END,
        attempts={"gold-rebuild": []},
    )
    assert "gold-rebuild" in nothing["missed"]


def test_runs_of_day_requires_the_last_planned_tick() -> None:
    """identity-reconcile 保留 13:15 午间单拍（早间已并入 08:05 morning-materialize）：
    早间跑完而 13:15 末拍没跑/只让位=不绿；末拍建成才算跑过；更晚补跑算可核恢复。"""
    early, final = "2026-11-25T00:18:00+00:00", "2026-11-25T05:18:00+00:00"
    deferred_late = "2026-11-25T05:20:00+00:00"

    def reconcile(history: list[tuple[str, str]]) -> dict[str, Any]:
        runs = identity_ledger.runs_of_day(
            evidence={},
            day=DAY,
            start=START,
            end=END,
            attempts={"identity-reconcile": history},
        )
        (row,) = [row for row in runs["runs"] if row["task"] == "identity-reconcile"]
        assert row["required"] is True
        return row

    only_early = reconcile([(early, "built")])
    assert (only_early["outcome"], only_early["succeeded"]) == ("missed", False)
    assert [t["outcome"] for t in only_early["ticks"]] == ["missed"]
    let_go = reconcile([(early, "built"), (deferred_late, "deferred")])
    assert (let_go["outcome"], let_go["succeeded"]) == ("deferred", False)
    both = reconcile([(early, "built"), (final, "built")])
    assert (both["outcome"], both["succeeded"]) == ("success", True)
    # 末拍让位后当天更晚手工补跑建成：算补上（可核恢复）
    made_up = reconcile(
        [
            (early, "built"),
            (deferred_late, "deferred"),
            ("2026-11-25T09:00:00+00:00", "built"),
        ]
    )
    assert (made_up["outcome"], made_up["succeeded"]) == ("recovered", True)


def test_runs_of_day_names_missed_beats() -> None:
    """反例⑤：无任何运行证据=关键定拍逐个具名；周定拍只在其星期几要求；
    封账后的证据不算当日运行；必核清单与 serve 实际装配逐项相等。"""
    runs = identity_ledger.runs_of_day(evidence={}, day=DAY, start=START, end=END)
    assert runs["missed"] == [
        "srct-night",
        "srct-remat",
        "identity-reconcile",
        "gold-rebuild",
        "draw-results-sync",
    ]
    assert all(row["ran"] is False for row in runs["runs"])
    tuesday_start, tuesday_end = identity_ledger.day_bounds_utc("2026-11-24")
    tuesday = identity_ledger.runs_of_day(
        evidence={}, day="2026-11-24", start=tuesday_start, end=tuesday_end
    )
    assert "jc-silver-rebuild" in tuesday["missed"]  # 周二必核
    # D+1 早上的那一拍（UTC 11-26 00:10 = 北京 08:10）不在 11-25 的窗口内
    late = identity_ledger.runs_of_day(
        evidence={"srct-remat": "2026-11-26T00:10:00+00:00"},
        day=DAY,
        start=START,
        end=END,
    )
    assert "srct-remat" in late["missed"]
    deployed = {name: dep.cron for name, dep in schedules.build_deployments().items()}
    assert dict(identity_ledger.REQUIRED_RUNS) == {
        name: deployed[name] for name, _cron in identity_ledger.REQUIRED_RUNS
    }


def test_zero_new_day_is_green_only_with_reads_and_late_arrival_named() -> None:
    """反例④：零新增的成功执行有独立输入计数才绿；跨午夜迟到按事件日复核。"""
    old = "2026-11-01T00:00:00+00:00"
    fresh = "2026-11-25T01:00:00+00:00"
    bronze = _bronze(
        {"a": old, "b": fresh},
        {"a": "2026-11-01", "b": "2026-11-24"},  # b：事件在 11-24、归档在 11-25
        {"had": {"a", "b"}},
    )
    ids = identity_ledger.ledger_ids(bronze, {"a", "b"}, DAY, START, END)
    assert ids["missing_in_face"] == []
    assert ids["extra_in_face"] == []
    assert [row["jc_match_id"] for row in ids["new_in_day"]] == ["b"]
    # 封账窗结束后才首见的 ID 属于次日的账：不算当日「面里缺」
    tomorrow = _bronze(
        {**bronze["first_seen"], "c": END},
        {**bronze["last_change"], "c": "2026-11-26"},
        {"had": {"a", "b", "c"}},
    )
    next_day = identity_ledger.ledger_ids(tomorrow, {"a", "b"}, DAY, START, END)
    assert next_day["missing_in_face"] == []
    assert [row["jc_match_id"] for row in next_day["new_in_day"]] == ["b"]
    assert ids["late_arrivals"] == [
        {"jc_match_id": "b", "first_seen_at": fresh, "event_day": "2026-11-24"}
    ]
    evidence = identity_ledger.ledger_evidence(
        _facts(bronze=bronze, face_ids={"a", "b"}, silver={"had": {"a", "b"}}),
        [],
        day=DAY,
        now=NOW,
        store_root=Path("/nonexistent"),
        pending_cron=SILVER_CRON,
    )
    assert evidence["complete"] is True
    assert all(value == 0 for value in evidence["gates"].values())
    assert identity_ledger.ledger_problems(evidence) == []
    # 待同步：bronze 有清单、silver 无事件 → 首见/原因/下一重试（周二 03:40 北京）
    with_gap = _bronze(
        {"a": old, "b": fresh},
        {"a": "2026-11-01", "b": "2026-11-24"},
        {"had": {"a", "b"}, "hhad": {"b"}},
    )
    pending = identity_ledger.ledger_pending_sync(
        with_gap, {"had": {"a", "b"}}, cron=SILVER_CRON, now=NOW
    )
    assert pending["hhad"]["ids"] == ["b"]
    assert pending["hhad"]["first_seen"] == {"b": fresh}
    assert pending["hhad"]["next_retry_at"] == "2026-11-30T19:40:00+00:00"


FOUND_AT = "2026-11-24T06:00:08+00:00"  # 开球前一天首见（提前开售）
KICKOFF = "2026-11-25T10:00:00+00:00"  # 北京 18:00 → 停售锚 = 开球前 1h
SALE_STOP = "2026-11-25T09:00:00+00:00"
QUOTE_AT = "2026-11-24T08:00:00+00:00"
CONFIRMED_AT = "2026-11-24T07:00:00+00:00"
AFTER_STOP = "2026-11-25T09:30:00+00:00"


def _seed_new_sale(
    store: CorpusStore,
    conn: sqlite3.Connection,
    *,
    jc_id: str,
    confirmed_at: str = CONFIRMED_AT,
    quote_at: str | None = QUOTE_AT,
    found_at: str | None = FOUND_AT,
) -> int:
    """提前一天开售的竞彩场：当期班首见 + 官方 MatchCode + 身份链 + 同锚报价。

    ``found_at=None``=不在当期班档案（无从归属首见）；``quote_at=None`=无报价。
    """
    competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        conn,
        competition,
        KICKOFF,
        fx_store.upsert_team(conn, f"主队{jc_id}"),
        fx_store.upsert_team(conn, f"客队{jc_id}"),
    )
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=DAY,
            code=f"周三00{jc_id}",
            source_match_id=jc_id,
        ),
    )
    if found_at is not None:
        store.upsert_jc_shift_match(
            {
                "match_id": jc_id,
                "league": "英超",
                "home": f"主队{jc_id}",
                "away": f"客队{jc_id}",
                "kickoff_utc": KICKOFF,
                "beats": 1,
                "last_seen_at": found_at,
                "finalized": 0,
                "code": f"周三00{jc_id}",
            }
        )
        checkpoint = sqlite3.connect(store.checkpoint_path)  # 首见=插入盖戳，改钉
        try:
            checkpoint.execute(
                "UPDATE jc_shift_matches SET first_seen_at = ? WHERE match_id = ?",
                (found_at, jc_id),
            )
            checkpoint.commit()
        finally:
            checkpoint.close()
    mapping.link_fixture_sid(
        conn, fid, f"sid-{jc_id}", method="primary_key", now=confirmed_at
    )
    if quote_at is not None:
        observation = fx_store.record_quote_observation(
            conn,
            ObservationInput(
                source="sporttery",
                observed_at=quote_at,
                parse_version="t",
                raw_sha256="sha",
            ),
        )
        fx_store.append_sale_status(
            conn,
            SaleStatusInput(
                fixture_id=fid,
                market_code="had",
                sale_state="on_sale",
                observed_at=quote_at,
                observation_id=observation,
            ),
        )
        for selection, odds in (("h", 2.1), ("d", 3.3), ("a", 3.5)):
            fx_store.insert_odds_snapshot(
                conn,
                SnapshotInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code=selection,
                    source="sporttery",
                    odds=odds,
                    captured_at=quote_at,
                    observed_at=quote_at,
                    observation_id=observation,
                ),
            )
    conn.commit()
    return fid


def _finalize(conn: sqlite3.Connection, fid: int) -> None:
    import_draw_results(
        conn,
        [
            DrawResultInput(
                fixture_id=fid, home_goals=1, away_goals=0, source="sporttery.cn"
            )
        ],
    )
    conn.commit()


#: 完场证据落在封账窗内（开球后、封账前）——四步各验时间窗，赛果写入时刻钉住
FINAL_AT = "2026-11-25T12:00:00+00:00"


def test_lifecycle_completes_only_with_all_four_steps_before_sale_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """生命周期正例：提前一天开售的场按首次发现归属、逐日续记；四步齐备 ∧
    首见与身份确认都不晚于停售锚=complete。身份晚于锚 / 首见晚于锚 / 只有
    锚后的价=续记但未走完；不在当期班档案=无从归属，不续记。"""
    monkeypatch.setattr("goalx_backend.data.results.utc_now_iso", lambda: FINAL_AT)
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    try:
        complete = _seed_new_sale(store, conn, jc_id="1")
        # 首见日的账：完场证据要到开球后才有 → 未走完
        (early,) = tasks._lifecycle_rows(conn, store, "2026-11-24T16:00:00+00:00")
        assert early["complete"] is False
        assert early["steps"]["finalized_at"] is None
        late_identity = _seed_new_sale(store, conn, jc_id="2", confirmed_at=AFTER_STOP)
        late_found = _seed_new_sale(store, conn, jc_id="3", found_at=AFTER_STOP)
        late_quote = _seed_new_sale(store, conn, jc_id="4", quote_at=AFTER_STOP)
        _seed_new_sale(store, conn, jc_id="5", found_at=None)  # 不在当期班档案
        for fid in (complete, late_identity, late_found, late_quote):
            _finalize(conn, fid)
        # 开球后的账（携带窗内续记）：四步齐备 ∧ 身份锚前确认
        rows = {
            row["jc_match_id"]: row for row in tasks._lifecycle_rows(conn, store, END)
        }
        assert sorted(rows) == ["1", "2", "3", "4"]  # 5 无从归属首见
        row = rows["1"]
        assert row["complete"] is True
        assert row["sale_stop"] == SALE_STOP
        steps = dict(row["steps"])
        assert steps.pop("finalized_at") is not None
        assert steps == {
            "found_at": FOUND_AT,
            "identity_confirmed_at": CONFIRMED_AT,
            "pre_anchor_quote_at": QUOTE_AT,
        }
        assert [rows[key]["complete"] for key in ("2", "3", "4")] == [
            False,
            False,
            False,
        ]
        assert rows["4"]["steps"]["pre_anchor_quote_at"] is None  # 锚后的价不算
        # 停售锚之后链被撤又重链（当前确认时刻被重置到锚后）：锚前已确认的事实
        # 由版本留痕复原——否则在售场的链一旦翻腾，生命周期就永远走不完
        shrink = duckdb.connect(":memory:")
        shrink.execute(
            "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
            " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
        )
        shrink.execute(
            "INSERT INTO fixture_universe VALUES"
            " ('x', '无关队', '另一队', '2026-01-01 00:00:00', 0, 0)"
        )
        mapping.sync_fixture_links(
            conn, shrink, live_rows=[], scan_all=True, now=AFTER_STOP
        )
        shrink.close()
        assert mapping.srct_identity(conn, complete).state == "unlinked"
        mapping.link_fixture_sid(
            conn,
            complete,
            "sid-1",
            method="primary_key",
            now="2026-11-26T06:00:00+00:00",
        )
        current = mapping.srct_identity(conn, complete)
        assert current.confirmed_at == "2026-11-26T06:00:00+00:00"  # 已在锚后
        (churned,) = [
            row
            for row in tasks._lifecycle_rows(conn, store, END)
            if row["jc_match_id"] == "1"
        ]
        assert churned["complete"] is True
        assert churned["steps"]["identity_confirmed_at"] == CONFIRMED_AT
    finally:
        conn.close()
        store.close()


def _write_recompute(root: Path, through_day: str, *, consistent: bool) -> None:
    path = identity_ledger.recompute_report_path(root, through_day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"through_day": through_day, "consistent": consistent}),
        encoding="utf-8",
    )


def _write_cutover(root: Path, day: str, **overrides: Any) -> None:
    """语料树里一份这一天的期末同输入复算报告（缺省对平）。"""
    payload: dict[str, Any] = {
        "schema_version": cr.REPORT_VERSION,
        "through_day": day,
        "status": cr.STATUS_MATCHED,
        "members_matched": True,
        "layers": {},
        "drifted_inputs": {},
        "degraded_inputs": [],
        "not_recomputed": [],
    }
    payload.update(overrides)
    path = identity_ledger.cutover_report_path(root, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_closure_window_restarts_on_non_green_day(tmp_path: Path) -> None:
    """七日窗：连续 7 绿日覆盖完整周末且有完整生命周期才 ready；非绿日重起。
    结案还要第三条前提——窗口末日的期末同输入复算对平。"""
    root = tmp_path / "corpus"
    lifecycle_row = {"fixture_id": 1, "jc_match_id": "9", "complete": True}
    for offset in range(9):  # 11-17(周二) … 11-25(周三)，含 11-21/22 周末
        day = f"2026-11-{17 + offset}"
        payload = _green_ledger(day)
        if day == "2026-11-23":
            payload["lifecycle"] = {"complete": [lifecycle_row]}
        _write_ledger(root, day, payload)
    assert identity_ledger.closure_window(root, DAY)["closure_ready"] is False
    # 没有期末复算=门不开；截至日早于窗口末日（没覆盖这个窗）同样不开
    _write_recompute(root, "2026-11-24", consistent=True)
    assert identity_ledger.closure_window(root, DAY)["closure_ready"] is False
    _write_recompute(root, DAY, consistent=True)
    # 身份面复算对平还不够：没有期末同输入复算报告=待复算，门不开
    waiting = identity_ledger.closure_window(root, DAY)
    assert waiting["closure_ready"] is False
    assert waiting["cutover_recompute"]["status"] == identity_ledger.RECOMPUTE_PENDING
    _write_cutover(root, DAY)
    ready = identity_ledger.closure_window(root, DAY)
    assert ready["cutover_recompute"]["status"] == cr.STATUS_MATCHED
    assert ready["consecutive_green"] == 9
    assert ready["weekend_covered"] is True
    assert ready["closure_ready"] is True
    assert [item["day"] for item in ready["lifecycles"]] == ["2026-11-23"]
    # 负例：11-23 漏跑一个关键定拍 → 连续窗自 11-24 重起（2 天），重起日具名
    broken = _green_ledger("2026-11-23")
    broken["gates"]["missed_required_runs"] = 1
    _write_ledger(root, "2026-11-23", broken)
    restarted = identity_ledger.closure_window(root, DAY)
    assert restarted["green_days"] == ["2026-11-25", "2026-11-24"]
    assert restarted["closure_ready"] is False
    assert restarted["restarts"] == [
        {"day": "2026-11-23", "reasons": ["missed_required_runs=1"]}
    ]
    # 截至 11-20：周二至周五 4 个绿日——不够 7 日、没覆盖周末、无完整生命周期；
    # 更晚的重起日（11-23）不在回扫范围内
    short = identity_ledger.closure_window(root, "2026-11-20")
    assert short["green_days"] == [
        "2026-11-20",
        "2026-11-19",
        "2026-11-18",
        "2026-11-17",
    ]
    assert short["weekend_covered"] is False
    assert short["lifecycles"] == []
    assert short["restarts"] == []
    assert short["closure_ready"] is False


def test_closure_gate_reads_the_cutover_report_of_the_last_day(tmp_path: Path) -> None:
    """第三条前提：期末同输入复算读窗口**末日**那一份。没有报告=待复算（不算
    关门失败：绿日与重起读数不受影响）；别的日子的报告不覆盖这个窗；未结案=
    不结案、阻断项逐层列出；对平才满足、门开。"""
    root = tmp_path / "corpus"
    lifecycle_row = {"fixture_id": 1, "jc_match_id": "9", "complete": True}
    for offset in range(7):  # 11-19(周四) … 11-25(周三)：7 绿日含周末
        day = f"2026-11-{19 + offset}"
        payload = _green_ledger(day)
        if day == DAY:
            payload["lifecycle"] = {"complete": [lifecycle_row]}
        _write_ledger(root, day, payload)
    _write_recompute(root, DAY, consistent=True)
    pending = identity_ledger.closure_window(root, DAY)
    assert (pending["consecutive_green"], pending["restarts"]) == (7, [])
    assert pending["cutover_recompute"] == {
        "through_day": DAY,
        "status": identity_ledger.RECOMPUTE_PENDING,
        "blockers": [],
        "reason": f"没有 {DAY} 的期末同输入复算报告（cutover-{DAY}.json）",
    }
    assert pending["closure_ready"] is False
    _write_cutover(root, "2026-11-24")  # 别的日子的报告不算
    assert identity_ledger.closure_window(root, DAY)["closure_ready"] is False
    _write_cutover(
        root,
        DAY,
        status=cr.STATUS_UNRESOLVED,
        members_matched=False,
        layers={
            "backtest_predictions": {"matched": 0, "mismatched": 0, "unresolvable": 5},
            "training": {"matched": 6, "mismatched": 0, "unresolvable": 0},
        },
        drifted_inputs={"backtest:gold": {"keys": 6, "sample": []}},
        not_recomputed=["funnel_valuation: 语料桥缺席"],
    )
    blocked = identity_ledger.closure_window(root, DAY)
    assert blocked["closure_ready"] is False
    assert blocked["cutover_recompute"] == {
        "through_day": DAY,
        "status": cr.STATUS_UNRESOLVED,
        "report_generated_at": None,
        "blockers": [
            "backtest_predictions: 不符 0、无法复算 5",
            "漂移输入 backtest:gold: 6 键",
            "未复算: funnel_valuation: 语料桥缺席",
        ],
        "reason": None,
    }
    _write_cutover(root, DAY)
    ready = identity_ledger.closure_window(root, DAY)
    assert ready["closure_ready"] is True
    assert ready["cutover_recompute"]["status"] == cr.STATUS_MATCHED


def test_cutover_gate_fails_closed_on_unreadable_or_foreign_reports(
    tmp_path: Path,
) -> None:
    """坏读=待复算并具名（不是关门失败）；截至日不对/状态不识=不结案。"""
    path = identity_ledger.cutover_report_path(tmp_path, DAY)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    report, why = identity_ledger.read_cutover_report(tmp_path, DAY)
    assert report is None
    assert "读不出" in why
    gate = identity_ledger.cutover_gate(report, day=DAY, unreadable=why)
    assert (gate["status"], gate["blockers"]) == (identity_ledger.RECOMPUTE_PENDING, [])
    assert "JSONDecodeError" in gate["reason"]
    foreign = identity_ledger.cutover_gate(
        {"through_day": "2026-11-24", "status": cr.STATUS_MATCHED}, day=DAY
    )
    assert (foreign["status"], foreign["blockers"]) == (
        cr.STATUS_UNRESOLVED,
        ["报告截至 2026-11-24，不是 " + DAY],
    )
    odd = identity_ledger.cutover_gate({"through_day": DAY, "status": "ok"}, day=DAY)
    assert (odd["status"], odd["blockers"]) == (
        cr.STATUS_UNRESOLVED,
        ["报告状态不识：'ok'"],
    )
    path.write_text("[1, 2]", encoding="utf-8")
    assert identity_ledger.read_cutover_report(tmp_path, DAY) == (
        None,
        "期末同输入复算报告不是 JSON 对象",
    )
    missing = identity_ledger.read_cutover_report(tmp_path / "elsewhere", DAY)
    assert missing == (None, f"没有 {DAY} 的期末同输入复算报告（cutover-{DAY}.json）")


def test_observation_window_starts_the_day_after_the_cutover_ledger(
    tmp_path: Path,
) -> None:
    """窗首日=首个当前版本日账业务日的次日（切换当日单列，规格 06）。旧版账
    不算切换；没有当前版本的日账=窗未起算；同目录的 recompute-/cutover- 报告
    不被当成日账。"""
    root = tmp_path / "corpus"
    assert identity_ledger.observation_window_start(root) is None
    _write_ledger(
        root, "2026-11-20", {**_green_ledger("2026-11-20"), "schema_version": 3}
    )
    _write_recompute(root, "2026-11-25", consistent=True)
    _write_cutover(root, "2026-11-25")
    assert identity_ledger.observation_window_start(root) is None
    _write_ledger(root, "2026-11-22", _green_ledger("2026-11-22"))
    _write_ledger(root, "2026-11-21", _green_ledger("2026-11-21"))
    assert identity_ledger.cutover_ledger_day(root) == "2026-11-21"
    assert identity_ledger.observation_window_start(root) == "2026-11-22"


def test_closure_window_counts_a_match_once_after_it_completes(tmp_path: Path) -> None:
    """携带窗去重：同一新售场连续多日续记，走完后只计一次（取最先标记的那天）。"""
    root = tmp_path / "corpus"
    row = {"jc_match_id": "2042996", "complete": True}
    for day, complete in (("2026-11-24", [row]), ("2026-11-25", [row])):
        _write_ledger(root, day, _green_ledger(day, lifecycle={"complete": complete}))
    window = identity_ledger.closure_window(root, DAY)
    assert [item["day"] for item in window["lifecycles"]] == ["2026-11-25"]
    assert len(window["lifecycles"]) == 1


def test_diff_ids_names_each_side() -> None:
    """期末逐 ID 对账：两侧并集，缺一侧也算差异，样本两侧并列，全量键在册。"""
    diff = identity_ledger.diff_ids(
        {"a": ("s1",), "b": ("s2",)}, {"a": ("s1",), "c": ("s9",)}
    )
    assert (diff["ids"], diff["equal"], diff["different"]) == (3, 1, 2)
    assert diff["different_keys"] == ["b", "c"]
    assert {sample["key"] for sample in diff["samples"]} == {"b", "c"}
    assert json.dumps(diff, ensure_ascii=False)  # 可落盘


def test_observe_run_writes_closed_day_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """端到端（隔离语料/库）：08:50 出昨日账；面里缺的 ID 逐个具名、晨检读红；
    语料桥读同一套路径（不落默认库）。"""
    from goalx_backend import morning_check as mc

    settings = _settings(tmp_path)
    readers: list[Settings | None] = []
    real_reader = tasks.corpus_duckdb.reader

    def spy_reader(passed: Settings | None = None) -> Any:
        readers.append(passed)
        return real_reader(passed)

    monkeypatch.setattr(tasks.corpus_duckdb, "reader", spy_reader)
    store = CorpusStore(settings.corpus_root)
    store.ensure_tree()
    store.append_bronze(
        jc.JC_PROVIDER,
        jc.SP_DATASET,
        [
            {
                "provider": jc.JC_PROVIDER,
                "dataset": jc.SP_DATASET,
                "sid": "2042996",
                "fetched_at": "2026-11-25T06:00:08+00:00",  # 封账日内首见
                "parser_version": jc.BRONZE_VERSION,
                "raw_sha": "",
                "payload": {  # 可入面的行：带球队 ID 与玩法日期
                    "oddsHistory": {
                        "homeTeamId": 71,
                        "awayTeamId": 72,
                        "hadList": [{"updateDate": "2026-11-24"}],
                    }
                },
            },
            {  # 无 oddsHistory 的合法空行：有处置账、无面行，不算缺口
                "provider": jc.JC_PROVIDER,
                "dataset": jc.SP_DATASET,
                "sid": "2040000",
                "fetched_at": "2026-11-01T00:00:00+00:00",
                "parser_version": jc.BRONZE_VERSION,
                "raw_sha": "",
                "payload": {},
            },
        ],
    )
    conn = connect(settings.db_path)
    migrate(conn)
    fid = _seed_new_sale(store, conn, jc_id="9", found_at=None, quote_at=None)

    def legacy_clv(computed_at: str) -> None:
        """一条以旧 Odds API 收盘档案为基准的 CLV 记录（历史备用，零 HTTP）。"""
        bet = create_bet_with_legs(
            conn,
            BetDraft(
                mode=BetMode.PAPER,
                stake=2.0,
                legs=[
                    LegInput(
                        fixture_id=fid,
                        market_code="had",
                        selection_code="h",
                        locked_odds=6.5,
                    )
                ],
            ),
            price_source=PRICE_SOURCE_SYSTEM_PAPER,
        )
        conn.execute(
            "INSERT INTO clv_records (bet_id, fixture_id, market_code,"
            " selection_code, taken_odds, close_prob, clv_prob, close_source,"
            " minutes_to_kickoff, computed_at, close_basis)"
            " VALUES (?, ?, 'had', 'h', 6.5, 0.15, 0.01,"
            " 'odds_api_closing', 60, ?, 'odds_api:pinnacle')",
            (bet, fid, computed_at),
        )

    legacy_clv(IN_WINDOW)
    legacy_clv("2026-11-24T15:59:00+00:00")  # 窗外的一条不计
    conn.commit()
    conn.close()
    rconn = connect_research(settings.research_db_path)  # 空身份面（未物化）
    rconn.close()
    evidence = tasks.identity_observe_run(settings=settings, now=NOW)
    assert evidence["business_date"] == DAY
    assert evidence["complete"] is False  # 语料桥缺席=缺证据，不计通过
    assert evidence["errors"] == [
        "silver: OSError: corpus.duckdb 缺席，silver 水位未知"
    ]
    assert readers == [settings]  # 语料桥与运行库同一套路径
    assert evidence["odds_api"]["legacy_archive_reads"] == 1  # 历史备用单列对账
    assert evidence["gates"]["odds_api_http_attempts"] == 0  # 零 HTTP=外呼门不红
    assert evidence["ids"]["bronze"] == 2
    assert evidence["ids"]["skipped"] == 1
    assert evidence["ids"]["missing_in_face"] == ["2042996"]  # 面里没有它
    assert evidence["ids"]["new_in_day"] == [
        {
            "jc_match_id": "2042996",
            "first_seen_at": "2026-11-25T06:00:08+00:00",
            "in_face": False,
        }
    ]
    assert evidence["ids"]["late_arrivals"] == [  # 事件在 11-24、归档在 11-25
        {
            "jc_match_id": "2042996",
            "first_seen_at": "2026-11-25T06:00:08+00:00",
            "event_day": "2026-11-24",
        }
    ]
    assert evidence["gates"]["new_id_disposal_gap"] == 1
    assert evidence["gates"]["missed_required_runs"] == 5
    assert identity_ledger.read_ledger(settings.corpus_root, DAY) is not None  # 落盘
    store = CorpusStore(settings.corpus_root)
    try:
        item = mc.check_identity_observe(store, now=NOW)
    finally:
        store.close()
    assert item.status == mc.FAIL
    assert "new_id_disposal_gap=1" in item.detail


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
    )


JC_ID, SID = "801001", "901001"
JC_KICKOFF_UTC = "2026-11-25T17:00:00+00:00"  # 北京 11-26 01:00
JC_KICKOFF_DAY = "2026-11-26"


JC_KICKOFF_NAIVE = f"{JC_KICKOFF_DAY} 01:00:00"  # 北京时间（universe 口径）


def _catalog_duck() -> duckdb.DuckDBPyConnection:
    """内存语料桥：day_catalog（研究面）+ fixture_universe（运行面）两张 universe。"""
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE day_catalog (sid VARCHAR, league VARCHAR, kickoff TIMESTAMP,"
        " home VARCHAR, away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,"
        " day VARCHAR)"
    )
    con.execute(
        "INSERT INTO day_catalog VALUES (?, '英超', ?, '甲队', '乙队', 2, 1, ?)",
        [SID, JC_KICKOFF_NAIVE, JC_KICKOFF_DAY],
    )
    con.execute(
        "CREATE TABLE fixture_universe (sid VARCHAR, home VARCHAR, away VARCHAR,"
        " kickoff TIMESTAMP, home_goals INTEGER, away_goals INTEGER)"
    )
    con.execute(
        "INSERT INTO fixture_universe VALUES (?, '甲队', '乙队', ?, 2, 1)",
        [SID, JC_KICKOFF_NAIVE],
    )
    return con


def _jc_payload() -> dict[str, Any]:
    """官方 SP Bronze 行：一场已结算的英超场（与目录行同日同对阵同比分）。"""
    return {
        "provider": jc.JC_PROVIDER,
        "dataset": jc.SP_DATASET,
        "sid": JC_ID,
        "fetched_at": IN_WINDOW,
        "parser_version": jc.BRONZE_VERSION,
        "raw_sha": "",
        "payload": {
            "isCancel": 0,
            "oddsHistory": {
                "matchId": int(JC_ID),
                "homeTeamAllName": "甲队",
                "homeTeamAbbName": "甲队",
                "awayTeamAllName": "乙队",
                "awayTeamAbbName": "乙队",
                "homeTeamId": 91,
                "awayTeamId": 92,
                "leagueAbbName": "英超",
                "leagueAllName": "英超",
                "leagueId": "1",
                "hadList": [{"updateDate": JC_KICKOFF_DAY, "updateTime": "12:00:00"}],
            },
            "matchResultList": [{"poolCode": "HAD", "code": "H", "combination": "3"}],
            "sectionsNo999": "2:1",
        },
    }


def _publish(settings: Settings) -> int:
    """生产形态：官方 Bronze + 已物化的研究身份面 + 已确认的运行面链。"""
    store = CorpusStore(settings.corpus_root)
    store.ensure_tree()
    store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, [_jc_payload()])
    rconn = connect_research(settings.research_db_path)
    conn = connect(settings.db_path)
    migrate(conn)
    duck = _catalog_duck()
    try:
        jc_srct_identity.materialize_jc_srct_catalog(
            rconn, store, duck, now=NOW.isoformat(), force=True
        )
        competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        fid = fx_store.upsert_fixture(
            conn,
            competition,
            JC_KICKOFF_UTC,
            fx_store.upsert_team(conn, "甲队"),
            fx_store.upsert_team(conn, "乙队"),
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date=DAY,
                code="周三001",
                source_match_id=JC_ID,
            ),
        )
        conn.commit()
        mapping.sync_fixture_links(
            conn, duck, live_rows=[], scan_all=True, now=NOW.isoformat()
        )
    finally:
        duck.close()
        rconn.close()
        conn.close()
        store.close()
    return fid


def _published(settings: Settings, fid: int) -> mapping.SrctIdentity:
    conn = connect(settings.db_path, readonly=True)
    try:
        return mapping.srct_identity(conn, fid)
    finally:
        conn.close()


def link_row(settings: Settings, fid: int) -> dict[str, Any]:
    conn = connect(settings.db_path, readonly=True)
    try:
        row = conn.execute(
            "SELECT * FROM source_match_links WHERE fixture_id = ?", (fid,)
        ).fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def test_recompute_audit_blocks_closure_until_production_is_healed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """期末隔离复算端到端：库快照上同输入全量重建，与生产逐 ID 对账（研究面 +
    运行面含确认时刻）。对平=结案门照常；生产被改坏的已确认链=不一致→门
    不开；--isolate 把该链降回候选；下一拍全量同步修正后对平、门重开。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: _catalog_duck()
    )
    fid = _publish(settings)
    published = _published(settings, fid)
    assert (published.sid, published.state, published.confirmed_at) == (
        SID,
        "confirmed",
        NOW.isoformat(),
    )
    for offset in range(7):  # 11-19(周四) … 11-25：7 绿日含周末 + 完整生命周期
        day = f"2026-11-{19 + offset}"
        _write_ledger(
            settings.corpus_root,
            day,
            _green_ledger(
                day, lifecycle={"complete": [{"jc_match_id": "9", "complete": True}]}
            ),
        )
    _write_cutover(settings.corpus_root, DAY)  # 第三条前提：期末同输入复算对平
    clean = tasks.identity_recompute_audit(settings=settings, now=NOW)
    assert (clean["consistent"], clean["isolated_fixture_ids"]) == (True, [])
    assert (
        clean["catalog"]["different"],
        clean["run_links_and_strategy_reads"]["different"],
    ) == (0, 0)
    assert clean["closure"]["closure_ready"] is True
    assert clean["closure"]["cutover_recompute"]["status"] == cr.STATUS_MATCHED
    assert identity_ledger.latest_recompute(settings.corpus_root)["consistent"] is True

    # 生产被改坏：已确认链指向另一场（库快照上的全量重建给出正确答案）
    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE source_match_links SET source_match_id = '9999999'"
        " WHERE fixture_id = ?",
        (fid,),
    )
    conn.commit()
    conn.close()
    drift = tasks.identity_recompute_audit(settings=settings, now=NOW)
    assert drift["consistent"] is False
    assert drift["isolated_fixture_ids"] == []  # 未显式要求隔离：只读
    links = drift["run_links_and_strategy_reads"]
    assert links["different_keys"] == [str(fid)]
    (sample,) = links["samples"]
    assert sample["published"] == ["9999999", "confirmed", NOW.isoformat()]
    assert sample["recomputed"][:2] == [SID, "confirmed"]
    assert drift["closure"]["closure_ready"] is False  # 会传播的错误未隔离
    assert identity_ledger.closure_window(settings.corpus_root, DAY)["recompute"] == {
        "through_day": DAY,
        "consistent": False,
    }

    # 显式隔离：该链降回候选（行保留可追溯）→ 严格读口即刻取不到
    isolated = tasks.identity_recompute_audit(settings=settings, now=NOW, isolate=True)
    assert isolated["isolated_fixture_ids"] == [fid]
    demoted = _published(settings, fid)
    assert (demoted.state, demoted.sid, demoted.confirmed_at) == (
        "candidate",
        None,  # 候选不供 sid：严格读口取不到
        None,
    )
    assert link_row(settings, fid)["source_match_id"] == "9999999"  # 行保留可追溯

    # 下一拍全量同步按当前证据重解析 → 正确场次重新确认；再复算对平、门重开
    conn = connect(settings.db_path)
    duck = _catalog_duck()
    try:
        mapping.sync_fixture_links(
            conn, duck, live_rows=[], scan_all=True, now="2026-11-26T05:00:00+00:00"
        )
    finally:
        duck.close()
        conn.close()
    healed_link = _published(settings, fid)
    assert (healed_link.sid, healed_link.state) == (SID, "confirmed")
    healed = tasks.identity_recompute_audit(settings=settings, now=NOW)
    assert (healed["consistent"], healed["closure"]["closure_ready"]) == (True, True)


def _clv_record(conn: sqlite3.Connection, fid: int, computed_at: str) -> None:
    """一条以源T 为收盘基准的 CLV 记录（严格消费的留痕）。"""
    bet = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=2.0,
            legs=[
                LegInput(
                    fixture_id=fid,
                    market_code="had",
                    selection_code="h",
                    locked_odds=6.5,
                )
            ],
        ),
        price_source=PRICE_SOURCE_SYSTEM_PAPER,
    )
    conn.execute(
        "INSERT INTO clv_records (bet_id, fixture_id, market_code, selection_code,"
        " taken_odds, close_prob, clv_prob, close_source, minutes_to_kickoff,"
        " computed_at, close_basis)"
        " VALUES (?, ?, 'had', 'h', 6.5, 0.15, 0.01, 'srct_1x2_closing', 60, ?,"
        " 'srct_1x2_closing')",
        (bet, fid, computed_at),
    )
    conn.commit()


def test_untrusted_gate_counts_reads_in_the_window_at_their_own_time(
    tmp_path: Path,
) -> None:
    """日门只计封账窗口内写入的严格消费记录、且按写入时刻复原当时身份：
    读完之后链才被撤/降级的不算（那是一笔不会归零的历史账，会让日门永远红）；
    写入当时未确认的才算；窗口外的存量不算。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    trusted_at = "2026-11-24T17:00:00+00:00"  # 读取之前已确认
    read_at = "2026-11-24T18:00:00+00:00"  # 窗内
    try:
        trusted = _seed_new_sale(
            store,
            conn,
            jc_id="a",
            found_at=None,
            quote_at=None,
            confirmed_at=trusted_at,
        )
        later_demoted = _seed_new_sale(
            store,
            conn,
            jc_id="b",
            found_at=None,
            quote_at=None,
            confirmed_at=trusted_at,
        )
        not_yet = _seed_new_sale(
            store,
            conn,
            jc_id="c",
            found_at=None,
            quote_at=None,
            confirmed_at="2026-11-25T10:00:00+00:00",
        )
        _clv_record(conn, trusted, read_at)
        _clv_record(conn, later_demoted, read_at)
        _clv_record(conn, not_yet, read_at)
        _clv_record(conn, not_yet, "2026-11-23T18:00:00+00:00")  # 窗外的一条
        read_again = _seed_new_sale(
            store,
            conn,
            jc_id="e",
            found_at=None,
            quote_at=None,
            confirmed_at=trusted_at,
        )
        _clv_record(conn, read_again, read_at)  # 可信时的一条
        _clv_record(conn, read_again, "2026-11-24T20:00:00+00:00")  # 降级后的又一条
        mapping.isolate_links(  # 读完之后才降级
            conn,
            [later_demoted],
            reason="later finding",
            now="2026-11-24T19:30:00+00:00",
        )
        mapping.isolate_links(
            conn, [read_again], reason="x", now="2026-11-24T19:30:00+00:00"
        )
        assert tasks._untrusted_consumer_links(conn, START, END) == [
            (not_yet, "unlinked"),
            (read_again, "candidate"),  # 同场后写的那条落在降级之后
        ]
    finally:
        conn.close()
        store.close()


def test_isolate_skips_links_production_healed_after_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """隔离只动「当前行仍等于快照读到的已发布结果」的链：快照之后生产的下一拍
    已按当前证据把这条链修好——复算落后于生产，不得拿旧快照去隔离正确的事实行。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: _catalog_duck()
    )
    fid = _publish(settings)
    conn = connect(settings.db_path)
    conn.execute(
        "UPDATE source_match_links SET source_match_id = '9999999'"
        " WHERE fixture_id = ?",
        (fid,),
    )
    conn.commit()
    conn.close()
    real = tasks._recompute_in_snapshot

    def production_heals_after_snapshot(
        resolved: Settings, store: CorpusStore
    ) -> dict[str, Any]:
        snapshot = real(resolved, store)
        writer = connect(resolved.db_path)  # 快照之后、隔离之前：生产的下一拍
        try:
            mapping.sync_fixture_links(
                writer,
                _catalog_duck(),
                live_rows=[],
                scan_all=True,
                now="2026-11-26T02:00:00+00:00",
            )
        finally:
            writer.close()
        return snapshot

    monkeypatch.setattr(
        tasks, "_recompute_in_snapshot", production_heals_after_snapshot
    )
    report = tasks.identity_recompute_audit(settings=settings, now=NOW, isolate=True)
    assert report["consistent"] is False  # 按快照判，不读快照之后的生产
    assert report["isolated_fixture_ids"] == []
    healed = _published(settings, fid)
    assert (healed.state, healed.sid, healed.confirmed_at) == (
        "confirmed",
        SID,
        "2026-11-26T02:00:00+00:00",
    )
    assert "isolated" not in json.loads(link_row(settings, fid)["meta"])


def test_closed_day_ledger_is_written_once(tmp_path: Path) -> None:
    """封账日的账只出一次：事后重算读的是「现在」的 Bronze×面集合，不覆盖首份
    完整的账（红翻绿或绿翻红）；不完整的（缺证据）才允许重出。"""
    settings = _settings(tmp_path)
    CorpusStore(settings.corpus_root).ensure_tree()
    conn = connect(settings.db_path)
    migrate(conn)
    conn.close()
    rconn = connect_research(settings.research_db_path)
    rconn.close()
    partial = _green_ledger(DAY, complete=False, marker="first-partial")
    _write_ledger(settings.corpus_root, DAY, partial)
    first = tasks.identity_observe_run(settings=settings, now=NOW)
    assert first["complete"] is False  # 缺证据的重出（仍未完整）
    assert "marker" not in first
    kept = _green_ledger(DAY, marker="first-complete")
    _write_ledger(settings.corpus_root, DAY, kept)
    again = tasks.identity_observe_run(settings=settings, now=NOW)
    assert again["marker"] == "first-complete"  # 首份完整的账原样返回
    assert identity_ledger.read_ledger(settings.corpus_root, DAY) == kept
    assert "closure" in again  # 结案窗读数照常现算


@pytest.mark.parametrize("which", ["run_face", "catalog"])
def test_degraded_recompute_is_not_consistent_and_cannot_open_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    """复算里有任何一面没真算（降级=零动作）：逐 ID 对账等于自己跟自己比，
    不得判「对平」、不得打开结案门、也不得拿它去隔离生产——报告与结案窗读数
    都带具名的降级原因。"""
    settings = _settings(tmp_path)
    fid = _publish(settings)  # 发布时用的是正常的桥

    def bridge() -> duckdb.DuckDBPyConnection:
        con = _catalog_duck()
        if which == "run_face":
            con.execute("DELETE FROM fixture_universe")  # universe 读得出但为空
        return con

    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: bridge()
    )
    if which == "catalog":
        monkeypatch.setattr(
            tasks.jc_srct_identity,
            "materialize_jc_srct_catalog",
            lambda *a, **k: {"mode": "degraded", "degraded": "bronze missing"},
        )
    conn = connect(settings.db_path)  # 生产上这条链被改坏（仍带着确认）
    conn.execute(
        "UPDATE source_match_links SET source_match_id = '9999999'"
        " WHERE fixture_id = ?",
        (fid,),
    )
    conn.commit()
    conn.close()
    for offset in range(7):  # 7 绿日含周末 + 完整生命周期
        day = f"2026-11-{19 + offset}"
        _write_ledger(
            settings.corpus_root,
            day,
            _green_ledger(
                day, lifecycle={"complete": [{"jc_match_id": "9", "complete": True}]}
            ),
        )

    report = tasks.identity_recompute_audit(settings=settings, now=NOW, isolate=True)

    assert report["consistent"] is False
    assert report["degraded"] == [
        "run_face: fixture_universe empty with 1 universe-backed links"
        if which == "run_face"
        else "catalog: bronze missing"
    ]
    assert report["isolated_fixture_ids"] == []  # 没算完的复算不拿去隔离生产
    assert report["closure"]["closure_ready"] is False
    assert (
        identity_ledger.closure_window(settings.corpus_root, DAY)["closure_ready"]
        is False
    )
    assert identity_ledger.read_ledger(settings.corpus_root, DAY)["complete"] is True
    if which == "run_face":
        # 随车的赛果核验与同步同一份判据：读空的全集上只报数（快照副本上也不拿
        # 一次空读覆写核对），原因随报告带出
        assert report["recomputed"]["evidence"]["degraded"] == (
            "fixture_universe empty with 1 universe-backed links"
        )


LIVE_SID, JC_LIVE_ID = "901009", "801002"


def _link_on_sale_fixture(settings: Settings) -> int:
    """生产同步经当期班给在售场落一条字面确认链（调用方须先钉住业务日：
    业务日 DAY 得落在缺省在售窗里）。"""
    live_rows = list(
        mapping.live_universe_rows(
            [
                {
                    "sid": LIVE_SID,
                    "league": "英超",
                    "home": "在售队",
                    "away": "在售对手",
                    "kickoff_utc": JC_KICKOFF_UTC,
                    "in_scope": True,
                    "beats": 1,
                    "last_beat_at": NOW.isoformat(),
                }
            ]
        )
    )
    conn = connect(settings.db_path)
    duck = _catalog_duck()
    try:
        competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        fid = fx_store.upsert_fixture(
            conn,
            competition,
            JC_KICKOFF_UTC,
            fx_store.upsert_team(conn, "在售队"),
            fx_store.upsert_team(conn, "在售对手"),
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date=DAY,
                code="周三002",
                source_match_id=JC_LIVE_ID,
            ),
        )
        conn.commit()
        stats = mapping.sync_fixture_links(
            conn, duck, live_rows=live_rows, scan_all=True, now=NOW.isoformat()
        )
    finally:
        duck.close()
        conn.close()
    assert stats.live_linked == 1
    return fid


def _pin_business_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """把当期业务日钉在 NOW 的北京日：在售窗不随墙钟漂，DAY 的场恒在窗内。"""
    monkeypatch.setattr(
        fx_store, "beijing_business_date", lambda now=None: JC_KICKOFF_DAY
    )


@pytest.mark.parametrize(
    "old_db",
    [pytest.param(False, id="库文件缺席"), pytest.param(True, id="库在表缺")],
)
def test_read_only_recompute_treats_absent_checkpoint_as_unknown_live_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    checkpoint_tables,
    old_checkpoint,
    old_db: bool,
) -> None:
    """只读复算遇 checkpoint 库文件缺席 / 当期班表缺席：不在语料树里建库建表，
    当期班当未知——报告降级，既不报假差异，也不拿它去隔离生产。修前复算根本
    没走只读档：把库建出来、空表读成「已知空」，复算据此撤掉快照里的在售链，
    把生产上正确的链报成差异（``--isolate`` 会把它降回候选），``degraded`` 却为空。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: _catalog_duck()
    )
    _pin_business_date(monkeypatch)
    _publish(settings)
    fid = _link_on_sale_fixture(settings)
    assert _published(settings, fid).sid == LIVE_SID
    checkpoint = settings.corpus_root / "checkpoint.db"
    checkpoint.unlink()
    if old_db:
        old_checkpoint(checkpoint)  # 旧库：文件在、零张表

    report = tasks.identity_recompute_audit(settings=settings, now=NOW, isolate=True)

    assert report["degraded"] == ["run_face: live_rows unavailable"]
    assert report["run_links_and_strategy_reads"]["different"] == 0
    assert report["isolated_fixture_ids"] == []
    assert _published(settings, fid).state == "confirmed"
    # 库文件仍缺席（None）或仍是零张表的旧库（[]）：复算没建库，也没建表
    assert checkpoint_tables(checkpoint) == ([] if old_db else None)


def test_read_only_recompute_is_not_degraded_without_on_sale_zero_hit_fixtures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """上面那条降级的另一半：checkpoint 读不到不等于复算一定降级——只有快照里
    真有**在售窗内、全集零命中**的场（解析要靠当期班兜底的那类）时才具名
    ``run_face: live_rows unavailable``。快照里的场全集命中的，当期班读不读得到
    与它无关：不降级、照常对账（链也不动）。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: _catalog_duck()
    )
    _pin_business_date(monkeypatch)
    fid = _publish(settings)  # 快照里只有一场，且全集字面命中（业务日 DAY 在窗内）
    (settings.corpus_root / "checkpoint.db").unlink()

    report = tasks.identity_recompute_audit(settings=settings, now=NOW, isolate=True)

    assert report["degraded"] == []
    assert report["consistent"] is True
    assert report["isolated_fixture_ids"] == []
    assert _published(settings, fid) == mapping.SrctIdentity(
        "confirmed", sid=SID, confirmed_at=NOW.isoformat()
    )
    assert not (settings.corpus_root / "checkpoint.db").exists()


def test_read_only_recompute_leaves_an_absent_corpus_root_without_a_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """语料根整个缺席：复算同样不建 checkpoint——语料树里只多出它自己的报告
    （``reports/`` 是复算的产物，落盘位置不在本票范围）。"""
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        tasks.corpus_duckdb, "connect_lockfree", lambda _s, **_kw: _catalog_duck()
    )
    _pin_business_date(monkeypatch)
    _publish(settings)
    _link_on_sale_fixture(settings)
    shutil.rmtree(settings.corpus_root)

    report = tasks.identity_recompute_audit(settings=settings, now=NOW)

    assert "run_face: live_rows unavailable" in report["degraded"]
    assert not (settings.corpus_root / "checkpoint.db").exists()
    assert [p.name for p in settings.corpus_root.iterdir()] == ["reports"]


# ---------------------------------------------------------------------------
# 票 06（v4）：逐拍读/新增计数——成功零新增须有读有证
# ---------------------------------------------------------------------------


def _run_row(runs: dict[str, Any], task: str) -> dict[str, Any]:
    """日账 runs 段里某个定拍的那一行。"""
    (row,) = [row for row in runs["runs"] if row["task"] == task]
    return row


IDENTITY_EARLY, IDENTITY_FINAL = (
    "2026-11-25T00:18:00+00:00",
    "2026-11-25T05:18:00+00:00",
)


def test_success_zero_new_requires_a_positive_read_count() -> None:
    """成功零新增=建成 ∧ 零新增 ∧ 有读。建成而读数未知或新增未知的只记 built；绿/非绿
    判定不因计数改变（读数未知的建成仍算跑成）。"""
    runs = identity_ledger.runs_of_day(
        evidence={},
        day=DAY,
        start=START,
        end=END,
        attempts={
            "identity-reconcile": [
                (IDENTITY_EARLY, "built", 74_207, 0),
                (IDENTITY_FINAL, "built", 74_207, 0),
            ],
            "srct-remat": [("2026-11-25T00:11:00+00:00", "built", 12, None)],
            "gold-rebuild": [("2026-11-25T00:45:00+00:00", "built", None, 0)],
            "jc-silver-rebuild": [("2026-11-25T03:40:00+00:00", "built", 72_207, 153)],
        },
    )
    reconcile = _run_row(runs, "identity-reconcile")
    assert (reconcile["outcome"], reconcile["succeeded"], reconcile["category"]) == (
        "success",
        True,
        "success_zero_new",
    )
    assert (reconcile["reads"], reconcile["new"], reconcile["reads_unknown"]) == (
        148_414,  # 两拍各读 74,207
        0,
        False,
    )
    assert [t["category"] for t in reconcile["ticks"]] == ["success_zero_new"]
    assert reconcile["attempts"] == [
        {"ran_at": IDENTITY_EARLY, "status": "built", "reads": 74_207, "new": 0},
        {"ran_at": IDENTITY_FINAL, "status": "built", "reads": 74_207, "new": 0},
    ]
    # remat 增量：读到了新工件、新增行数未知——只说建成（不猜零新增），读数不是问题
    remat = _run_row(runs, "srct-remat")
    assert (remat["category"], remat["new"], remat["reads_unknown"]) == (
        "built",
        None,
        False,
    )
    # 建成而读数未知（账上 null）：标 reads_unknown，不冒充「有读的零新增」
    unknown = _run_row(runs, "gold-rebuild")
    assert (unknown["outcome"], unknown["succeeded"], unknown["category"]) == (
        "success",
        True,
        "built",
    )
    assert unknown["reads_unknown"] is True
    assert "gold-rebuild" not in runs["missed"]  # 判定不变：读数未知照样算跑成
    silver = _run_row(runs, "jc-silver-rebuild")
    assert (silver["category"], silver["reads"], silver["new"]) == (
        "built_with_new",
        72_207,
        153,
    )


def test_zero_read_count_is_not_evidence_of_a_read() -> None:
    """读数为 0（如 remat 零新工件）不是「有读」：建成而零新增也只记 built。"""
    runs = identity_ledger.runs_of_day(
        evidence={},
        day=DAY,
        start=START,
        end=END,
        attempts={"srct-remat": [("2026-11-25T00:11:00+00:00", "built", 0, 0)]},
    )
    row = _run_row(runs, "srct-remat")
    assert (row["outcome"], row["category"], row["reads_unknown"]) == (
        "success",
        "built",
        True,
    )


def test_each_tick_lists_plan_actual_time_category_and_counts() -> None:
    """日账 runs 段逐拍列出：计划时刻、实际 ran_at、结果类别、读/新增计数。
    另有 reads_unknown；两个计划拍是两个实例；没跑的拍 ran_at 为空；没建成的拍取最后
    一次尝试的时刻；无发布账的定拍（夜班摘要）读数不适用（None）。"""
    runs = identity_ledger.runs_of_day(
        evidence={"srct-night": "2026-11-24T17:01:00+00:00"},
        day=DAY,
        start=START,
        end=END,
        attempts={
            "identity-reconcile": [
                ("2026-11-25T00:16:00+00:00", "deferred", None, None),
                ("2026-11-25T00:18:00+00:00", "built", 10, 3),
                (IDENTITY_FINAL, "built", 10, 0),
            ],
            "gold-rebuild": [
                ("2026-11-25T00:45:00+00:00", "failed", None, None),
                ("2026-11-25T00:47:00+00:00", "deferred", None, None),
            ],
            "srct-remat": [],  # 当天没有任何尝试
        },
    )
    reconcile = _run_row(runs, "identity-reconcile")
    assert reconcile["ticks"] == [
        {
            "at": "2026-11-25T05:15:00+00:00",
            "ran_at": IDENTITY_FINAL,
            "outcome": "built",
            "category": "success_zero_new",
            "reads": 10,
            "new": 0,
            "reads_unknown": False,
        },
    ]
    assert (reconcile["category"], reconcile["reads"], reconcile["new"]) == (
        "built_with_new",  # 全天 attempts 合计新增 3
        20,
        3,
    )
    gold = _run_row(runs, "gold-rebuild")
    (tick,) = gold["ticks"]
    assert tick == {
        "at": "2026-11-25T00:05:00+00:00",
        "ran_at": "2026-11-25T00:47:00+00:00",  # 最后一次尝试
        "outcome": "failed",  # 同拍先失败后让位：失败优先（既有判据）
        "category": "failed",
        "reads": None,
        "new": None,
        "reads_unknown": True,
    }
    assert (gold["outcome"], gold["category"], gold["succeeded"]) == (
        "failed",
        "failed",
        False,
    )
    (missed,) = _run_row(runs, "srct-remat")["ticks"]
    assert missed == {
        "at": "2026-11-25T00:05:00+00:00",
        "ran_at": None,
        "outcome": "missed",
        "category": "missed",
        "reads": None,
        "new": None,
        "reads_unknown": True,
    }
    night = _run_row(runs, "srct-night")
    assert (night["category"], night["reads_unknown"]) == ("ran", None)


def test_recovered_run_keeps_its_category_and_names_the_recovering_tick() -> None:
    """可核恢复：午间 13:15 拍先失败、后补跑建成——定拍类别仍是 recovered。"""
    runs = identity_ledger.runs_of_day(
        evidence={},
        day=DAY,
        start=START,
        end=END,
        attempts={
            "identity-reconcile": [
                ("2026-11-25T05:16:00+00:00", "failed"),
                (IDENTITY_FINAL, "built", 5, 0),
            ]
        },
    )
    row = _run_row(runs, "identity-reconcile")
    assert (row["outcome"], row["category"], row["succeeded"]) == (
        "recovered",
        "recovered",
        True,
    )
    assert [t["category"] for t in row["ticks"]] == ["success_zero_new"]
    assert (row["reads"], row["new"]) == (5, 0)


def test_ledger_evidence_writes_per_tick_counts(tmp_path: Path) -> None:
    """装订成日账：schema_version=4，runs 段逐拍计数落盘后原样读回（观测面的落盘
    口径）。"""
    runs = identity_ledger.runs_of_day(
        evidence={},
        day=DAY,
        start=START,
        end=END,
        attempts={"srct-remat": [("2026-11-25T00:11:00+00:00", "built", 12, 0)]},
    )
    evidence = identity_ledger.ledger_evidence(
        _facts(runs=runs),
        [],
        day=DAY,
        now=NOW,
        store_root=tmp_path,
        pending_cron=SILVER_CRON,
    )
    assert evidence["schema_version"] == identity_ledger.LEDGER_VERSION == 4
    path = identity_ledger.batch5_observe_path(tmp_path, DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    back = identity_ledger.read_ledger(tmp_path, DAY)
    assert back is not None
    remat = _run_row(back["runs"], "srct-remat")
    assert (remat["category"], remat["reads"], remat["new"]) == (
        "success_zero_new",
        12,
        0,
    )
    (tick,) = remat["ticks"]
    assert (tick["at"], tick["ran_at"], tick["category"]) == (
        "2026-11-25T00:05:00+00:00",
        "2026-11-25T00:11:00+00:00",
        "success_zero_new",
    )


def test_morning_0805_publications_at_080504_and_081320_succeed_in_runs_of_day() -> (
    None
):
    """Ex-R1 Seam 1: 08:05 早间流在 08:05:04 与 08:13:20 建成落账必须归槽为 success。"""
    runs = identity_ledger.runs_of_day(
        evidence={
            "srct-night": "2026-11-24T17:00:05+00:00",
            "srct-remat": "2026-11-25T00:05:04+00:00",
            "identity-reconcile": IDENTITY_FINAL,
            "gold-rebuild": "2026-11-25T00:13:20+00:00",
            "draw-results-sync": "2026-11-25T10:00:00+00:00",
        },
        day=DAY,
        start=START,
        end=END,
        attempts={
            "srct-remat": [("2026-11-25T00:05:04+00:00", "built", 15, 2)],
            "identity-reconcile": [(IDENTITY_FINAL, "built", 10, 0)],
            "gold-rebuild": [("2026-11-25T00:13:20+00:00", "built", 100, 2)],
        },
    )
    assert runs["missed"] == []
    for task_name in ("srct-remat", "gold-rebuild"):
        row = _run_row(runs, task_name)
        assert row["outcome"] == "success"
        assert row["succeeded"] is True
        assert row["ticks"][0]["at"] == "2026-11-25T00:05:00+00:00"
        assert row["ticks"][0]["outcome"] == "built"


def test_v3_ledger_reads_back_without_crashing(tmp_path: Path) -> None:
    """v4 起 runs 逐拍带计数：v3 旧账照样读回、不炸（读口不取新字段）。按既有口径版本
    不对即不计绿——结案窗从首个 v4 日重起，不拿没有读数证据的旧账冒充可比。"""
    root = tmp_path / "corpus"
    v3 = _green_ledger(
        "2026-11-24",
        schema_version=3,
        runs={
            "runs": [
                {
                    "task": "srct-remat",
                    "outcome": "success",
                    "succeeded": True,
                    "attempts": [
                        {"ran_at": "2026-11-24T00:11:00+00:00", "status": "built"}
                    ],
                    "ticks": [{"at": "2026-11-24T00:10:00+00:00", "outcome": "built"}],
                }
            ],
            "missed": [],
        },
    )
    _write_ledger(root, "2026-11-24", v3)
    read = identity_ledger.read_ledger(root, "2026-11-24")
    assert read is not None
    assert read["schema_version"] == 3
    assert identity_ledger.ledger_problems(read) == ["schema_version=3!=4"]
    _write_ledger(root, DAY, _green_ledger(DAY))
    window = identity_ledger.closure_window(root, DAY)
    assert window["green_days"] == [DAY]  # v3 那天不计绿
    assert window["restarts"] == [
        {"day": "2026-11-24", "reasons": ["schema_version=3!=4"]}
    ]
    assert window["closure_ready"] is False
