"""研究目录逐项处置读口（quant-data-repair 票 02 第三批）：非 strict 处置 + 阶段复核。

夹具=内存研究库（直写 jc_srct_catalog 行）+ 内存 day_catalog；断言外部可读的
处置类别、待核原因、候选证据与 v10 判定重放。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import duckdb
import pytest

from goalx_backend import db
from goalx_backend.data import jc_srct_dispositions as dsp
from goalx_backend.data import jc_srct_identity as ib

BUILT = "2017-06-01T00:00:00+00:00"
AS_OF = "2017-06-01"


def make_duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE day_catalog (
            sid VARCHAR, league VARCHAR, kickoff TIMESTAMP, home VARCHAR,
            away VARCHAR, home_goals SMALLINT, away_goals SMALLINT,
            stage VARCHAR, day VARCHAR, first_day VARCHAR, appearances INTEGER
        )
        """
    )
    return con


def seed(
    con: duckdb.DuckDBPyConnection,
    sid: str,
    *,
    league: str,
    kickoff: str,
    home: str,
    away: str,
    hg: int | None = 2,
    ag: int | None = 0,
    stage: str | None = "league",
) -> None:
    day = kickoff[:10]
    con.execute(
        "INSERT INTO day_catalog VALUES (?, ?, ?::TIMESTAMP, ?, ?, ?, ?, ?, ?, ?, 1)",
        [sid, league, kickoff, home, away, hg, ag, stage, day, day],
    )


