"""jc_sp_change_event silver 测试（票 72）：事件语义同构 + 幂等字节一致 + duckdb 视图。

样本行值照 2026-09-26 实测裁剪（官方域）。语义口径先例 test_ingest_srct_odds。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from goalx_backend.config import Settings
from goalx_backend.data import read_manifest
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc, jc_silver


def _had(
    h: str, d: str, a: str, date: str = "2026-09-23", time: str = "09:17:34"
) -> dict:
    return {"h": h, "d": d, "a": a, "updateDate": date, "updateTime": time}


def _hhad(
    h: str,
    d: str,
    a: str,
    goal_line: str,
    date: str = "2026-09-23",
    time: str = "09:17:34",
) -> dict:
    return {**_had(h, d, a, date, time), "goalLine": goal_line}


def _ttg(sp: str, date: str = "2026-09-23", time: str = "09:17:34") -> dict:
    return {
        **{f"s{i}": "9.90" for i in range(8)},
        "s3": sp,
        "updateDate": date,
        "updateTime": time,
        "goalLine": "",
    }


def _crs(
    override: dict[str, str] | None = None,
    date: str = "2026-09-23",
    time: str = "09:17:34",
) -> dict:
    """Crs 源行：31 档全 9.90 基线 + 覆写档。"""
    return {
        **dict.fromkeys(jc.CRS_KEYS, "9.90"),
        **(override or {}),
        "updateDate": date,
        "updateTime": time,
        "goalLine": "",
    }


def _hafu(
    override: dict[str, str] | None = None,
    date: str = "2026-09-23",
    time: str = "09:17:34",
) -> dict:
    """Hafu 源行：9 档全 5.0 基线 + 覆写档。"""
    return {
        **dict.fromkeys(jc.HAFU_KEYS, "5.00"),
        **(override or {}),
        "updateDate": date,
        "updateTime": time,
        "goalLine": "",
    }


def _bronze_row(
    match_id: str,
    had: list[dict],
    hhad: list[dict],
    ttg: list[dict],
    crs: list[dict] | None = None,
    hafu: list[dict] | None = None,
) -> dict:
    value = {
        "oddsHistory": {
            "matchId": int(match_id),
            "leagueAbbName": "国际赛",
            "hadList": had,
            "hhadList": hhad,
            "ttgList": ttg,
            "crsList": crs or [],
            "hafuList": hafu or [],
        }
    }
    return {
        "provider": jc.JC_PROVIDER,
        "dataset": jc.SP_DATASET,
        "sid": match_id,
        "fetched_at": "2026-09-26T01:00:00+00:00",
        "parser_version": jc.BRONZE_VERSION,
        "raw_sha": "x",
        "payload": value,
    }


def _store_with(tmp_path: Path, rows: list[dict]) -> CorpusStore:
    settings = Settings(corpus_root=tmp_path / "corpus")
    store = CorpusStore(settings.corpus_root)
    store.ensure_tree()
    store.append_bronze(jc.JC_PROVIDER, jc.SP_DATASET, rows)
    return store


def _rows_of(report_rows: list[dict], **where: str) -> list[dict]:
    """事件行过滤助手（match_id/playtype/outcome 等值筛）。"""
    return [
        r for r in report_rows if all(str(r.get(k)) == str(v) for k, v in where.items())
    ]


def _build(store: CorpusStore) -> tuple[jc_silver.SilverJcSpReport, list[dict]]:
    report = jc_silver.build_sp_change_events(store)
    import pyarrow.parquet as pq

    table = pq.read_table(
        store.root
        / "silver"
        / jc.JC_PROVIDER
        / jc_silver.SP_EVENT_DATASET
        / "data.parquet"
    )
    return report, table.to_pylist()


def test_heartbeat_and_swing_semantics(tmp_path: Path) -> None:
    """心跳丢/A→B→A 保留/首条保留（同构核心）。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                # A→A(心跳)→B→A(回摆保留)：4 源行 → 3 事件
                had=[
                    _had("2.0", "3.0", "3.5", time="09:00:00"),
                    _had("2.0", "3.0", "3.5", time="10:00:00"),
                    _had("1.9", "3.1", "3.6", time="11:00:00"),
                    _had("2.0", "3.0", "3.5", time="12:00:00"),
                ],
                hhad=[],
                ttg=[],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    had_rows = _rows_of(rows, match_id="100", playtype="had")
    assert len(had_rows) == 3
    assert report.events_had == 3
    assert report.heartbeat_dropped == 1
    assert report.unexplained_gap == 0


