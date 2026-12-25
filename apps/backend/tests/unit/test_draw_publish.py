"""DrawResult 源发布时刻证据提取测试（quant-data-repair 票 05）。"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import draw_publish, jc, srct, uniform
from goalx_backend.data.ingest.results import import_draw_results
from goalx_backend.db import connect, current_version, migrate
from goalx_backend.models import DrawResultInput, MatchCodeInput, Tier
from goalx_backend.settlement import ResultFacts

KICKOFF_PAST = "2026-09-26T19:00:00+00:00"
MATCH_ID = 2041586
SID = "2790001"

_SP_BODY = {
    "success": True,
    "value": {
        "isCancel": 0,
        "sectionsNo999": "2:0",
        "matchId": MATCH_ID,
        "matchResultList": [
            {
                "code": "HAD",
                "combination": "H",
                "goalLine": "",
                "matchId": MATCH_ID,
                "odds": "1.85",
                "poolTotals": "0",
                "refundStatus": "0",
            }
        ],
        "oddsHistory": {
            "hadList": [
                {
                    "h": "1.85",
                    "d": "3.40",
                    "a": "4.10",
                    "updateDate": "2026-09-26",
                    "updateTime": "22:59:57",
                }
            ]
        },
    },
}
# 实测日页行形态裁剪（旧版无 sId 属性，sid 只在 analysis(...) 里）
_DAY_ROW = (
    "<tr height=18 align=center><td>英超</td><td>27日03:00</td>"
    "<td class=style1>完</td><td align=right>主队英超</td>"
    "<td><font color=blue>2</font>-<font color=red>0</font></td>"
    "<td align=left>客队英超</td><td>1-0</td><td>半球</td><td>2.5</td>"
    "<td><a href=javascript: onclick='analysis(2790001)'>析</a></td></tr>"
)
_DAY_PAGE = f"<html><body><table>{_DAY_ROW}</table></body></html>".encode("gb18030")


def _obs(
    *, fixture_id: int, status: str, pool: str, score: str
) -> uniform.UniformObservation:
    row = uniform.parse_uniform_match(
        {
            "matchId": MATCH_ID,
            "matchNumStr": "周日001",
            "matchDate": "2026-09-27",
            "leagueId": 1,
            "leagueName": "测试联赛",
            "matchResultStatus": status,
            "poolStatus": pool,
            "sectionsNo999": score,
            "sectionsNo1": "",
            "winFlag": "H" if score == "2:0" else "",
            "h": "1.85",
            "d": "3.40",
            "a": "4.10",
            "goalLine": "-1",
        }
    )
    row.fixture_id = fixture_id
    row.business_date = "2026-09-27"
    return row


def test_observation_state_flags() -> None:
    """终态/一致判据：未完场不算终态；完场无比分不算；旧比分终态但不一致。"""
    want = ResultFacts(home_goals=2, away_goals=0)

    def state(
        status: str,
        pool: str,
        home: int | None,
        away: int | None,
        *,
        void_flag: bool = False,
    ) -> tuple[bool, bool]:
        return draw_publish.observation_state(
            result_status=status,
            pool_status=pool,
            home_goals=home,
            away_goals=away,
            void_flag=void_flag,
            want=want,
        )

    assert state("1", "Close", None, None) == (False, False)
    assert state("2", "", None, None) == (False, False)
    assert state("2", "", 1, 1) == (True, False)
    assert state("2", "", 2, 0) == (True, True)
    assert state("2", "Payout", 2, 0) == (True, True)


def test_observation_state_void() -> None:
    """官方无效/取消：对 void 事实一致，对比分事实不一致；状态未知不算终态。"""
    void_want = ResultFacts(home_goals=0, away_goals=0, void=True)
    common: dict[str, Any] = {"home_goals": None, "away_goals": None, "void_flag": True}
    assert draw_publish.observation_state(
        result_status="2", pool_status="Refund", want=void_want, **common
    ) == (True, True)
    assert draw_publish.observation_state(
        result_status="0", pool_status="", want=void_want, **common
    ) == (True, True)
    assert draw_publish.observation_state(
        result_status="2",
        pool_status="Refund",
        want=ResultFacts(home_goals=1, away_goals=1),
        **common,
    ) == (True, False)
    assert draw_publish.observation_state(
        result_status="9",
        pool_status="",
        home_goals=1,
        away_goals=1,
        void_flag=False,
        want=ResultFacts(home_goals=1, away_goals=1),
    ) == (False, False)


def test_earliest_consistent_follows_current_version() -> None:
    """修订后「最早可靠观测」取与现行（替换后）版本一致的那条，不取旧比分那条；
    派彩（期后开奖）单列；无一致观测如实 None。"""
    observations = (
        draw_publish.OfficialObservation(
            "t1", "1", "Close", final=False, matches=False
        ),
        draw_publish.OfficialObservation(
            "t2", "2", "", final=True, matches=False
        ),  # 被更正的旧比分
        draw_publish.OfficialObservation("t3", "2", "", final=True, matches=True),
        draw_publish.OfficialObservation("t4", "2", "Payout", final=True, matches=True),
    )
    assert draw_publish.earliest_consistent(observations) is observations[2]
    assert draw_publish.earliest_payout(observations) is observations[3]
    # 更正前的版本：旧比分那条才是它的一致观测，且当时还没派彩
    corrected = (
        observations[0],
        dataclasses.replace(observations[1], matches=True),
        dataclasses.replace(observations[2], matches=False),
        dataclasses.replace(observations[3], matches=False),
    )
    assert draw_publish.earliest_consistent(corrected) is corrected[1]
    assert draw_publish.earliest_payout(corrected) is None
    assert draw_publish.earliest_consistent(observations[:2]) is None


def test_parse_sp_history_official_result() -> None:
    """SP 历史原件：有 matchResultList 才算官方开奖证据；未开奖 None；失败体抛错。"""
    body = json.dumps(_SP_BODY).encode()
    evidence = draw_publish.parse_sp_history(body, key=str(MATCH_ID), fetched_at="t1")
    assert evidence == draw_publish.SpHistoryEvidence(
        key=str(MATCH_ID),
        fetched_at="t1",
        score_raw="2:0",
        cancelled=False,
    )
    no_result: dict[str, Any] = {**_SP_BODY, "value": {"oddsHistory": {}}}
    assert (
        draw_publish.parse_sp_history(
            json.dumps(no_result).encode(), key=str(MATCH_ID), fetched_at="t1"
        )
        is None
    )
    with pytest.raises(ValueError, match="2041586"):
        draw_publish.parse_sp_history(
            b'{"success": false}', key=str(MATCH_ID), fetched_at=None
        )


def test_resolve_publish_time_is_local_first_seen_only_with_evidence() -> None:
    """现有归档取不到源发布时刻：published_at 空、精度仅本机首见，证据引用列齐
    各侧最早可靠观测；入库入口只带得到的几侧，其余键不出现。"""
    want = ResultFacts(home_goals=2, away_goals=0)
    official = (
        draw_publish.OfficialObservation("t2", "2", "", True, False),
        draw_publish.OfficialObservation("t3", "2", "", True, True),
        draw_publish.OfficialObservation("t4", "2", "Payout", True, True),
    )
    sp = draw_publish.SpHistoryEvidence(
        key=str(MATCH_ID), fetched_at="t0", score_raw="2:0", cancelled=False
    )
    page = draw_publish.SourcePageEvidence(
        dataset="day_page", key="2026-09-27", fetched_at="t1", status="完", score="2-0"
    )
    resolved = draw_publish.resolve_publish_time(
        source="srct", want=want, official=official, sp_history=sp, source_page=page
    )
    assert resolved.published_at is None
    assert resolved.precision == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY
    evidence = resolved.evidence
    assert evidence["official_first_final_observed_at"] == "t3"
    assert evidence["official_first_payout_observed_at"] == "t4"
    assert evidence["sp_history"]["matches"] is True  # type: ignore[index]
    assert evidence["source_page"]["matches"] is True  # type: ignore[index]
    assert "日页" in str(evidence["source_archive"])
    # 入库入口（uniform 同步）：只有官方观测在手
    entry = draw_publish.resolve_publish_time(
        source=uniform.SOURCE, want=want, official=official[:1]
    )
    assert entry.published_at is None
    assert entry.precision == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY
    assert set(entry.evidence) == {"source_archive"}  # 尚无一致终态观测：不冒充
    # 与现行开奖不一致的原件/日页：证据保留但 matches=False（冲突可查）
    stale = draw_publish.resolve_publish_time(
        source="srct",
        want=ResultFacts(home_goals=1, away_goals=1),
        sp_history=sp,
        source_page=page,
    )
    assert stale.evidence["sp_history"]["matches"] is False  # type: ignore[index]
    assert stale.evidence["source_page"]["matches"] is False  # type: ignore[index]
    assert "official_first_final_observed_at" not in stale.evidence
    # 未知来源如实标注
    assert (
        draw_publish.resolve_publish_time(source="x").evidence["source_archive"]
        == "未知来源，未核归档"
    )


def _seed_fixture(db: Any, *, with_result: bool) -> int:
    competition = fx_store.upsert_competition(db, "测试联赛", tier=Tier.TIER1)
    home_id = fx_store.upsert_team(db, "主队英超")
    away_id = fx_store.upsert_team(db, "客队英超")
    fixture_id = fx_store.upsert_fixture(
        db, competition, KICKOFF_PAST, home_id, away_id
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fixture_id,
            kind="jingcai",
            business_date="2026-09-27",
            code="周日001",
            source_match_id=str(MATCH_ID),
        ),
    )
    db.execute(
        """
        INSERT INTO source_match_links
            (fixture_id, source, source_match_id, method, status, meta, mapped_at,
             confirmed_at)
        VALUES (?, 'srct', ?, 'primary_key', 'linked', '{}',
                '2026-09-27T00:00:00Z', '2026-09-27T00:00:00Z')
        """,
        (fixture_id, SID),
    )
    if with_result:
        rs_store.upsert_draw_result(
            db,
            DrawResultInput(
                fixture_id=fixture_id,
                home_goals=2,
                away_goals=0,
                source=srct.SRCT_PROVIDER,
            ),
        )
    return fixture_id


def _seed_corpus(root: Path) -> None:
    store = CorpusStore(root)
    try:
        store.ingest_raw("srct", "day_page", "2026-09-27", _DAY_PAGE, ext=".htm")
        # 同一 sid 更晚一版日页：最早一版才算最早可靠观测
        store.ingest_raw("srct", "day_page", "2026-09-28", _DAY_PAGE, ext=".htm")
        store.ingest_raw(
            jc.JC_PROVIDER,
            jc.SP_DATASET,
            f"{MATCH_ID}@open",
            b'{"success": true, "value": {"oddsHistory": {}}}',  # 开售拍：尚无开奖
            ext=".json",
        )
        store.ingest_raw(
            jc.JC_PROVIDER,
            jc.SP_DATASET,
            str(MATCH_ID),
            json.dumps(_SP_BODY).encode(),
            ext=".json",
        )
    finally:
        store.close()


def test_audit_publish_times_aligns_official_code_and_earliest_evidence(
    tmp_path: Path,
) -> None:
    """存量重放：按官方 MatchCode 对齐——逐次官方观测、最早一份含开奖的 SP 原件、
    最早一版「完」的日页；汇总给各来源可取数与精度分布。"""
    db = connect(":memory:")
    migrate(db)
    fixture_id = _seed_fixture(db, with_result=True)
    uniform.store_observations(
        db,
        [_obs(fixture_id=fixture_id, status="2", pool="", score="2:0")],
        "2026-09-27T04:30:00+00:00",
    )
    uniform.store_observations(
        db,
        [_obs(fixture_id=fixture_id, status="2", pool="Payout", score="2:0")],
        "2026-09-27T12:00:00+00:00",
    )
    _seed_corpus(tmp_path / "corpus")
    store = CorpusStore(tmp_path / "corpus")
    try:
        items = draw_publish.audit_publish_times(
            db, store, draw_publish.load_draw_results(db)
        )
    finally:
        store.close()
        db.close()
    assert len(items) == 1
    item = items[0]
    assert item["fixture_id"] == fixture_id
    assert (item["official_match_id"], item["srct_sid"]) == (str(MATCH_ID), SID)
    assert item["stored"]["published_at"] is None  # type: ignore[index]
    proposed = item["proposed"]
    assert proposed["precision"] == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY  # type: ignore[index]
    evidence = proposed["evidence"]
    assert evidence["official_first_final_observed_at"] == "2026-09-27T04:30:00+00:00"  # type: ignore[index]
    assert evidence["official_first_payout_observed_at"] == "2026-09-27T12:00:00+00:00"  # type: ignore[index]
    assert evidence["sp_history"]["key"] == str(MATCH_ID)  # type: ignore[index]
    assert evidence["sp_history"]["matches"] is True  # type: ignore[index]
    assert evidence["source_page"]["key"] == "2026-09-27"  # type: ignore[index]
    assert evidence["source_page"]["matches"] is True  # type: ignore[index]
    assert draw_publish.needs_backfill(item) is True
    summary = draw_publish.summarize_publish_times(items)
    assert summary["total"] == 1
    cell = summary["by_source"]["srct"]  # type: ignore[index]
    assert (cell["rows"], cell["source_time_extracted"]) == (1, 0)  # type: ignore[index]
    assert (cell["official_aligned"], cell["official_consistent"]) == (1, 1)  # type: ignore[index]
    assert (cell["sp_history_with_result"], cell["sp_history_consistent"]) == (1, 1)  # type: ignore[index]
    assert cell["source_page_found"] == 1  # type: ignore[index]
    assert summary["precision"] == {draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY: 1}  # type: ignore[union-attr]
    assert summary["proposed_fill"] == {"published_at": 0, "rows": 1}  # type: ignore[union-attr]


def test_publish_time_audit_without_official_code_leaves_official_evidence_empty(
    tmp_path: Path,
) -> None:
    """没有官方 MatchCode 的事实（范围外/人工）：官方侧证据如实缺席，不猜不补；
    源T 日页那一侧与官方码无关，照常有；tasks 入口只读（schema 版本原样）。"""
    settings = Settings(db_path=tmp_path / "face.db", corpus_root=tmp_path / "corpus")
    face = connect(settings.db_path)
    migrate(face)
    fixture_id = _seed_fixture(face, with_result=True)
    face.execute("DELETE FROM match_codes")
    version = current_version(face)
    face.commit()  # upsert_draw_result 不自提交（import_draw_results 才包事务）
    face.close()
    _seed_corpus(tmp_path / "corpus")
    report = tasks.draw_results_publish_time_audit(settings=settings)
    assert report["apply"] is False
    assert report["schema_version"] == version
    rows = report["rows"]
    assert [row["fixture_id"] for row in rows] == [fixture_id]
    assert rows[0]["official_match_id"] is None
    evidence = rows[0]["proposed"]["evidence"]
    assert set(evidence) == {"source_archive", "source_page"}  # type: ignore[union-attr]
    assert report["by_source"]["srct"]["official_aligned"] == 0  # type: ignore[index]
    assert report["proposed_fill"] == {"published_at": 0, "rows": 1}  # type: ignore[union-attr]


def test_cli_draw_results_publish_time_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI 不带 --apply：只读试跑——stdout 回显汇总（无逐键行），--out 落完整报告。"""
    import argparse

    from goalx_backend import cli

    settings = Settings(db_path=tmp_path / "face.db", corpus_root=tmp_path / "corpus")
    face = connect(settings.db_path)
    migrate(face)
    _seed_fixture(face, with_result=True)
    face.commit()
    face.close()
    before = Path(settings.db_path).read_bytes()
    out = tmp_path / "report.json"
    cli._cmd_draw_results_publish_time(
        argparse.Namespace(out=str(out), apply=False), settings=settings
    )
    printed = capsys.readouterr().out
    assert '"fixture_id"' not in printed  # stdout 只有汇总，逐键行在 --out 文件里
    assert json.loads(printed)["row_count"] == 1
    assert json.loads(printed)["apply"] is False
    full = json.loads(out.read_text(encoding="utf-8"))
    assert [row["fixture_id"] for row in full["rows"]] == [1]
    assert (
        full["rows"][0]["proposed"]["precision"]
        == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY
    )
    assert Path(settings.db_path).read_bytes() == before  # 零写入
    parsed = cli.build_parser().parse_args(["draw-results-publish-time"])
    assert (parsed.out, parsed.apply) == (None, False)
    assert cli.build_parser().parse_args(["draw-results-publish-time", "--apply"]).apply


