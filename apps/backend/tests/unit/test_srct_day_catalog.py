"""批 1（srct-identity-repair）：全赛事日页目录 day_catalog 测试。

目录 = raw 日页**不经 CorpusScope 过滤**的轻量比赛全集（spec §一：
sid、原赛事、主客、业务日、标准开球及原件定位）——瑞超 2,623 sid
消失根因就是 ``filter_scope`` 字面量排除了「瑞典超」标签，目录层
必须原样保留全部赛事标签（含女足/次级，spec story 3 反例）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_silver
from goalx_backend.data.ingest.srct import decode_day_page, parse_over_page


def _row(
    sid: str, league: str, label: str, home: str, hg: int, ag: int, away: str
) -> str:
    """最小合法完赛行（形状对齐 parse_over_page 三正则）。"""
    return (
        f"<tr id='tr1_1' sId='{sid}'><td><span>{league}</span></td>"
        f"<td>{label}</td><td class=style1>完</td>"
        f"<td align=right>{home}</td>"
        f"<td><font color=blue>{hg}</font>-<font color=red>{ag}</font></td>"
        f"<td align=left>{away}</td>"
        f"<td><a href=javascript: onclick='analysis({sid})'>析</a></td></tr>"
    )


def _page(*rows: str) -> bytes:
    return ("<html><body><table>" + "".join(rows) + "</table></body></html>").encode(
        "gb18030"
    )


@pytest.fixture
def store(tmp_path: Path) -> CorpusStore:
    s = CorpusStore(tmp_path / "corpus")
    s.ensure_tree()
    return s


def _ingest_day(store: CorpusStore, day: str, body: bytes) -> None:
    store.ingest_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, day, body, ext=".htm")


def test_raw_keys_lists_sorted_day_pages(store: CorpusStore) -> None:
    _ingest_day(
        store,
        "2026-01-06",
        _page(_row("2", "英超", "6日20:00", "阿森纳", 1, 0, "维拉")),
    )
    _ingest_day(
        store,
        "2026-01-05",
        _page(_row("1", "英超", "5日20:00", "切尔西", 2, 1, "热刺")),
    )

    assert store.raw_keys("srct", "day_page") == ["2026-01-05", "2026-01-06"]


def test_catalog_rows_keep_out_of_scope_leagues(store: CorpusStore) -> None:
    """瑞典超/瑞典女超/日职原样入目录——CorpusScope 字面量不再裁剪。"""
    body = _page(
        _row("101", "英超", "18日19:30", "诺丁汉森林", 0, 3, "切尔西"),
        _row("102", "瑞典超", "18日21:00", "哈马比", 4, 1, "马尔默"),
        _row("103", "瑞典女超", "18日19:00", "女足A", 1, 1, "女足B"),
        _row("104", "日职", "18日18:00", "川崎前锋", 2, 0, "鹿岛鹿角"),
    )
    _ingest_day(store, "2026-04-18", body)

    rows, report = srct_silver.catalog_rows(store)

    assert [r["sid"] for r in rows] == ["101", "102", "103", "104"]
    assert {r["league"] for r in rows} == {"英超", "瑞典超", "瑞典女超", "日职"}
    assert rows[1]["home"] == "哈马比"
    assert rows[1]["away_goals"] == 1
    assert report.rows == 4


def test_catalog_keeps_kickoff_anomaly_row(store: CorpusStore) -> None:
    """开球标签日≠页日/页日+1 的行保留身份（kickoff 置空计数留痕）——
    fixture_universe 整行跳掉，目录是身份面不许丢 sid。"""
    _ingest_day(
        store,
        "2026-04-18",
        _page(
            _row("201", "日职", "25日20:00", "浦和红钻", 0, 0, "大阪樱花"),
            _row("202", "英超", "18日20:00", "西汉姆", 1, 2, "富勒姆"),
        ),
    )

    rows, report = srct_silver.catalog_rows(store)

    by_sid = {r["sid"]: r for r in rows}
    assert by_sid["201"]["kickoff"] is None
    assert by_sid["201"]["home"] == "浦和红钻"
    assert report.kickoff_anomaly == 1


def test_catalog_sid_reappears_latest_wins(store: CorpusStore) -> None:
    """改期重挂：sid 跨日页再现取最新页行，首见日/出现次数留痕
    （spec：保留原时刻、修订时刻及其来源）。"""
    _ingest_day(
        store,
        "2026-04-18",
        _page(_row("401", "瑞超", "18日20:00", "北雪平", 0, 0, "瓦尔贝里")),
    )
    _ingest_day(
        store,
        "2026-04-20",
        _page(_row("401", "瑞超", "20日21:00", "北雪平", 2, 2, "瓦尔贝里")),
    )

    rows, report = srct_silver.catalog_rows(store)

    assert len(rows) == 1
    row = rows[0]
    assert row["kickoff"] is not None
    assert str(row["kickoff"]).startswith("2026-04-20")
    assert row["day"] == "2026-04-20"
    assert row["first_day"] == "2026-04-18"
    assert row["appearances"] == 2
    assert report.multi_appearance_sids == 1


def test_catalog_skips_content_404_page(store: CorpusStore) -> None:
    _ingest_day(
        store,
        "2026-04-18",
        _page(_row("501", "英超", "18日20:00", "曼联", 0, 0, "热刺")),
    )
    _ingest_day(
        store,
        "2026-04-19",
        b"<html><div align=center><img src='/image/error_404.gif'></div></html>",
    )

    rows, report = srct_silver.catalog_rows(store)

    assert [r["sid"] for r in rows] == ["501"]
    assert report.pages_content_404 == 1


def test_build_day_catalog_writes_silver_partitions_deterministic(
    store: CorpusStore, tmp_path: Path
) -> None:
    _ingest_day(
        store,
        "2026-04-18",
        _page(
            _row("601", "瑞典超", "18日20:00", "哈马比", 3, 1, "埃尔夫斯堡"),
            _row("602", "英超", "18日22:00", "利物浦", 4, 0, "狼队"),
        ),
    )
    report1 = srct_silver.build_day_catalog(store)
    part_files = sorted(
        (store.silver_path("srct", srct_silver.CATALOG_DATASET)).rglob("*.parquet")
    )
    assert part_files
    assert report1.rows == 2
    meta = json.loads(
        (
            store.silver_path("srct", srct_silver.CATALOG_DATASET) / "_meta.json"
        ).read_text()
    )
    assert meta["rows"] == 2
    assert meta["day_pages"] == 1
    before = [p.read_bytes() for p in part_files]
    report2 = srct_silver.build_day_catalog(store)
    assert [p.read_bytes() for p in part_files] == before  # 幂等：字节级一致
    assert report2.rows == report1.rows


def test_catalog_matches_parser_on_real_shape_sample(store: CorpusStore) -> None:
    """目录行与现行解析器零过滤输出一致（口径对齐防夹具漂移）。"""
    sample = (
        "<tr height=18 id='tr1_375' sId='2789205'>"
        "<td><span>英超</span></td><td>18日19:30</td><td>完</td>"
        "<td align=right><span name='order'>[17]</span>诺丁汉森林</td>"
        "<td><font color=blue>0</font>-<font color=red>3</font></td>"
        "<td align=left>切尔西</td>"
        "<td><a onclick='analysis(2789205)'>析</a></td></tr>"
    )
    _ingest_day(store, "2026-01-18", _page(sample))

    rows, _ = srct_silver.catalog_rows(store)
    parsed = parse_over_page(decode_day_page(_page(sample)))

    assert len(rows) == len(parsed) == 1
    assert rows[0]["home"] == parsed[0].home == "诺丁汉森林"
    assert rows[0]["away"] == parsed[0].away == "切尔西"
    assert (rows[0]["home_goals"], rows[0]["away_goals"]) == (0, 3)


def test_catalog_resolves_kickoff_next_day_label(store: CorpusStore) -> None:
    """凌晨场标签日=页日期+1（resolve_kickoff 同口径）。"""
    _ingest_day(
        store, "2026-04-18", _page(_row("701", "英超", "19日02:45", "A队", 1, 1, "B队"))
    )

    rows, _ = srct_silver.catalog_rows(store)

    assert str(rows[0]["kickoff"]).startswith("2026-04-19 02:45")


# ---------------------------------------------------------------------------
# 续修批 2：作用域标签对齐 + 归档日页重解析回填


def test_scope_label_aligns_confirmed_raw_label() -> None:
    """瑞超↔「瑞典超」经已确认标签差入 scope 并归一为 scope 名；女足/次级不并入。"""
    page = _page(
        _row("501", "瑞典超", "18日21:00", "哈马比", 2, 0, "马尔默"),
        _row("502", "瑞典女超", "18日21:00", "罗森加德", 1, 0, "赫根"),
        _row("503", "瑞典甲", "18日21:00", "兰斯科罗纳", 1, 0, "厄勒布鲁"),
        _row("504", "英超", "18日21:00", "阿森纳", 1, 0, "维拉"),
    )
    scoped = srct.filter_scope(srct.parse_over_page(decode_day_page(page)))
    assert [(m.sid, m.league) for m in scoped] == [("501", "瑞超"), ("504", "英超")]
    payload = srct._day_payload(page)
    assert payload["scope_version"] == srct.DAY_SCOPE_VERSION


def test_reparse_day_pages_recovers_scope_rows_from_raw(store: CorpusStore) -> None:
    """旧口径 bronze 行（无 scope_version）→ 归档 raw 重解析回填；幂等；silver 收编。"""
    day = "2026-04-18"
    body = _page(
        _row("601", "瑞典超", "18日20:00", "哈马比", 3, 1, "埃尔夫斯堡"),
        _row("602", "英超", "18日20:00", "阿森纳", 1, 0, "维拉"),
    )
    store.ingest_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, day, body, ext=".htm")
    # 升级前写下的旧口径行：瑞超行被字面量排除，只剩英超
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.DAY_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.DAY_DATASET,
                "sid": day,
                "fetched_at": "2026-04-19T00:00:00+00:00",
                "parser_version": srct.BRONZE_VERSIONS[srct.DAY_DATASET],
                "raw_sha": "",
                "payload": {
                    "matches": [
                        {
                            "sid": "602",
                            "league": "英超",
                            "kickoff_label": "18日20:00",
                            "home": "阿森纳",
                            "away": "维拉",
                            "score": "1-0",
                        }
                    ]
                },
            }
        ],
    )
    counts = srct.reparse_day_pages(store)
    assert counts == {
        "stale": 1,
        "reparsed": 1,
        "rows_recovered": 1,
        "raw_missing": 0,
        "failed": 0,
    }
    assert srct.reparse_day_pages(store)["stale"] == 0  # 幂等：次夜零动作
    fixtures, day_pages, _skipped = srct_silver.fixture_rows(store)
    assert day_pages == 1
    assert {str(f["sid"]): str(f["league"]) for f in fixtures} == {
        "601": "瑞超",  # 归一为 scope 名
        "602": "英超",
    }


def test_reparse_one_truncated_archive_does_not_stop_the_night(
    store: CorpusStore,
) -> None:
    """一页截断的归档（gzip EOFError）只计 failed：其余日页照常重解析，夜班不在
    同一页上夜夜崩；坏页下一夜仍会重试。"""
    for day, sid in (("2026-04-18", "602"), ("2026-04-19", "603")):
        body = _page(_row(sid, "英超", "18日20:00", "阿森纳", 1, 0, "维拉"))
        store.ingest_raw(srct.SRCT_PROVIDER, srct.DAY_DATASET, day, body, ext=".htm")
        store.append_bronze(  # 升级前写下的旧口径行（无 scope_version）
            srct.SRCT_PROVIDER,
            srct.DAY_DATASET,
            [
                {
                    "provider": srct.SRCT_PROVIDER,
                    "dataset": srct.DAY_DATASET,
                    "sid": day,
                    "fetched_at": "2026-04-20T00:00:00+00:00",
                    "parser_version": srct.BRONZE_VERSIONS[srct.DAY_DATASET],
                    "raw_sha": "",
                    "payload": {"matches": []},
                }
            ],
        )
    raw = store.raw_path(srct.SRCT_PROVIDER, srct.DAY_DATASET, "2026-04-18", ext=".htm")
    raw.write_bytes(raw.read_bytes()[:20])  # 截断的 gzip：读档即 EOFError

    counts = srct.reparse_day_pages(store)

    assert (counts["stale"], counts["failed"], counts["reparsed"]) == (2, 1, 1)
    again = srct.reparse_day_pages(store)
    assert (again["stale"], again["failed"], again["reparsed"]) == (
        1,
        1,
        0,
    )  # 坏页仍在重试


def test_reparse_unexpected_parser_error_is_not_swallowed(
    store: CorpusStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """逐页隔离只兜数据故障（截断/坏页）；解析器回归之类的意外异常照常上抛——
    否则系统性故障被摊成 N 条逐页 warning，没人看得见。"""

    def regress(page: bytes) -> dict[str, object]:
        raise RuntimeError("parser regression")

    monkeypatch.setattr(srct, "_day_payload", regress)
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.DAY_DATASET,
        "2026-04-18",
        _page(_row("701", "英超", "18日20:00", "A队", 1, 0, "B队")),
        ext=".htm",
    )
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.DAY_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.DAY_DATASET,
                "sid": "2026-04-18",
                "fetched_at": "2026-04-19T00:00:00+00:00",
                "parser_version": srct.BRONZE_VERSIONS[srct.DAY_DATASET],
                "raw_sha": "",
                "payload": {"matches": []},
            }
        ],
    )
    with pytest.raises(RuntimeError, match="parser regression"):
        srct.reparse_day_pages(store)


def test_build_day_catalog_preserves_existing_silver_on_empty_raw(
    store: CorpusStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """票 12：raw 日页短暂读空时保留既有非空银层 day_catalog 并报 degraded。"""
    _ingest_day(
        store,
        "2026-04-18",
        _page(_row("601", "瑞典超", "18日20:00", "哈马比", 3, 1, "埃尔夫斯堡")),
    )
    built = srct_silver.build_day_catalog(store)
    assert built.rows == 1
    assert built.degraded is None
    root = store.silver_path("srct", srct_silver.CATALOG_DATASET)
    parquet_before = (root / "data.parquet").read_bytes()
    meta_before = (root / "_meta.json").read_bytes()

    monkeypatch.setattr(store, "raw_keys", lambda *_a, **_kw: [])
    degraded_report = srct_silver.build_day_catalog(store)
    assert degraded_report.rows == 0
    assert (
        degraded_report.degraded == "raw_day_catalog_empty_preserved_existing(rows=1)"
    )
    assert (root / "data.parquet").read_bytes() == parquet_before
    assert (root / "_meta.json").read_bytes() == meta_before

    # F7：即便 _meta.json 缺失或损坏，仍回退读取 Parquet footer 行数守住好银层
    (root / "_meta.json").unlink()
    fallback_report = srct_silver.build_day_catalog(store)
    assert (
        fallback_report.degraded == "raw_day_catalog_empty_preserved_existing(rows=1)"
    )
    assert (root / "data.parquet").read_bytes() == parquet_before