def test_hhad_goal_line_in_value_group(tmp_path: Path) -> None:
    """盘口变=事件（story 19）：SP 全等但 goalLine 变 → 保留。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                had=[],
                hhad=[
                    _hhad("2.3", "4.8", "2.06", "-4", time="09:00:00"),
                    _hhad("2.3", "4.8", "2.06", "-3", time="10:00:00"),
                    _hhad("2.3", "4.8", "2.06", "-3", time="11:00:00"),
                ],
                ttg=[],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    hhad_rows = _rows_of(rows, match_id="100", playtype="hhad")
    assert len(hhad_rows) == 2  # 盘口变保留；同值心跳丢
    assert {r["goal_line"] for r in hhad_rows} == {-4.0, -3.0}
    assert report.unexplained_gap == 0


def test_ttg_long_format_outcomes(tmp_path: Path) -> None:
    """ttg 八档长格式（story 20）：s3 档独立轨迹，其余档全程心跳。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                had=[],
                hhad=[],
                ttg=[
                    _ttg("5.65", time="09:00:00"),
                    _ttg("5.65", time="10:00:00"),  # s3 心跳
                    _ttg("4.95", time="11:00:00"),  # 仅 s3 变
                ],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    ttg_rows = _rows_of(rows, match_id="100", playtype="ttg")
    # 八档各 1 事件（首条）+ s3 档再 1 事件（变化）= 9
    assert len(ttg_rows) == 9
    s3 = _rows_of(rows, match_id="100", playtype="ttg", outcome="3")
    assert len(s3) == 2
    assert {r["sp"] for r in s3} == {5.65, 4.95}
    # 记账：3 源行 × 8 档 = 24；事件 9 + 心跳 15
    assert report.source_rows == 24
    assert report.events_ttg == 9
    assert report.heartbeat_dropped == 15
    assert report.unexplained_gap == 0


def test_same_timestamp_tiebreak_by_source_order(tmp_path: Path) -> None:
    """同刻并列：source_order 定序（确定性，非声称真实先后）。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                had=[
                    _had("2.0", "3.0", "3.5", time="09:00:00"),
                    _had("1.5", "3.2", "4.0", time="09:00:00"),  # 同刻异值
                ],
                hhad=[],
                ttg=[],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    had_rows = _rows_of(rows, match_id="100", playtype="had")
    assert len(had_rows) == 2
    assert [r["source_order"] for r in had_rows] == [0, 1]
    assert report.same_minute_conflicts == 1


def test_bad_time_rows_accounted(tmp_path: Path) -> None:
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                had=[
                    _had("2.0", "3.0", "3.5", date="bad", time="09:00:00"),
                    _had("2.1", "3.0", "3.4", time="09:30:00"),
                ],
                hhad=[],
                ttg=[],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    assert report.bad_time_rows == 1
    assert len(_rows_of(rows, match_id="100", playtype="had")) == 1
    assert report.unexplained_gap == 0


def test_latest_row_wins_and_idempotent_bytes(tmp_path: Path) -> None:
    """拍行/收口行同 sid 共存：后行（全量轨迹）胜出；重建字节级一致。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row("100", [_had("2.0", "3.0", "3.5")], [], []),  # 在售期拍行
            _bronze_row(  # 收口全量行（后行胜出）
                "100",
                [
                    _had("2.0", "3.0", "3.5", time="09:00:00"),
                    _had("1.8", "3.2", "3.8", time="20:00:00"),
                ],
                [],
                [],
            ),
        ],
    )
    report1, _first_rows = _build(store)
    path = (
        store.root
        / "silver"
        / jc.JC_PROVIDER
        / jc_silver.SP_EVENT_DATASET
        / "data.parquet"
    )
    first_bytes = path.read_bytes()
    report2, _rows2 = _build(store)  # 幂等重物化
    store.close()
    assert report1.events_had == 2  # 全量轨迹（拍行被收口行覆盖）
    assert report2.events_had == 2
    assert path.read_bytes() == first_bytes  # 字节级一致