def _row(face: Any, fixture_id: int) -> Any:
    return face.execute(
        "SELECT * FROM draw_results WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()


def test_v78_adds_publish_columns_idempotently() -> None:
    """v78 只加两列（精度/证据引用），重复施用不重复 ALTER。"""
    db = connect(":memory:")
    migrate(db)
    columns = {row[1] for row in db.execute("PRAGMA table_info(draw_results)")}
    assert {"published_precision", "publish_evidence"} <= columns
    db.execute("DELETE FROM schema_migrations WHERE version = 78")
    assert migrate(db) == 79
    db.close()


def test_import_draw_results_resolves_precision_through_shared_extractor() -> None:
    """入库入口（API/uniform/源T 三个上游共用 import_draw_results）与存量重放同一
    提取函数：未带精度的输入落 local_first_seen_only；重复导入不因精度被判成更正；
    入口自带的精度与发布时刻原样保留。"""
    db = connect(":memory:")
    migrate(db)
    fixture_id = _seed_fixture(db, with_result=False)
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=fixture_id, home_goals=2, away_goals=0, source=uniform.SOURCE
            )
        ],
    )
    row = _row(db, fixture_id)
    assert row["published_precision"] == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY
    assert (row["published_at"], row["publish_evidence"]) == (None, None)
    # 同值重导（精度未带）：不抛「更正必须提供原因」，不写修订
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=fixture_id, home_goals=2, away_goals=0, source=uniform.SOURCE
            )
        ],
    )
    assert db.execute("SELECT count(*) FROM draw_result_revisions").fetchone()[0] == 0
    # 入口自带精度 + 发布时刻：尊重
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=fixture_id,
                home_goals=2,
                away_goals=0,
                source=uniform.SOURCE,
                published_precision="minute",
                published_at="2026-09-27T12:30:00+00:00",
                correction_reason="补源发布时刻",
            )
        ],
    )
    assert (
        _row(db, fixture_id)["published_precision"],
        _row(db, fixture_id)["published_at"],
    ) == (
        "minute",
        "2026-09-27T12:30:00+00:00",
    )
    with pytest.raises(ValueError):
        DrawResultInput(
            fixture_id=fixture_id,
            home_goals=2,
            away_goals=0,
            published_precision="hour",
        )
    db.close()


