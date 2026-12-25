"""已持有项盘点测试（quant-data-repair 票 04/05）：日页盘口列、逐键分类、端点三态。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import held_audit as ha
from goalx_backend.data.ingest import srct

KICKOFF = datetime(2026, 9, 27, 3, 0)  # 北京 naive 墙钟
BEFORE = datetime(2026, 9, 26, 18, 0, tzinfo=UTC)  # 开球前观测
AFTER = datetime(2026, 9, 28, 18, 0, tzinfo=UTC)  # 开球后观测

_OLD_ROW = (
    "<tr height=18 align=center><td>瑞典超</td><td>27日03:00</td>"
    "<td class=style1>完</td><td align=right>主队</td>"
    "<td><font color=blue>2</font>-<font color=red>0</font></td>"
    "<td align=left>客队</td><td>1-0</td><td style='color:#bb0000;'>半/一</td><td>2.5/3</td>"  # noqa: E501 合成样本整行/整段 SQL
    "<td align=left><a href=javascript: onclick='analysis(2790001)'>析</a></td></tr>"
)
_NEW_ROW = (
    "<tr height=18 align=center id='tr1_1'><td bgcolor=#666666>瑞超</td><td>27日05:00</td>"  # noqa: E501 合成样本整行/整段 SQL
    "<td class=style1>完</td><td align=right>主队乙</td>"
    "<td><font color=blue>1</font>-<font color=red>1</font></td><td align=left>客队乙</td>"  # noqa: E501 合成样本整行/整段 SQL
    "<td>0-0</td><td id='hdp_1' val='-0.5'>半球</td><td id='ou_1' val=''> </td>"
    "<td class='icons2'><a href=javascript: onclick='analysis(2790002)'>析</a></td></tr>"  # noqa: E501 合成样本整行/整段 SQL
)
_DAY_PAGE = f"<html><table>{_OLD_ROW}{_NEW_ROW}</table></html>".encode("gb18030")


def test_parse_day_page_lines_both_page_generations() -> None:
    """亚让/进球数列两代页面同位：旧页取文字，新页取 val（空 val=源站未给线）。"""
    lines = {
        line.sid: line
        for line in srct.parse_day_page_lines(_DAY_PAGE.decode("gb18030"))
    }
    assert lines["2790001"] == srct.DayLine("2790001", "半/一", "2.5/3", "完", "2-0")
    assert lines["2790002"] == srct.DayLine("2790002", "-0.5", "", "完", "1-1")


def _detail(
    *,
    observed_at: datetime = BEFORE,
    tech_rows: int = 12,
    events: int = 8,
    starters: bool = True,
    has_xg: bool = True,
    xg_home: float | None = 1.20,
    xg_away: float | None = 0.80,
    static: bool = True,
) -> ha.DetailRow:
    return ha.DetailRow(
        observed_at, tech_rows, events, starters, has_xg, xg_home, xg_away, static
    )


def _all_raw() -> set[str]:
    return set(ha.RAW_DATASETS)


def _verdicts(ev: ha.HeldEvidence) -> dict[tuple[str, str], str]:
    return {
        (str(row["dataset"]), str(row["key"])): str(row["class"])
        for row in ha.classify_sid("2790001", "瑞超", "2026", ev)
    }


def test_classify_promoted_post_match_and_time_gate() -> None:
    """开球前取到的分析/名单/场地=转正；技统/事件/xG/比分按性质只供赛后；
    盘口进银层即转正（初盘是源时钟事实）。"""
    verdicts = _verdicts(
        ha.HeldEvidence(
            kickoff=KICKOFF,
            in_universe=True,
            catalog=(KICKOFF, "2026-09-20", True),
            analysis=(BEFORE, True),
            detail=_detail(),
            xg=(True, 1.21, 0.79),  # 与详情页 xG 相差在阈内
            quotes={"ah", "ou"},
            raw=_all_raw(),
            bronze=_all_raw(),
        )
    )
    assert verdicts == {
        ("day_catalog", "schedule"): ha.HELD_PROMOTED,
        ("day_catalog", "goals"): ha.HELD_POST_MATCH_ONLY,
        ("match_analysis", "analysis"): ha.HELD_PROMOTED,
        ("match_detail", "venue"): ha.HELD_PROMOTED,
        ("match_detail", "lineup"): ha.HELD_PROMOTED,
        ("match_detail", "tech"): ha.HELD_POST_MATCH_ONLY,
        ("match_detail", "events"): ha.HELD_POST_MATCH_ONLY,
        ("match_detail", "xg"): ha.HELD_POST_MATCH_ONLY,
        ("market_quote", "ah"): ha.HELD_PROMOTED,
        ("market_quote", "ou"): ha.HELD_PROMOTED,
        ("xg_observation", "xg"): ha.HELD_POST_MATCH_ONLY,
    }
    # 取数不早于开球：分析页=赛后状态，名单=终版名单，场地=赛前用途不可用
    late = _verdicts(
        ha.HeldEvidence(
            kickoff=KICKOFF,
            in_universe=True,
            catalog=(KICKOFF, "2026-09-20", True),
            analysis=(AFTER, True),
            detail=_detail(observed_at=AFTER),
            quotes={"ah"},
            raw=_all_raw(),
            bronze=_all_raw(),
        )
    )
    assert late[("match_analysis", "analysis")] == ha.HELD_POST_MATCH_ONLY
    assert late[("match_detail", "lineup")] == ha.HELD_POST_MATCH_ONLY
    assert late[("match_detail", "venue")] == ha.HELD_POST_MATCH_ONLY
    assert late[("market_quote", "ou")] == ha.HELD_UNPARSED


def test_classify_unparsed_conflict_missing_raw() -> None:
    """缺原件/未解析（bronze 缺行 vs silver 无行 vs 页无内容）/有冲突（开球两源不一致、
    两处 xG 不一致）各一例；轻量补集成员只盘赛程目录。"""
    verdicts = _verdicts(
        ha.HeldEvidence(
            kickoff=KICKOFF,
            in_universe=True,
            catalog=(datetime(2026, 9, 27, 5, 0), "2026-09-20", False),
            analysis=None,
            detail=_detail(tech_rows=0, events=0, starters=False, static=False),
            xg=(True, 2.50, 0.10),  # 与详情页 1.20/0.80 不一致
            quotes={"ah"},
            raw={"match_analysis", "match_detail", "match_stats", "asian_odds"},
            bronze={"match_detail", "asian_odds", "match_stats"},
        )
    )
    assert verdicts == {
        ("day_catalog", "schedule"): ha.HELD_CONFLICT,
        ("day_catalog", "goals"): ha.HELD_CONFLICT,
        ("match_analysis", "analysis"): ha.HELD_UNPARSED,
        ("match_detail", "venue"): ha.HELD_UNPARSED,
        ("match_detail", "lineup"): ha.HELD_UNPARSED,
        ("match_detail", "tech"): ha.HELD_UNPARSED,
        ("match_detail", "events"): ha.HELD_UNPARSED,
        ("match_detail", "xg"): ha.HELD_POST_MATCH_ONLY,
        ("market_quote", "ah"): ha.HELD_PROMOTED,
        ("market_quote", "ou"): ha.HELD_MISSING_RAW,
        ("xg_observation", "xg"): ha.HELD_CONFLICT,
    }
    details = {
        (str(row["dataset"]), str(row["key"])): str(row["detail"])
        for row in ha.classify_sid(
            "2790001",
            "瑞超",
            "2026",
            ha.HeldEvidence(
                kickoff=KICKOFF,
                in_universe=True,
                raw={"match_analysis", "asian_odds"},
                bronze={"asian_odds"},
            ),
        )
    }
    assert details[("match_analysis", "analysis")].startswith("bronze 缺行")
    assert details[("market_quote", "ah")] == "silver 无行"
    light = ha.classify_sid(
        "2790009",
        "瑞超",
        "",
        ha.HeldEvidence(
            kickoff=KICKOFF, in_universe=False, catalog=(KICKOFF, "2026-09-20", True)
        ),
    )
    assert [(row["dataset"], row["key"]) for row in light] == [
        ("day_catalog", "schedule"),
        ("day_catalog", "goals"),
    ]


def test_summarize_and_missing_raw_rows() -> None:
    keys = ha.classify_sid(
        "2790001",
        "瑞超",
        "2026",
        ha.HeldEvidence(
            kickoff=KICKOFF, in_universe=True, catalog=(KICKOFF, "d", False)
        ),
    )
    summary = ha.summarize_held(keys, 1, _faces())
    assert summary["population"] == 1
    assert summary["keys"] == len(keys)
    # 分析 1 + 详情 5 + 盘口 2 + xG 1
    assert summary["by_class"][ha.HELD_MISSING_RAW] == 9
    assert summary["by_dataset"]["market_quote"] == {ha.HELD_MISSING_RAW: 2}
    missing = ha.missing_raw_rows(keys)
    assert [(row["dataset"], row["key"], row["endpoint"]) for row in missing] == [
        ("match_analysis", "analysis", "match_analysis"),
        ("match_detail", "venue", "match_detail"),
        ("match_detail", "lineup", "match_detail"),
        ("match_detail", "tech", "match_detail"),
        ("match_detail", "events", "match_detail"),
        ("match_detail", "xg", "match_detail"),
        ("market_quote", "ah", "asian_odds"),
        ("market_quote", "ou", "over_down"),
        ("xg_observation", "xg", "match_stats"),
    ]


def test_endpoint_states_and_reconciliation() -> None:
    """端点三态：[日页声明, 原件, bronze, 银层]；链路断点计数；与冻结缺项数对账。"""
    faces = _faces()
    # a：亚盘/大小链路完整；b：只有大小的原件与 bronze（银层未解析）；c：什么都没有
    faces.raw = {"asian_odds": {"a"}, "over_down": {"a", "b"}, "match_detail": {"a"}}
    faces.bronze = {"asian_odds": {"a"}, "over_down": {"a", "b"}, "match_detail": {"a"}}
    faces.quotes = {"a": {"ah", "ou"}}
    faces.detail = {"a": _detail(tech_rows=5)}
    lines = {
        "a": srct.DayLine("a", "0.5", "2.5", "完", "1-0"),
        "b": srct.DayLine("b", "", "3", "完", "0-0"),
    }
    population = {
        "a": ("瑞超", "2026", KICKOFF),
        "b": ("瑞超", "2026", KICKOFF),
        "c": ("瑞超", "2026", KICKOFF),
    }
    states = {
        str(row["sid"]): row for row in ha.endpoint_states(population, lines, faces)
    }
    assert states["a"]["ah"] == [1, 1, 1, 1]
    assert states["a"]["stats"] == [None, 1, 1, 1]
    assert states["b"]["ah"] == [0, 0, 0, 0]  # 日页未给线，端点也无原件
    assert states["b"]["ou"] == [1, 1, 1, 0]  # 有原件有 bronze，银层未解析
    assert states["c"] == {
        "sid": "c",
        "competition": "瑞超",
        "season": "2026",
        "kickoff": KICKOFF.isoformat(),
        "ah": [None, 0, 0, 0],
        "ou": [None, 0, 0, 0],
        "stats": [None, 0, 0, 0],
        "xg": [None, 0, 0, 0],
        "day_status": None,
        "lines": None,
    }
    report = ha.summarize_endpoints(list(states.values()), "瑞超", expected_missing=2)
    endpoints = report["endpoints"]
    assert endpoints is not None
    ah = endpoints["ah"]
    assert (ah["declared"], ah["with_day_line"], ah["raw"], ah["silver"]) == (
        1,
        2,
        1,
        1,
    )
    assert ah["chain"] == {"silver": 1, "no_raw": 2}
    assert ah["patterns"] == {"1111": 1, "0000": 1, "-000": 1}
    assert (ah["silver_missing"], ah["reconciled"]) == (2, True)
    assert endpoints["ou"]["chain"] == {
        "silver": 1,
        "bronze_without_silver": 1,
        "no_raw": 1,
    }
    stats_cell = endpoints["stats"]
    assert (stats_cell["declared"], stats_cell["silver_missing"]) == (0, 2)
    without = ha.summarize_endpoints([], "瑞超", None)["endpoints"]
    assert without is not None
    assert "reconciled" not in without["ah"]


def _faces() -> ha.CorpusFaces:
    return ha.CorpusFaces(
        catalog={},
        analysis={},
        detail={},
        xg={},
        quotes={},
        raw={},
        bronze={},
        bronze_fresh=dict.fromkeys(ha.RAW_DATASETS, True),
    )


def _copy(con: Any, sql: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"COPY ({sql}) TO '{path.as_posix()}' (FORMAT PARQUET)")


def _seed_corpus(root: Path) -> None:
    """合成语料：完赛语料两场（2790001 原件齐、开球前取数；2790002 只有分析页原件）
    + 轻量补集一场（2790009，只在目录里）。列集与生产银层同名（查询按列名取）。"""
    con = ha.open_duck(root)
    silver = root / "silver" / "srct"

    def copy(sql: str, rel: str) -> None:
        path = silver / rel / "data.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"COPY ({sql}) TO '{path.as_posix()}' (FORMAT PARQUET)")

    copy(
        "SELECT '2790001' AS sid, '瑞超' AS league, TIMESTAMP '2026-09-27 03:00:00' AS kickoff,"  # noqa: E501 合成样本整行/整段 SQL
        " '主队' AS home, '客队' AS away, 2::SMALLINT AS home_goals, 0::SMALLINT AS away_goals,"  # noqa: E501 合成样本整行/整段 SQL
        " NULL::VARCHAR AS stage, '2026-09-27' AS day"
        " UNION ALL SELECT '2790002', '瑞超', TIMESTAMP '2026-09-27 05:00:00', '主队乙',"  # noqa: E501 合成样本整行/整段 SQL
        " '客队乙', 1::SMALLINT, 1::SMALLINT, NULL, '2026-09-27'",
        "fixture_universe/season=2026/competition=瑞超",
    )
    copy(
        "SELECT * FROM (VALUES"
        " ('2790001', '瑞典超', TIMESTAMP '2026-09-27 03:00:00', '主队', '客队', 2, 0,"
        "  '2026-09-20'),"
        " ('2790002', '瑞超', TIMESTAMP '2026-09-27 05:00:00', '主队乙', '客队乙', 1, 1,"  # noqa: E501 合成样本整行/整段 SQL
        "  '2026-09-21'),"
        " ('2790009', '瑞超', TIMESTAMP '2026-09-27 09:00:00', '主队丙', '客队丙', 3, 0,"  # noqa: E501 合成样本整行/整段 SQL
        "  '2026-09-22')"
        ") AS t(sid, league, kickoff, home, away, home_goals, away_goals, first_day)",
        "day_catalog",
    )
    copy(
        "SELECT sid, observed_at, recent_home, 1::SMALLINT AS recent_away,"
        " 1::SMALLINT AS h2h, 1::SMALLINT AS odds_compare_asian,"
        " 1::SMALLINT AS odds_compare_eu, 1::SMALLINT AS standings_home,"
        " 1::SMALLINT AS standings_away, 1::SMALLINT AS future_home,"
        " 1::SMALLINT AS future_away FROM (VALUES"
        " ('2790001', TIMESTAMPTZ '2026-09-26 18:00:00+08', 6),"
        " ('2790002', TIMESTAMPTZ '2026-10-01 18:00:00+08', 6)"
        ") AS t(sid, observed_at, recent_home)",
        "match_analysis",
    )
    copy(
        "SELECT sid, observed_at, 12::SMALLINT AS tech_rows, 8::SMALLINT AS events,"
        " 11::SMALLINT AS home_starters, 11::SMALLINT AS away_starters, FALSE AS has_xg,"  # noqa: E501 合成样本整行
        " NULL::DOUBLE AS xg_home, NULL::DOUBLE AS xg_away, '球场' AS venue,"
        " '' AS referee, '' AS home_coach, '' AS away_coach FROM (VALUES"
        " ('2790001', TIMESTAMPTZ '2026-09-26 18:00:00+08')"
        ") AS t(sid, observed_at)",
        "match_detail",
    )
    copy(
        "SELECT '2790001' AS sid, FALSE AS has_xg, NULL::DOUBLE AS xg_home,"
        " NULL::DOUBLE AS xg_away",
        "xg_observation/season=2026/competition=瑞超",
    )
    copy(
        "SELECT '2790001' AS sid, 'ah' AS market",
        "market_quote/season=2026/competition=瑞超",
    )
    con.close()
    store = CorpusStore(root)
    try:
        for dataset in ("match_analysis", "match_detail", "match_stats", "asian_odds"):
            store.ingest_raw("srct", dataset, "2790001", b"{}", ext=".html")
        store.ingest_raw("srct", "match_analysis", "2790002", b"{}", ext=".html")
        store.ingest_raw("srct", "day_page", "2026-09-27", _DAY_PAGE, ext=".htm")
        # bronze：只有详情页落了行（其余 raw 未解析——bronze 缺行）
        store.append_bronze(
            "srct",
            "match_detail",
            [
                {
                    "provider": "srct",
                    "dataset": "match_detail",
                    "sid": "2790001",
                    "fetched_at": "2026-09-26T18:00:00+00:00",
                    "parser_version": srct.BRONZE_VERSIONS["match_detail"],
                    "raw_sha": "x",
                    "payload": {},
                }
            ],
        )
    finally:
        store.close()


def test_load_faces_and_classify_on_synthetic_corpus(tmp_path: Path) -> None:
    """读口→分类端到端：范围外赛事不进母体；raw 拍键剥后缀；bronze 走同步的索引；
    日页盘口列按「完」页取；三份清单落盘。"""
    root = tmp_path / "corpus"
    _seed_corpus(root)
    settings = Settings(db_path=tmp_path / "face.db", corpus_root=root)
    report = tasks.srct_held_classify(out_dir=tmp_path / "out", settings=settings)
    assert report["population"] == 3  # 两场完赛 + 一场轻量补集
    keys = [
        json.loads(line)
        for line in (tmp_path / "out" / "held-classification.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    got = {(row["sid"], row["dataset"], row["key"]): row["class"] for row in keys}
    assert got[("2790001", "match_analysis", "analysis")] == ha.HELD_PROMOTED
    assert got[("2790001", "match_detail", "venue")] == ha.HELD_PROMOTED
    assert got[("2790001", "match_detail", "lineup")] == ha.HELD_PROMOTED
    assert got[("2790001", "match_detail", "xg")] == ha.HELD_UNPARSED  # 页无 xG
    assert got[("2790001", "market_quote", "ah")] == ha.HELD_PROMOTED
    assert got[("2790001", "market_quote", "ou")] == ha.HELD_MISSING_RAW
    assert got[("2790001", "xg_observation", "xg")] == ha.HELD_UNPARSED
    assert got[("2790002", "match_analysis", "analysis")] == ha.HELD_POST_MATCH_ONLY
    assert got[("2790002", "match_detail", "tech")] == ha.HELD_MISSING_RAW
    assert [key for key in got if key[0] == "2790009"] == [
        ("2790009", "day_catalog", "schedule"),
        ("2790009", "day_catalog", "goals"),
    ]
    assert all(faces for faces in report["bronze_index_fresh"].values())
    missing = [
        json.loads(line)
        for line in (tmp_path / "out" / "held-missing.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert ("2790001", "over_down") in {
        (row["sid"], row["endpoint"]) for row in missing
    }

    census = tasks.srct_endpoint_census(
        competition="瑞超",
        out=tmp_path / "ep.json",
        expected_missing=1,
        settings=settings,
    )
    ah = census["endpoints"]["ah"]  # type: ignore[index]
    assert (census["population"], ah["declared"], ah["with_day_line"]) == (2, 2, 2)
    assert ah["patterns"] == {"1101": 1, "1000": 1}
    assert ah["reconciled"] is True
    ou = census["endpoints"]["ou"]  # type: ignore[index]
    assert (ou["declared"], ou["silver_missing"]) == (1, 2)
    assert (tmp_path / "ep.jsonl").exists()


def test_silver_loaders_tolerate_missing_dataset(tmp_path: Path) -> None:
    """语料树里还没有某个银层数据集（新树/首夜前）：读口按空面处理，不炸整次盘点。"""
    con = ha.open_duck(tmp_path)
    missing = (tmp_path / "nope" / "**" / "*.parquet").as_posix()
    try:
        assert ha.load_xg(con, missing) == {}
        assert ha.load_quote_markets(con, missing) == {}
        assert ha.load_catalog_scope(con, missing) == {}
    finally:
        con.close()