def test_duckdb_view_queryable(tmp_path: Path) -> None:
    """一场的官方 HAD/HHAD/TTG 轨迹各一条 SQL 可取（验收）。"""
    import duckdb

    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                [_had("2.0", "3.0", "3.5"), _had("1.9", "3.1", "3.6", time="10:00:00")],
                [_hhad("2.3", "4.8", "2.06", "-4")],
                [_ttg("5.65")],
            )
        ],
    )
    jc_silver.build_sp_change_events(store)
    from goalx_backend.data import corpus_duckdb

    corpus_duckdb.build_corpus_duckdb(store)
    store.close()
    corpus_db = (
        Settings(corpus_root=tmp_path / "corpus").corpus_root / "duckdb/corpus.duckdb"
    )
    con = duckdb.connect(str(corpus_db), read_only=True)
    try:
        counts = con.execute(
            "SELECT playtype, COUNT(*) FROM jc_sp_change_event "
            "GROUP BY playtype ORDER BY playtype"
        ).fetchall()
        assert dict(counts) == {"had": 2, "hhad": 1, "ttg": 8}
        traj = con.execute(
            "SELECT epoch_ms(published_at) FROM jc_sp_change_event "
            "WHERE match_id='100' AND playtype='had' "
            "ORDER BY published_at"
        ).fetchall()
        assert len(traj) == 2
    finally:
        con.close()


def test_kickoff_from_ledger(tmp_path: Path) -> None:
    store = _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )
    store.upsert_jc_shift_match(
        {
            "match_id": "100",
            "league": "国际赛",
            "home": "中国",
            "away": "新西兰",
            "kickoff_utc": "2026-09-26T19:00:00+00:00",
            "beats": 1,
            "finalized": 0,
        }
    )
    _report, rows = _build(store)
    store.close()
    assert rows[0]["kickoff"] is not None
    assert rows[0]["league"] == "国际赛"


def test_meta_written(tmp_path: Path) -> None:
    store = _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )
    jc_silver.build_sp_change_events(store)
    meta_path = (
        store.root
        / "silver"
        / jc.JC_PROVIDER
        / jc_silver.SP_EVENT_DATASET
        / "_meta.json"
    )
    store.close()
    meta = json.loads(meta_path.read_text())
    assert meta["silver_version"] == jc_silver.SILVER_VERSION
    assert meta["unexplained_gap"] == 0


#: 健康 ``_meta`` 的键集（含顺序——``write_dataset_meta`` 按插入序落盘）。下游按
#: Bronze 锚等比对 ``_meta``、测试逐字节比产物：键集多一个（哪怕值为空）健康产物
#: 的字节就变。降级标记 ``kickoff_overrides_degraded`` 不在其中，只在降级时追加末尾。
#: ``read_manifest``（quant-data-repair 票 01）是健康键集的末键：记这份银层读了哪个
#: Bronze 前缀、目录面哪一版——取数时刻=构建戳，同输入同戳的两次构建逐字节相同
_HEALTHY_META_KEYS = (
    "silver_version",
    "bronze_version",
    "built_at",
    "matches",
    "events_had",
    "events_hhad",
    "events_ttg",
    "events_crs",
    "events_hafu",
    "heartbeat_dropped",
    "bad_time_rows",
    "unexplained_gap",
    "pending_match_counts",
    "bronze_anchor",
    "read_manifest",
)


def _artifacts(store: CorpusStore) -> dict[str, bytes]:
    """五玩法 Silver 的盘上产物（parquet + ``_meta``）逐字节。"""
    root = store.root / "silver" / jc.JC_PROVIDER / jc_silver.SP_EVENT_DATASET
    return {name: (root / name).read_bytes() for name in ("data.parquet", "_meta.json")}


def _one_match_store(tmp_path: Path) -> CorpusStore:
    return _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )


def test_healthy_build_meta_key_set_and_bytes_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """健康构建的 ``_meta`` 键集钉死（含顺序），且不带降级标记。

    调用方不传 ``kickoff_overrides_degraded``（周定拍）与显式传 ``None``（手工
    ``jc-silver`` 覆写健康时）落出同一份字节——下游按 Bronze 锚等比对 ``_meta``，
    不许因为「多出一个值为空的键」让健康产物的字节变化。
    """
    monkeypatch.setattr(jc_silver, "utc_now_iso", lambda: "2026-12-01T03:40:00+00:00")
    store = _one_match_store(tmp_path)
    overrides = {"100": 1_800_000_000_000}  # 覆写健康：真有覆写
    jc_silver.build_sp_change_events(store, kickoff_overrides=overrides)
    implicit = _artifacts(store)
    jc_silver.build_sp_change_events(
        store, kickoff_overrides=overrides, kickoff_overrides_degraded=None
    )
    explicit = _artifacts(store)
    store.close()
    assert tuple(json.loads(implicit["_meta.json"])) == _HEALTHY_META_KEYS
    assert "kickoff_overrides_degraded" not in json.loads(implicit["_meta.json"])
    assert explicit == implicit