def test_correction_invalidates_evidence_and_keeps_first_seen(tmp_path: Path) -> None:
    """更正：证据引用属于被替换的版本 → 置空待重放；首见不变、精度保留；修订链的
    replacement 带精度；重放取新版本的一致观测，旧比分的观测不再算数。"""
    db = connect(":memory:")
    migrate(db)
    fixture_id = _seed_fixture(db, with_result=True)  # 2:0，源T 日页物化
    before = _row(db, fixture_id)
    rs_store.backfill_publish_time(
        db,
        [
            (
                fixture_id,
                2,
                0,
                False,
                None,
                "local_first_seen_only",
                '{"source_archive": "x"}',
            )
        ],
    )
    uniform.store_observations(
        db,
        [_obs(fixture_id=fixture_id, status="2", pool="Payout", score="2:0")],
        "2026-09-27T12:00:00+00:00",
    )
    import_draw_results(
        db,
        [
            DrawResultInput(
                fixture_id=fixture_id,
                home_goals=1,
                away_goals=1,
                source=srct.SRCT_PROVIDER,
                correction_reason="官方更正",
            )
        ],
    )
    after = _row(db, fixture_id)
    assert (after["home_goals"], after["away_goals"]) == (1, 1)
    assert after["publish_evidence"] is None
    assert after["first_seen_at"] == before["first_seen_at"]
    assert after["published_precision"] == "local_first_seen_only"
    revision = db.execute(
        "SELECT previous, replacement FROM draw_result_revisions"
    ).fetchone()
    assert '"published_precision"' in revision["replacement"]
    previous = json.loads(revision["previous"])  # 修订链原样保留旧版本的两列元数据
    assert json.loads(previous["publish_evidence"]) == {"source_archive": "x"}
    assert previous["published_precision"] == "local_first_seen_only"
    # 重放：新版本自己的观测（旧比分那条已派彩的观测不算）
    uniform.store_observations(
        db,
        [_obs(fixture_id=fixture_id, status="2", pool="", score="1:1")],
        "2026-09-28T12:00:00+00:00",
    )
    store = CorpusStore(tmp_path / "empty-corpus")
    try:
        item = draw_publish.audit_publish_times(
            db, store, draw_publish.load_draw_results(db)
        )[0]
    finally:
        store.close()
        db.close()
    evidence = item["proposed"]["evidence"]
    assert evidence["official_first_final_observed_at"] == "2026-09-28T12:00:00+00:00"
    assert "official_first_payout_observed_at" not in evidence