def face(
    rconn: sqlite3.Connection,
    match_id: str,
    *,
    league: str,
    home: str = "甲队",
    away: str = "乙队",
    last: str = "2017-05-29",
    status: str = "miss",
    cause: str | None = None,
    strict: int | None = None,
    sid: str | None = None,
    league_srct: str | None = None,
    method: str | None = None,
    tier: str | None = None,
    kickoff_date: str | None = None,
    score_check: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    rconn.execute(
        """
        INSERT INTO jc_srct_catalog (
            jc_match_id, sid, league_jc, league_srct, season, home_jc, away_jc,
            home_srct, away_srct, last_change_date, kickoff_date, method, tier,
            status, cause, score_check, strict, meta, built_at)
        VALUES (?, ?, ?, ?, '2016-17', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            match_id,
            sid,
            league,
            league_srct or ib.league_targets(league)[0],
            home,
            away,
            home if sid else None,
            away if sid else None,
            last,
            kickoff_date,
            method,
            tier,
            status,
            cause,
            score_check,
            strict,
            json.dumps(meta or {}, ensure_ascii=False),
            BUILT,
        ),
    )


def final(
    match_id: str, *, status: str = "2:0", settled: bool = True, void: bool = False
) -> ib.OfficialFinal:
    home = away = None
    if ":" in status and not void:
        home, away = (int(part) for part in status.split(":"))
    return ib.OfficialFinal(match_id, home, away, void, settled, status)


def by_id(rows: list[dsp.Disposition]) -> dict[str, dsp.Disposition]:
    return {row.jc_match_id: row for row in rows}


def test_dispositions_empty_face_and_counts() -> None:
    rconn = db.connect_research(":memory:")
    assert dsp.catalog_dispositions(rconn, None) == []
    assert dsp.disposition_counts([]) == dict.fromkeys(dsp.DISPOSITIONS, 0)
    assert dsp.phase_review(rconn, None) == []
    assert dsp.phase_review_counts([])["by_verdict"] == dict.fromkeys(
        dsp.PHASE_VERDICTS, 0
    )
    rconn.close()


def test_dispositions_cover_every_category() -> None:
    """每类处置各一例：证据来自官方 ID 的名字/日期、源T 日页行与登记表。"""
    rconn = db.connect_research(":memory:")
    con = make_duck()
    # 撤回维持
    face(rconn, "9001", league="英超", cause="adjudication_withdrawn")
    # 已链非 strict：登记表内、无效场次 → v10 转 strict
    face(
        rconn,
        "9002",
        league="欧预赛",
        home="比利时",
        away="瑞典",
        last="2023-10-16",
        status="linked",
        sid="2364877",
        league_srct="欧洲杯",
        method="name_window",
        tier="tier2",
        kickoff_date="2023-10-17",
        score_check="unavailable",
        strict=0,
        meta={"league_free": True},
    )
    seed(
        con,
        "2364877",
        league="欧洲杯",
        kickoff="2023-10-17 02:45:00",
        home="比利时",
        away="瑞典",
        hg=1,
        ag=1,
    )
    # 已链非 strict：登记表内、比分不符 → 待核
    face(
        rconn,
        "9003",
        league="欧预赛",
        home="法国",
        away="荷兰",
        last="2023-10-13",
        status="linked",
        sid="2364878",
        league_srct="欧洲杯",
        method="name_day",
        tier="tier1",
        kickoff_date="2023-10-13",
        score_check="mismatch",
        strict=0,
        meta={"league_free": True},
    )
    seed(
        con,
        "2364878",
        league="欧洲杯",
        kickoff="2023-10-13 20:45:00",
        home="法国",
        away="荷兰",
        hg=2,
        ag=1,
    )
    # 已链非 strict：表外（瑞超↔瑞典女超）→ v10 降待裁
    face(
        rconn,
        "9004",
        league="瑞超",
        home="哈马比女足",
        away="马尔默女足",
        last="2017-05-20",
        status="linked",
        sid="900004",
        league_srct="瑞典女超",
        method="name_day",
        tier="tier1",
        kickoff_date="2017-05-20",
        score_check="unavailable",
        strict=0,
        meta={"league_free": True},
    )
    seed(
        con,
        "900004",
        league="瑞典女超",
        kickoff="2017-05-20 19:00:00",
        home="哈马比女足",
        away="马尔默女足",
    )
    # miss + 登记表内阶段行（中立场同序、位移 0、比分相符）→ 阶段族探针成链
    face(
        rconn,
        "9005",
        league="英冠",
        home="布伦特福德",
        away="斯旺西",
        last="2017-05-29",
        cause="league_day_empty",
    )
    seed(
        con,
        "2019972",
        league="英冠附",
        kickoff="2017-05-29 22:00:00",
        home="布伦特福德(中)",
        away="斯旺西",
    )
    # miss + 候选只在表外标签下 → 跨标签待裁
    face(
        rconn,
        "9006",
        league="瑞超",
        home="北队",
        away="南队",
        last="2017-05-29",
        cause="name_unresolved",
    )
    seed(
        con,
        "920006",
        league="挪威杯",
        kickoff="2017-05-29 19:00:00",
        home="北队",
        away="南队",
    )
    # miss + 同赛事两个候选 → 待裁
    face(
        rconn,
        "9007",
        league="英超",
        home="东队",
        away="西队",
        last="2017-05-29",
        cause="name_unresolved",
    )
    for sid, day in (("920007", "2017-05-29"), ("920008", "2017-05-30")):
        seed(
            con,
            sid,
            league="英超",
            kickoff=f"{day} 19:00:00",
            home="东队",
            away="西队",
        )
    # miss + 同赛事只对上一侧 → 别名待补（建议对）
    face(
        rconn,
        "9008",
        league="英超",
        home="甲队",
        away="乙队旧名",
        last="2017-05-29",
        cause="name_unresolved",
    )
    seed(
        con,
        "920009",
        league="英超",
        kickoff="2017-05-29 19:00:00",
        home="甲队",
        away="乙队新名",
    )
    # miss + 无候选：无效场次 / 待源窗内 / 真缺源
    face(rconn, "9009", league="英超", home="队丙", away="队丁", cause="league_absent")
    face(
        rconn,
        "9010",
        league="英超",
        home="队戊",
        away="队己",
        last="2017-05-31",
        cause="league_absent",
    )
    face(
        rconn,
        "9011",
        league="英超",
        home="队庚",
        away="队辛",
        cause="league_absent",
    )

    rows = dsp.catalog_dispositions(
        rconn,
        con,
        finals={
            "9002": final("9002", status="无效场次", settled=False, void=True),
            "9005": final("9005", status="2:0"),
            "9009": final("9009", status="无效场次", settled=False, void=True),
        },
        as_of=AS_OF,
    )
    got = by_id(rows)
    assert [row.jc_match_id for row in rows] == sorted(got)  # 定序
    assert dsp.disposition_counts(rows) == {
        "resolved_by_v10": 2,
        "linked_candidate_pending": 1,
        "epoch_conflict": 0,
        "void_or_cancelled": 1,
        "source_missing": 1,
        "alias_needed": 1,
        "multi_candidate": 1,
        "withdrawn_kept": 1,
        "cross_label_unverified": 2,
        "wider_window_candidate": 0,
        "awaiting_source": 1,
        "other": 0,
    }
    assert got["9001"].pending_reason.startswith("人工裁决撤回链")
    void_link = got["9002"]
    assert (void_link.category, void_link.v10["strict"], void_link.official) == (
        dsp.DISP_RESOLVED_BY_V10,
        1,
        {"status": "无效场次", "settled": False, "void": True, "score": "无效场次"},
    )
    assert (void_link.v10["family_relation"], void_link.v10["cross_label"]) == (
        "qualifier",
        True,
    )
    assert got["9003"].category == dsp.DISP_LINKED_CANDIDATE
    demoted = got["9004"]
    assert (demoted.category, demoted.v10["family_reason"]) == (
        dsp.DISP_CROSS_LABEL,
        "unregistered",
    )
    probe = got["9005"]
    assert (probe.category, probe.v10) == (
        dsp.DISP_RESOLVED_BY_V10,
        {"probe": "stage_family", "strict": 1},
    )
    (cand,) = probe.candidates
    assert (cand["sid"], cand["league"], cand["drift_days"], cand["score_agrees"]) == (
        "2019972",
        "英冠附",
        0,
        True,
    )
    assert probe.league_window == {
        "rows": 1,
        "by_league": {"英冠附": 1},  # 英冠本身在窗内没有行——v8 判 league_day_empty
        "days": ["2017-05-29"],
    }
    assert got["9006"].category == dsp.DISP_CROSS_LABEL
    assert got["9007"].category == dsp.DISP_MULTI
    alias = got["9008"]
    assert (alias.category, alias.suggestions) == (
        dsp.DISP_ALIAS_NEEDED,
        [{"jc_name": "乙队旧名", "srct_name": "乙队新名", "sid": "920009"}],
    )
    assert got["9009"].category == dsp.DISP_VOID
    assert got["9010"].category == dsp.DISP_AWAITING_SOURCE
    missing = got["9011"]
    assert (missing.category, missing.candidates) == (dsp.DISP_SOURCE_MISSING, [])
    json.dumps([row.as_dict() for row in rows], ensure_ascii=False)  # JSONL 可落盘
    rconn.close()
    con.close()


def test_dispositions_without_duck_still_name_the_reason() -> None:
    """不给源T 目录：没有候选证据，类别按「无候选」走，待核原因照写。"""
    rconn = db.connect_research(":memory:")
    face(rconn, "9101", league="英超", home="队丙", away="队丁", cause="league_absent")
    rows = dsp.catalog_dispositions(
        rconn, None, finals={"9101": final("9101", void=True)}, as_of=AS_OF
    )
    (row,) = rows
    assert (row.category, row.candidates, row.league_window) == (
        dsp.DISP_VOID,
        [],
        {"rows": 0, "by_league": {}, "days": []},
    )
    rconn.close()


def test_linked_league_free_beyond_the_epoch_is_named() -> None:
    """已链非 strict、登记表内、但兜底候选开球日距末次变价 4 天：纪元冲突
    （v9/v10 都不落链），不算 v10 解决。"""
    rconn = db.connect_research(":memory:")
    con = make_duck()
    face(
        rconn,
        "9201",
        league="欧预赛",
        home="甲队",
        away="乙队",
        last="2017-05-26",
        status="linked",
        sid="2364877",
        league_srct="欧洲杯",
        method="name_window",
        tier="tier2",
        kickoff_date="2017-05-30",
        score_check="unavailable",
        strict=0,
        meta={"league_free": True},
    )
    seed(
        con,
        "2364877",
        league="欧洲杯",
        kickoff="2017-05-30 20:45:00",
        home="甲队",
        away="乙队",
    )
    (row,) = dsp.catalog_dispositions(rconn, con, as_of=AS_OF)
    assert row.category == dsp.DISP_EPOCH_CONFLICT
    rconn.close()
    con.close()


def test_phase_review_judges_stage_attribution() -> None:
    """阶段复核：登记表内阶段（stage）/ 词表内阶段（vocab）归范围内；两侧都是
    范围内赛事却不同赛事=待裁；源T 标签属范围外赛事=范围外；字面相同或竞彩
    赛事不在 15 项的不进复核；``jc_ids`` 只复核指定官方 ID。"""
    rconn = db.connect_research(":memory:")
    con = make_duck()
    linked = {"status": "linked", "strict": 1, "method": "name_day", "tier": "tier1"}
    face(
        rconn,
        "9301",
        league="英冠",
        home="甲队",
        away="乙队",
        last="2017-05-14",
        sid="93001",
        league_srct="英冠附",
        kickoff_date="2017-05-14",
        score_check="ok",
        meta={"league_free": True, "orientation_swap": True},
        **linked,
    )
    seed(
        con,
        "93001",
        league="英冠附",
        kickoff="2017-05-14 21:00:00",
        home="乙队(中)",
        away="甲队",
    )
    face(
        rconn,
        "9302",
        league="比甲",
        home="丙队",
        away="丁队",
        last="2017-05-14",
        sid="93002",
        league_srct="比甲附",
        kickoff_date="2017-05-14",
        score_check="ok",
        **linked,
    )
    seed(
        con,
        "93002",
        league="比甲附",
        kickoff="2017-05-14 02:30:00",
        home="丙队",
        away="丁队",
    )
    face(
        rconn,
        "9303",
        league="英超",
        home="戊队",
        away="己队",
        last="2017-05-14",
        sid="93003",
        league_srct="英冠",
        kickoff_date="2017-05-14",
        **linked,
    )
    face(
        rconn,
        "9304",
        league="英超",
        home="庚队",
        away="辛队",
        last="2017-05-14",
        sid="93004",
        league_srct="英联杯",
        kickoff_date="2017-05-14",
        **linked,
    )
    face(
        rconn,
        "9305",
        league="英超",
        home="壬队",
        away="癸队",
        last="2017-05-14",
        sid="93005",
        league_srct="英超",
        **linked,
    )  # 字面相同：不进复核
    face(
        rconn,
        "9306",
        league="韩职",
        home="子队",
        away="丑队",
        last="2017-12-03",
        sid="93006",
        league_srct="韩K联附",
        kickoff_date="2017-12-03",
        **linked,
    )  # 竞彩赛事不在 15 项：不进复核

    rows = dsp.phase_review(
        rconn,
        con,
        finals={
            "9301": final("9301", status="0:2"),
            "9303": final("9303", status="1:1"),
        },
    )
    got = {row.jc_match_id: row for row in rows}
    assert sorted(got) == ["9301", "9302", "9303", "9304"]
    first = got["9301"]
    assert (first.verdict, first.relation, first.stage, first.drift_days) == (
        dsp.PHASE_IN_SCOPE,
        "stage",
        "league",
        0,
    )
    assert (first.jc_score, first.srct_score, first.orientation_swap) == (
        "0:2",
        "2:0",
        True,
    )
    assert (got["9302"].verdict, got["9302"].relation) == (dsp.PHASE_IN_SCOPE, "vocab")
    assert got["9303"].verdict == dsp.PHASE_PENDING  # 英超对英冠：两个范围内赛事
    assert got["9304"].verdict == dsp.PHASE_OUT_OF_SCOPE  # 联赛杯：范围外赛事
    assert dsp.phase_review_counts(rows)["by_verdict"] == {
        dsp.PHASE_IN_SCOPE: 2,
        dsp.PHASE_OUT_OF_SCOPE: 1,
        dsp.PHASE_PENDING: 1,
    }
    assert dsp.phase_review_counts(rows)["by_pair"][0] == {
        "league_jc": "比甲",
        "league_srct": "比甲附",
        "relation": "vocab",
        "n": 1,
    }
    only = dsp.phase_review(rconn, con, jc_ids=["9304"])
    assert [row.jc_match_id for row in only] == ["9304"]
    json.dumps([row.as_dict() for row in rows], ensure_ascii=False)
    rconn.close()
    con.close()


def test_cli_dispositions_write_jsonl_read_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI ``srct-identity-dispositions``：研究库只读打开（文件不变），源T 目录
    走 ``--day-catalog-parquet`` 内存视图，处置/阶段复核 JSONL 与计数 JSON 落盘。"""
    from goalx_backend import cli

    research = tmp_path / "research.db"
    rconn = db.connect_research(str(research))
    face(
        rconn,
        "9401",
        league="英冠",
        home="布伦特福德",
        away="斯旺西",
        last="2017-05-29",
        cause="league_day_empty",
    )
    face(
        rconn,
        "9402",
        league="英冠",
        home="甲队",
        away="乙队",
        last="2017-05-14",
        status="linked",
        strict=1,
        sid="94002",
        league_srct="英冠附",
        method="name_day",
        tier="tier1",
        kickoff_date="2017-05-14",
        score_check="ok",
    )
    rconn.commit()
    rconn.close()
    con = make_duck()
    seed(
        con,
        "2019972",
        league="英冠附",
        kickoff="2017-05-29 22:00:00",
        home="布伦特福德(中)",
        away="斯旺西",
    )
    parquet = tmp_path / "day_catalog.parquet"
    con.execute(f"COPY day_catalog TO '{parquet}' (FORMAT PARQUET)")
    con.close()
    before = (research.stat().st_size, research.stat().st_mtime_ns)
    monkeypatch.setenv("GOALX_CORPUS_ROOT", str(tmp_path / "corpus"))

    out = tmp_path / "evidence" / "dispositions.jsonl"
    phase_path = tmp_path / "evidence" / "phase-review.jsonl"
    summary_path = tmp_path / "evidence" / "summary.json"
    assert (
        cli.main(
            [
                "srct-identity-dispositions",
                "--db",
                str(research),
                "--out",
                str(out),
                "--day-catalog-parquet",
                str(parquet),
                "--no-official",
                "--phase-review",
                str(phase_path),
                "--summary",
                str(summary_path),
                "--as-of",
                AS_OF,
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [row["jc_match_id"] for row in lines] == ["9401"]  # strict 行不进处置表
    assert lines[0]["category"] == dsp.DISP_RESOLVED_BY_V10
    assert lines[0]["v10"] == {"probe": "stage_family", "strict": 0}  # 无官方比分
    phases = [
        json.loads(line) for line in phase_path.read_text(encoding="utf-8").splitlines()
    ]
    assert [(row["jc_match_id"], row["verdict"]) for row in phases] == [
        ("9402", dsp.PHASE_IN_SCOPE)
    ]
    assert json.loads(summary_path.read_text(encoding="utf-8")) == payload
    assert payload["non_strict"] == 1
    assert payload["phase_review"]["by_verdict"][dsp.PHASE_IN_SCOPE] == 1
    assert (research.stat().st_size, research.stat().st_mtime_ns) == before  # 只读
    assert not (tmp_path / "corpus").exists()  # 不在语料树里建任何东西