@pytest.mark.parametrize("reason", ["duck_con unavailable", ""])
def test_degraded_kickoff_build_marks_the_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """显式越过护栏的构建在 ``_meta`` 里自称降级（票 11 血缘）。

    修前构建器没有这个入参：空覆写表重建出来的银层与健康构建在盘上不可区分
    （降级原因只在调用方的 stdout 报告里）。修后 ``kickoff_overrides_degraded``
    追加在健康键集末尾、值=原因；其余字段与数据文件不动。空串原因同样留键——
    判据同护栏「非 None 即降级」，读的人看键在不在，不看值的真假。
    """
    monkeypatch.setattr(jc_silver, "utc_now_iso", lambda: "2026-12-01T03:40:00+00:00")
    store = _one_match_store(tmp_path)
    jc_silver.build_sp_change_events(store, kickoff_overrides={})
    healthy = _artifacts(store)
    jc_silver.build_sp_change_events(
        store, kickoff_overrides={}, kickoff_overrides_degraded=reason
    )
    marked = _artifacts(store)
    store.close()
    meta = json.loads(marked["_meta.json"])
    assert tuple(meta) == (*_HEALTHY_META_KEYS, "kickoff_overrides_degraded")
    assert meta["kickoff_overrides_degraded"] == reason
    assert {
        key: value for key, value in meta.items() if key != "kickoff_overrides_degraded"
    } == (json.loads(healthy["_meta.json"]))
    assert marked["data.parquet"] == healthy["data.parquet"]  # 标记只进 _meta，不动数据


def test_kickoff_overrides_take_precedence(tmp_path: Path) -> None:
    """票 77：注入的源T canonical kickoff 覆写优先，jc 台账值兜底。"""
    store = _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )
    store.upsert_jc_shift_match(
        {
            "match_id": "100",
            "league": "国际赛",
            "home": "中国",
            "away": "新西兰",
            "kickoff_utc": "2026-09-26T19:00:00+00:00",
            "beats": 1,
            "finalized": 0,
        }
    )
    override_ms = 1_800_000_000_000  # 2027 年远值，与台账必可区分
    jc_silver.build_sp_change_events(store, kickoff_overrides={"100": override_ms})
    import pyarrow.parquet as pq

    table = pq.read_table(
        store.root
        / "silver"
        / jc.JC_PROVIDER
        / jc_silver.SP_EVENT_DATASET
        / "data.parquet"
    )
    store.close()
    assert int(table.to_pylist()[0]["kickoff"].timestamp() * 1000) == override_ms


def test_crs_long_format_accounting(tmp_path: Path) -> None:
    """批 4：crs 31 档长格式——逐档轨迹/心跳/事件记账与 outcome 码（s 前键剥 s）。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                [],
                [],
                [],
                crs=[
                    _crs({"s00s00": "6.50"}, time="09:00:00"),
                    _crs({"s00s00": "7.50"}, time="10:00:00"),
                ],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    # 2 源行 × 31 档 = 62；31 轨迹首行保留 + s00s00 变价 1 事件，余 30 档心跳
    assert report.source_rows == 62
    assert report.events_crs == 32
    assert report.heartbeat_dropped == 30
    assert report.unexplained_gap == 0
    outcomes = {r["outcome"] for r in rows}
    assert "00s00" in outcomes  # s 前缀剥离（ttg 同款）
    assert "-1sh" in outcomes
    changed = _rows_of(rows, playtype="crs", outcome="00s00")
    assert [r["sp"] for r in changed] == [6.5, 7.5]
    assert {r["odds_h"] for r in rows} == {None}
    assert {r["goal_line"] for r in rows} == {None}


def test_hafu_long_format_accounting(tmp_path: Path) -> None:
    """批 4：hafu 9 档长格式——键原样作 outcome 码（无 s 前缀）。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                [],
                [],
                [],
                hafu=[
                    _hafu({"hh": "3.10"}, time="09:00:00"),
                    _hafu({"hh": "3.20"}, time="10:00:00"),
                ],
            )
        ],
    )
    report, rows = _build(store)
    store.close()
    assert report.source_rows == 18  # 2 源行 × 9 档
    assert report.events_hafu == 10  # 9 轨迹首行 + hh 变价
    assert report.heartbeat_dropped == 8
    assert report.unexplained_gap == 0
    changed = _rows_of(rows, playtype="hafu", outcome="hh")
    assert [r["sp"] for r in changed] == [3.1, 3.2]


