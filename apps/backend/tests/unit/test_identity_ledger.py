"""身份日账与结案窗（srct-identity-followup 批 3）：报告不能误绿。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from goalx_backend import schedules, tasks
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import identity_ledger, publications
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import connect, connect_research, migrate
from goalx_backend.models import DrawResultInput, Tier

NOW = datetime(2026, 11, 26, 0, 50, tzinfo=UTC)  # 北京 11-26 08:50：出 11-25 的账
DAY = "2026-11-25"  # 周三
START, END = identity_ledger.day_bounds_utc(DAY)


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
) -> dict[str, Any]:
    return {
        "ids": set(first_seen),
        "skipped": set(),
        "first_seen": first_seen,
        "last_change": changes,
        "by_play": by_play,
    }


def _facts(**overrides: Any) -> dict[str, Any]:
    return {
        "untrusted": [],
        "odds_api": {"http_attempts": 0, "failed_requests": 0},
        "unaccounted": 0,
        "runs": {"runs": [], "missed": []},
        **overrides,
    }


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


def test_same_count_different_ids_is_a_gap() -> None:
    """反例①：面表总数与 Bronze 对平但成员不同——按集合核对必须显形。"""
    seen = "2026-11-01T00:00:00+00:00"
    bronze = _bronze(
        dict.fromkeys("abcd", seen), dict.fromkeys("abcd", "2026-11-01"), {}
    )
    face = {"a", "b", "c", "ghost"}  # 同为 4 个：d 漏掉、ghost 多出
    ids = tasks._ledger_ids(bronze, face, DAY, START, END)
    assert (ids["bronze"], ids["face"]) == (4, 4)  # 旧口径：4−4=0 判绿
    assert ids["missing_in_face"] == ["d"]
    assert ids["extra_in_face"] == ["ghost"]
    assert tasks._ledger_gates(ids, _facts())["new_id_disposal_gap"] == 2


def test_failed_http_requests_without_quotes_count_as_attempts() -> None:
    """反例②：只有失败的 Odds API 请求、零报价——HTTP 尝试数仍 >0。"""
    conn = connect(":memory:")
    migrate(conn)
    conn.execute(
        "INSERT INTO cost_ledger (occurred_at, category, units, amount_cny, note)"
        " VALUES ('2026-11-25T02:00:00+00:00', 'odds_api_credit', 1, 0, 'sport=x'),"
        " ('2026-11-25T02:00:05+00:00', 'odds_api_credit', -1, 0, 'refund: sport=x')"
    )
    conn.commit()
    assert conn.execute("SELECT count(*) FROM quote_observations").fetchone()[0] == 0
    odds = publications.odds_api_attempts(conn, START, END)
    assert odds == {"http_attempts": 1, "failed_requests": 1}
    conn.close()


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
    bare = _facts()
    del bare["runs"], bare["unaccounted"]  # 关键定拍与 miss 证据都没读出
    computed = tasks._ledger_gates({"bronze": None}, bare)
    assert computed["new_id_disposal_gap"] == 1
    assert computed["unaccounted_miss_rows"] == 1
    assert computed["missed_required_runs"] == 1


def test_runs_of_day_names_missed_beats(tmp_path: Path) -> None:
    """反例⑤：无任何运行证据=关键定拍逐个具名；周定拍只在其星期几要求。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    rconn = connect_research(":memory:")
    try:
        runs = tasks._runs_of_day(store, conn, rconn, DAY, START, END)
        assert runs["missed"] == [
            "srct-night",
            "srct-remat",
            "identity-reconcile",
            "gold-rebuild",
            "draw-results-sync",
        ]
        assert all(row["ran"] is False for row in runs["runs"])
        tuesday_start, tuesday_end = identity_ledger.day_bounds_utc("2026-11-24")
        tuesday = tasks._runs_of_day(
            store, conn, rconn, "2026-11-24", tuesday_start, tuesday_end
        )
        assert "jc-silver-rebuild" in tuesday["missed"]  # 周二必核
    finally:
        rconn.close()
        conn.close()
        store.close()
    # 必核清单的 cron 与实际装配逐项相等（注册面 + 手写组合面，防两处漂移）
    deployed = {
        name: dep.schedules[0].schedule.cron
        for name, dep in schedules.build_deployments().items()
    }
    assert dict(tasks._REQUIRED_RUNS) == {
        name: deployed[name] for name, _cron in tasks._REQUIRED_RUNS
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
    ids = tasks._ledger_ids(bronze, {"a", "b"}, DAY, START, END)
    assert ids["missing_in_face"] == []
    assert ids["extra_in_face"] == []
    assert [row["jc_match_id"] for row in ids["new_in_day"]] == ["b"]
    assert ids["late_arrivals"] == [
        {"jc_match_id": "b", "first_seen_at": fresh, "event_day": "2026-11-24"}
    ]
    evidence = tasks._ledger_evidence(
        _facts(bronze=bronze, face_ids={"a", "b"}, silver={"had": {"a", "b"}}),
        [],
        DAY,
        START,
        END,
        NOW,
        Path("/nonexistent"),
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
    pending = tasks._ledger_pending_sync(with_gap, {"had": {"a", "b"}}, NOW)
    assert pending["hhad"]["ids"] == ["b"]
    assert pending["hhad"]["first_seen"] == {"b": fresh}
    # 下周二 03:40 北京 = UTC 周一 19:40
    assert pending["hhad"]["next_retry_at"] == "2026-11-30T19:40:00+00:00"


def test_lifecycle_requires_all_four_steps_before_anchor(tmp_path: Path) -> None:
    """生命周期：缺锚前合格报价=未走完；各步时刻逐场留痕。"""
    store = CorpusStore(tmp_path / "corpus")
    store.ensure_tree()
    conn = connect(":memory:")
    migrate(conn)
    competition = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
    fid = fx_store.upsert_fixture(
        conn,
        competition,
        "2026-11-25T19:45:00+00:00",
        fx_store.upsert_team(conn, "主队"),
        fx_store.upsert_team(conn, "客队"),
    )
    conn.execute(
        "INSERT INTO match_codes"
        " (fixture_id, kind, business_date, code, source_match_id)"
        " VALUES (?, 'jingcai', ?, '周三001', '2042996')",
        (fid, DAY),
    )
    conn.commit()
    import_draw_results(
        conn,
        [
            DrawResultInput(
                fixture_id=fid, home_goals=1, away_goals=0, source="sporttery.cn"
            )
        ],
    )
    conn.commit()
    try:
        rows = tasks._lifecycle_rows(conn, store, DAY, START, END)
    finally:
        conn.close()
        store.close()
    (row,) = rows
    assert row["steps"]["finalized_at"] is not None
    assert row["steps"]["found_at"] is None  # 当期班无档=非当日新售
    assert row["steps"]["pre_anchor_quote_at"] is None  # 无同锚合格报价
    assert row["complete"] is False


def test_closure_window_restarts_on_non_green_day(tmp_path: Path) -> None:
    """七日窗：连续 7 绿日覆盖完整周末且有完整生命周期才 ready；非绿日重起。"""
    root = tmp_path / "corpus"
    lifecycle_row = {"fixture_id": 1, "jc_match_id": "9", "complete": True}
    for offset in range(9):  # 11-17(周二) … 11-25(周三)，含 11-21/22 周末
        day = f"2026-11-{17 + offset}"
        payload = _green_ledger(day)
        if day == "2026-11-23":
            payload["lifecycle"] = {"complete": [lifecycle_row]}
        _write_ledger(root, day, payload)
    ready = identity_ledger.closure_window(root, DAY)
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


def test_diff_ids_names_each_side() -> None:
    """期末逐 ID 对账：两侧并集，缺一侧也算差异，样本两侧并列。"""
    diff = tasks._diff_ids({"a": ("s1",), "b": ("s2",)}, {"a": ("s1",), "c": ("s9",)})
    assert (diff["ids"], diff["equal"], diff["different"]) == (3, 1, 2)
    assert {sample["key"] for sample in diff["samples"]} == {"b", "c"}
    assert json.dumps(diff, ensure_ascii=False)  # 可落盘


def test_observe_run_writes_closed_day_ledger(tmp_path: Path) -> None:
    """端到端（隔离语料/库）：08:50 出昨日账；面里缺的 ID 逐个具名、晨检读红。"""
    from goalx_backend import morning_check as mc
    from goalx_backend.config import Settings
    from goalx_backend.data.ingest import jc

    settings = Settings(
        corpus_root=tmp_path / "corpus",
        db_path=tmp_path / "run.db",
        research_db_path=tmp_path / "research.db",
    )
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
                "payload": {"oddsHistory": {"hadList": [{"updateDate": "2026-11-24"}]}},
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
    conn.close()
    rconn = connect_research(settings.research_db_path)  # 空身份面（未物化）
    rconn.close()
    evidence = tasks.identity_observe_run(settings=settings, now=NOW)
    store.close()
    assert evidence["business_date"] == DAY
    assert evidence["complete"] is False  # 语料桥缺席=缺证据，不计通过
    assert evidence["errors"] == [
        "silver: OSError: corpus.duckdb 缺席，silver 水位未知"
    ]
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
    assert (
        identity_ledger.read_ledger(settings.corpus_root, DAY) is not None
    )  # 证据件落盘
    store = CorpusStore(settings.corpus_root)
    try:
        item = mc.check_identity_observe(store, now=NOW)
    finally:
        store.close()
    assert item.status == mc.FAIL
    assert "new_id_disposal_gap=1" in item.detail