def test_backfill_publish_time_metadata_only_with_optimistic_guard(
    tmp_path: Path,
) -> None:
    """--apply：只动三列元数据（首见/created_at/修订表不动），幂等；事实列乐观核对
    挡住读后被更正的行；已有的非空发布时刻不被空值覆盖。"""
    settings = Settings(db_path=tmp_path / "face.db", corpus_root=tmp_path / "corpus")
    face = connect(settings.db_path)
    migrate(face)
    fixture_id = _seed_fixture(face, with_result=True)
    face.commit()
    before = dict(_row(face, fixture_id))
    face.close()
    _seed_corpus(tmp_path / "corpus")
    report = tasks.draw_results_publish_time_audit(apply=True, settings=settings)
    assert report["apply"] is True
    assert report["backfill"] == {"attempted": 1, "updated": 1, "unchanged": 0}
    face = connect(settings.db_path)
    after = dict(_row(face, fixture_id))
    assert after["published_precision"] == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY
    evidence = json.loads(after["publish_evidence"])
    assert evidence["source_page"]["key"] == "2026-09-27"
    for column in (
        "created_at",
        "first_seen_at",
        "home_goals",
        "away_goals",
        "void",
        "source",
    ):
        assert after[column] == before[column]
    assert face.execute("SELECT count(*) FROM draw_result_revisions").fetchone()[0] == 0
    face.close()
    again = tasks.draw_results_publish_time_audit(apply=True, settings=settings)
    assert again["backfill"] == {"attempted": 0, "updated": 0, "unchanged": 1}
    # 乐观核对：事实列对不上（读后被更正）不写；已有的非空发布时刻不被 NULL 覆盖
    face = connect(settings.db_path)
    stale = rs_store.backfill_publish_time(
        face, [(fixture_id, 9, 9, False, None, "day", "{}")]
    )
    assert stale == (1, 0)
    face.execute(
        "UPDATE draw_results SET published_at = ? WHERE fixture_id = ?",
        ("2026-09-27T13:00:00+00:00", fixture_id),
    )
    face.commit()
    face.close()
    kept = _apply_and_read(settings, fixture_id)
    assert kept["published_at"] == "2026-09-27T13:00:00+00:00"
    assert kept["published_precision"] == draw_publish.PRECISION_LOCAL_FIRST_SEEN_ONLY