def test_sp_coverage_report_before_after(tmp_path: Path) -> None:
    """批 4 对账口：恢复前 bronze_only>0（含审计基线引用锚）→ 重物化后归零。"""
    store = _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )
    jc_silver.build_sp_change_events(store)
    # 模拟「已采未物化」：build 后 bronze 新到 crs/hafu 场（不重建）
    store.append_bronze(
        jc.JC_PROVIDER,
        jc.SP_DATASET,
        [_bronze_row("101", [], [], [], crs=[_crs()], hafu=[_hafu()])],
    )
    before = jc_silver.sp_coverage_report(store)
    store.close()
    assert before["plays"]["had"]["bronze_only"] == 0
    assert before["plays"]["crs"]["bronze_only"] == 1
    assert before["plays"]["hafu"]["bronze_only"] == 1
    assert before["plays"]["crs"]["bronze_only_sample"] == ["101"]
    assert before["plays"]["crs"]["audit_baseline_bronze_only"] == 72_193
    store = CorpusStore(Settings(corpus_root=tmp_path / "corpus").corpus_root)
    jc_silver.build_sp_change_events(store)
    after = jc_silver.sp_coverage_report(store)
    store.close()
    assert all(p["bronze_only"] == 0 for p in after["plays"].values())
    assert all(p["silver_only"] == 0 for p in after["plays"].values())
    assert after["plays"]["crs"]["silver_matches"] == 1


def test_bronze_anchor_is_taken_before_the_bronze_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """输入锚先于 Bronze 读取：读取途中追加的行不算「已消费」——否则 Silver 缺尾
    而水位显示最新，陈旧判不出来。"""
    store = _store_with(
        tmp_path, [_bronze_row("100", [_had("2.0", "3.0", "3.5")], [], [])]
    )
    before = store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    real = jc_silver._latest_bronze  # 读前取锚的注入缝

    def append_during_read(target: CorpusStore, **kwargs: object) -> dict:
        latest = real(target, **kwargs)  # type: ignore[arg-type]
        target.append_bronze(
            jc.JC_PROVIDER,
            jc.SP_DATASET,
            [_bronze_row("101", [_had("2.0", "3.0", "3.5")], [], [])],
        )
        return latest

    monkeypatch.setattr(jc_silver, "_latest_bronze", append_during_read)
    report, _rows = _build(store)
    meta = json.loads(
        (
            store.root
            / "silver"
            / jc.JC_PROVIDER
            / jc_silver.SP_EVENT_DATASET
            / "_meta.json"
        ).read_text()
    )
    after = store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    store.close()
    assert (report.matches, report.bronze_anchor) == (1, before)
    assert meta["bronze_anchor"] == before  # != 当前锚：Silver 相对 Bronze 陈旧可判
    assert before != after
    # 读入清单钉的是读前量定的前缀：读取途中追加的行不在本次所读里
    manifest = read_manifest.read_manifest(
        store.root / "silver" / jc.JC_PROVIDER / jc_silver.SP_EVENT_DATASET
    )
    assert manifest is not None
    (bronze_entry,) = manifest.files_of(jc_silver.MANIFEST_BRONZE)
    assert (
        bronze_entry.size
        == int(before.partition(":")[0])
        < int(after.partition(":")[0])
    )


def test_pending_sync_detail_lists_ids_with_reasons(tmp_path: Path) -> None:
    """已采未进 Silver 的官方 ID 逐键清单：缺的玩法、源行数与坏时间行数、首见时刻。"""
    store = _store_with(
        tmp_path,
        [
            _bronze_row(
                "100",
                had=[
                    _had("2.0", "3.0", "3.5", date="bad", time="09:00:00"),
                    _had("2.1", "3.0", "3.4", date="bad", time="09:30:00"),
                ],
                hhad=[],
                ttg=[_ttg("8.0")],
            ),
            _bronze_row("101", had=[_had("2.0", "3.0", "3.5")], hhad=[], ttg=[]),
        ],
    )
    try:
        jc_silver.build_sp_change_events(store)
        detail = jc_silver.pending_sync_detail(store)
    finally:
        store.close()
    assert detail == [
        {
            "match_id": "100",
            "plays": {"had": {"rows": 2, "bad_time_rows": 2}},
            "first_seen_at": "2026-09-26T01:00:00+00:00",
            "kickoff_known": False,
        }
    ]
