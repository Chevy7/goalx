"""15 项赛事硬验收审计（quant-data-repair）：纯计算口径测试（合成名，不读任何库）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from goalx_backend.data import coverage_types as ct
from goalx_backend.data.ingest.srct import ScheduleRow
from goalx_backend.data.jc_srct_identity import CatalogEvidence
from goalx_backend.evaluation import core15_coverage as cc

_KICK = datetime(2025, 10, 1, 20, 0)  # 北京 20:00 开球 → 名义停售 19:00


def _jc(match_id: str, league: str) -> cc.OfficialId:
    return cc.OfficialId(match_id=match_id, league_jc=league, last_change="2025-10-01")


def _catalog(sid: str | None, league_jc: str, league_srct: str, strict: int):
    """研究目录一行的判定用字段。"""
    return CatalogEvidence(
        match_id="x",
        sid=sid,
        league_jc=league_jc,
        league_srct=league_srct,
        last_change_date="2025-10-01",
        status="linked",
        cause=None,
        score_check="ok",
        strict=strict,
    )


def _inputs() -> cc.CoverageInputs:
    finished = {
        "A": ct.Member("英超", "2025-26", _KICK, "2025-10-01", "league"),
        "B": ct.Member("瑞超", "2025", _KICK, "2025-10-01", "league"),
        "C": ct.Member("瑞典超", "2025", _KICK, "2025-10-01", "league"),
    }
    prices = {
        "A": ct.PriceClock(datetime(2025, 9, 25, 12, 0), datetime(2026, 10, 2, 0, 0)),
        "C": ct.PriceClock(datetime(2025, 9, 28, 12, 0), datetime(2025, 9, 28, 12, 5)),
    }
    cat = {
        "jc1": _catalog("A", "英超", "英超", 1),
        "jc2": _catalog("B", "瑞超", "瑞超", 1),
        "jc3": _catalog("X", "英冠", "英冠附", 1),  # 源侧是附加赛阶段标签
        "jc5": _catalog("A", "英超", "英超", 0),
        "jc6": _catalog("NOPE", "英超", "英超", 1),
        "jc9": _catalog(None, "日职", "日职", 0),  # 15 项之外：不计
    }
    catalog = {key: replace(row, match_id=key) for key, row in cat.items()}
    face = cc.official_ids_from_catalog(catalog)
    schedule = [
        ("2025-09-30", ScheduleRow("B2", "瑞超", "1日20:00", "甲", "乙", None, "推迟")),
        ("2025-09-29", ScheduleRow("B2", "瑞超", "1日20:00", "甲", "乙", None, "推迟")),
        ("2025-10-01", ScheduleRow("A", "英超", "1日20:00", "甲", "乙", "0-0", "腰斩")),
        ("2025-10-01", ScheduleRow("Z9", "日职", "1日20:00", "甲", "乙", None, "推迟")),
    ]
    return cc.CoverageInputs(
        finished=finished,
        light={},
        prices=prices,
        catalog=catalog,
        jc_face=face,
        schedule=schedule,
        catalog_built_at="2026-11-29T08:21:10+00:00",
    )


def test_three_denominators_and_per_key_disposal() -> None:
    report = cc.build_core15_coverage(_inputs(), now=datetime(2026, 11, 29, 12, 0))
    out = report.to_dict()
    assert out["finished_sids"] == 3
    assert out["priced_sids"] == 2
    assert report.by_competition["英超"] == {
        "finished": 1,
        "priced": 1,
        "official_ids": 3,
        "official_confirmed": 1,
    }
    assert report.by_competition["瑞超"] == {
        "finished": 2,  # 「瑞超」与原标签「瑞典超」归一后同赛事
        "priced": 1,
        "official_ids": 1,
        "official_confirmed": 0,
    }
    assert report.official_reasons == {
        "identity_pending": 1,
        "phase_or_competition_to_validate": 1,
        "missing_deep_fixture": 1,
        "missing_source_t_pre_kick_1x2": 1,
        "confirmed_same_match_priced": 1,
    }
    assert report.official_ids == 5  # 15 项之外的日职不计
    # C 两口径都在锚前；A 只有源时钟在锚前（本机观测晚于锚）；B 无价
    assert report.nominal_stop == {"both": 1, "source_clock_only": 1, "neither": 1}
    assert report.catalog_built_at == "2026-11-29T08:21:10+00:00"


def test_nonfinished_members_are_part_of_the_schedule_denominator() -> None:
    report = cc.build_core15_coverage(_inputs())
    assert report.nonfinished == {
        "推迟|later_finished=False": 1,  # 未核销的推迟场=母体真缺
        "腰斩|later_finished=True": 1,  # 中止后同 sid 完赛（行政/重赛）→ 已核销
    }
    members = sorted(
        (g["sid"], g["status"], g["later_finished"], g["page_day"])
        for g in report.gaps
        if g["key"] == "nonfinished"
    )
    assert members == [
        ("A", "腰斩", True, "2025-10-01"),
        ("B2", "推迟", False, "2025-09-29"),  # 同场多日页取最早；范围外日职行不计
    ]


def test_sid_gaps_name_the_reason() -> None:
    report = cc.build_core15_coverage(_inputs())
    sid_gaps = {(g["sid"], g["reason"]) for g in report.gaps if g["key"] == "sid"}
    assert sid_gaps == {("B", "no_silver_rows")}


def test_empty_inputs_report_zeroes_not_errors() -> None:
    report = cc.build_core15_coverage(cc.CoverageInputs({}, {}, {}, {}, [], []))
    out = report.to_dict()
    assert out["finished_sids"] == 0
    assert out["official_ids"] == 0
    assert out["nonfinished"] == {}
    assert out["gap_rows"] == 0