def _apply_and_read(settings: Settings, fixture_id: int) -> dict[str, Any]:
    """跑一次 apply 后读回该行（已有非空发布时刻的行：时刻不动，精度/证据照落）。"""
    tasks.draw_results_publish_time_audit(apply=True, settings=settings)
    face = connect(settings.db_path)
    try:
        return dict(_row(face, fixture_id))
    finally:
        face.close()


def test_upsert_draw_result_preserves_evidence_on_metadata_only_update(
    tmp_path: Path,
) -> None:
    """仅更新元数据/重导同事实比分时保留 publish_evidence；改比分才清空。"""
    settings = Settings(db_path=tmp_path / "face.db", corpus_root=tmp_path / "corpus")
    face = connect(settings.db_path)
    migrate(face)
    fixture_id = _seed_fixture(face, with_result=True)
    face.commit()
    _seed_corpus(tmp_path / "corpus")
    face.close()
    tasks.draw_results_publish_time_audit(apply=True, settings=settings)

    face = connect(settings.db_path)
    before = dict(_row(face, fixture_id))
    assert before["publish_evidence"] is not None
    # 事实不变、仅 source / published_at 变动：保留 publish_evidence 与精度
    rs_store.upsert_draw_result(
        face,
        DrawResultInput(
            fixture_id=fixture_id,
            home_goals=before["home_goals"],
            away_goals=before["away_goals"],
            half_home_goals=before["half_home_goals"],
            half_away_goals=before["half_away_goals"],
            void=bool(before["void"]),
            source="manual",
            published_at="2026-09-27T14:00:00+00:00",
            correction_reason="metadata refresh",
        ),
    )
    face.commit()
    after_meta = dict(_row(face, fixture_id))
    assert after_meta["publish_evidence"] == before["publish_evidence"]
    assert after_meta["published_precision"] == before["published_precision"]

    # 实际比分更正：publish_evidence 必须清空
    rs_store.upsert_draw_result(
        face,
        DrawResultInput(
            fixture_id=fixture_id,
            home_goals=before["home_goals"] + 1,
            away_goals=before["away_goals"],
            half_home_goals=before["half_home_goals"],
            half_away_goals=before["half_away_goals"],
            void=bool(before["void"]),
            source="manual",
            published_at="2026-09-27T15:00:00+00:00",
            correction_reason="score fix",
        ),
    )
    face.commit()
    after_fix = dict(_row(face, fixture_id))
    assert after_fix["publish_evidence"] is None
    face.close()
