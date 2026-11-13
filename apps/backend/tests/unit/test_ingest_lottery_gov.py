"""lottery.gov.cn 公告列表页最小爬拍薄面测试（edge-deep 票 13 / U11）。

HTML fixture=2026-11-13 实拍两种 li 布局裁剪（主列表页/足彩子栏）；
HTTP 面走 httpx.MockTransport（真实 client.get 路径）；checkpoint 面
走真 CorpusStore（语料树 sqlite）。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import lottery_gov

DAY1 = datetime(2026, 11, 17, 1, 30, tzinfo=UTC)  # 周二 09:30 北京（周拍时刻）
DAY2 = datetime(2026, 11, 24, 1, 30, tzinfo=UTC)

INDEX_HTML = """
<html><body><ul class="list-unstyled">
<li class="clearfix">
    <div class="float-left">
        <a href="/xxgk/tzggz/index.html">【通知公告】</a>
        <a href="/xxgk/tzggz/20261111/10056554.html">
        关于“逐梦冰雪 长驻青春”等两款即开型体育彩票游戏上市销售的公告</a>
    </div>
    <div class="float-right color-999">(2026-11-11)</div>
</li>
<li class="clearfix">
    <div class="float-left">
        <a href="/xxgk/tzgg/zctz/index.html">【足彩通知】</a>
        <a href="/xxgk/tzgg/zctz/20261110/10056529.html">
        关于下发足球彩票11月13日-11月19日奖期竞猜场次安排的通知</a>
    </div>
    <div class="float-right color-999">(2026-11-10)</div>
</li>
</ul></body></html>
"""

ZCTZ_HTML = """
<html><body><ul class="list-unstyled list-news seven-star lh-2-2 m-0">
<li class="clearfix">
    <p class="text-truncate fs-18 m-0">
        <a href="/xxgk/tzgg/zctz/20261110/10056529.html">
        关于下发足球彩票11月13日-11月19日奖期竞猜场次安排的通知</a></p>
    <p class="fs-12 m-0">我中心制定了2026年中国足球彩票胜负游戏……</p>
    <a class="color-0d41ac view-detail"
    href="/xxgk/tzgg/zctz/20261110/10056529.html" >查看详情&gt;&gt;</a>
    <span class="news-date fs-12">(2026-11-10)</span>
</li>
<li class="clearfix">
    <p class="text-truncate fs-18 m-0">
        <a href="/xxgk/tzgg/zctz/20261103/10056437.html">
        关于调整足球彩票部分奖期竞猜场次安排的通知</a></p>
    <a class="color-0d41ac view-detail"
    href="/xxgk/tzgg/zctz/20261103/10056437.html" >查看详情&gt;&gt;</a>
    <span class="news-date fs-12">(2026-11-03)</span>
</li>
</ul></body></html>
"""


def make_store(tmp_path: Path) -> CorpusStore:
    store = CorpusStore(Settings(corpus_root=tmp_path / "corpus").corpus_root)
    store.ensure_tree()
    return store


def make_client(
    pages: dict[str, str | bytes | httpx.Response | Exception],
    *,
    counts: dict[str, int] | None = None,
) -> httpx.Client:
    """MockTransport 客户端：按 URL 派发预置响应（失败注入=异常；Response 原样）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if counts is not None:
            counts[url] = counts.get(url, 0) + 1
        assert request.headers["Referer"] == "https://www.lottery.gov.cn/"
        assert request.headers["User-Agent"]  # 浏览器画像（WAF/TLS 前科）
        canned = pages[url]
        if isinstance(canned, Exception):
            raise canned
        if isinstance(canned, httpx.Response):
            return canned
        content = canned.encode("utf-8") if isinstance(canned, str) else canned
        return httpx.Response(200, content=content, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler))


def no_sleep(_: float) -> None:
    """零等待 sleeper（页间礼貌间距的测试替身）。"""


def fixed_clock(stamp: str) -> Any:
    def tick() -> str:
        return stamp

    return tick


# ---- 解析（纯）：两种实拍布局同构 ----


def test_parse_index_list_layout() -> None:
    """主列表页布局：栏别锚+详情锚+右浮日期 → 条目（键=详情 path）。"""
    entries = lottery_gov.parse_list_entries(INDEX_HTML)
    assert [e["entry_key"] for e in entries] == [
        "/xxgk/tzggz/20261111/10056554.html",
        "/xxgk/tzgg/zctz/20261110/10056529.html",
    ]
    assert entries[0]["publish_date"] == "2026-11-11"
    assert "即开型体育彩票" in entries[0]["title"]


def test_parse_zctz_layout_and_dedupe() -> None:
    """足彩子栏布局：标题锚+查看详情重复锚+日期 span → 去重保序。"""
    entries = lottery_gov.parse_list_entries(ZCTZ_HTML)
    assert [e["entry_key"] for e in entries] == [
        "/xxgk/tzgg/zctz/20261110/10056529.html",
        "/xxgk/tzgg/zctz/20261103/10056437.html",
    ]
    assert entries[0]["publish_date"] == "2026-11-10"
    assert entries[1]["title"] == "关于调整足球彩票部分奖期竞猜场次安排的通知"


def test_parse_tolerates_page_without_entries() -> None:
    """无详情锚的块/空页 → 空清单不炸（形态漂移=零条目如实可见）。"""
    assert lottery_gov.parse_list_entries("<html><body>维护中</body></html>") == []
    assert lottery_gov.parse_list_entries("") == []


# ---- 拍编排：快照落 raw + diff + 拍行 + 幂等心跳 ----


def _pages(index: str = INDEX_HTML, zctz: str = ZCTZ_HTML) -> dict[str, str]:
    return {
        "https://www.lottery.gov.cn/xxgk/tzgg/index.html": index,
        "https://www.lottery.gov.cn/xxgk/tzgg/zctz/": zctz,
    }


def test_first_beat_lands_raw_entries_and_beat_row(tmp_path: Path) -> None:
    """首拍：2 请求、两页 raw 落语料树、3 条目入账（主栏+子栏去重）、拍行 ok。"""
    store = make_store(tmp_path)
    counts: dict[str, int] = {}
    with make_client(_pages(), counts=counts) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.requests == 2
    assert stats.pages == 2
    assert stats.entries_seen == 3  # index 2 条 + zctz 2 条、跨页同键去重 1
    assert stats.new_entries == 3
    assert stats.status == lottery_gov.STATUS_OK
    assert sum(counts.values()) == 2

    # raw：一拍两页两键（带拍日，跨拍不覆写）；字节可读回+sha 对账
    def _sha(key: str) -> str | None:
        return store.raw_sha(lottery_gov.PROVIDER, lottery_gov.DATASET, key)

    assert _sha("2026-11-17_tzgg") is not None
    assert _sha("2026-11-17_zctz") is not None
    assert store.verify_raw(
        lottery_gov.PROVIDER, lottery_gov.DATASET, "2026-11-17_tzgg", ext=".html"
    )
    # 拍行 + 条目账
    beats = store.lottery_gov_beats()
    assert len(beats) == 1
    assert beats[0]["status"] == "ok"
    assert beats[0]["total_entries"] == 3
    store.close()


def test_same_day_rerun_is_zero_request_heartbeat(tmp_path: Path) -> None:
    """同日 ok 重跑=零请求心跳（不落新拍行、不覆写 ok 状态）。"""
    store = make_store(tmp_path)
    counts: dict[str, int] = {}
    with make_client(_pages(), counts=counts) as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
        again = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T09:00:00+00:00"),
        )
    assert again.requests == 0
    assert again.stopped == "done_today"
    assert sum(counts.values()) == 2  # 只有首拍两请求
    assert len(store.lottery_gov_beats()) == 1
    store.close()


def test_next_week_beat_diffs_new_entry_only(tmp_path: Path) -> None:
    """次周拍：一条新公告 → new_entries=1、raw 两键带新拍日、旧条目不重记。"""
    store = make_store(tmp_path)
    with make_client(_pages()) as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    new_index = INDEX_HTML.replace(
        """<li class="clearfix">
    <div class="float-left">
        <a href="/xxgk/tzggz/index.html">【通知公告】</a>""",
        """<li class="clearfix">
    <div class="float-left">
        <a href="/xxgk/tzggz/index.html">【通知公告】</a>
        <a href="/xxgk/tzggz/20261120/10056600.html">
        关于2026年体育彩票春节休市安排的公告</a>
    </div>
    <div class="float-right color-999">(2026-11-20)</div>
</li>
<li class="clearfix">
    <div class="float-left">
        <a href="/xxgk/tzggz/index.html">【通知公告】</a>""",
        1,
    )
    with make_client(_pages(index=new_index)) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY2,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-24T01:30:00+00:00"),
        )
    assert stats.entries_seen == 4
    assert stats.new_entries == 1
    assert stats.status == lottery_gov.STATUS_OK
    beats = store.lottery_gov_beats()
    assert [b["beat_date"] for b in beats] == ["2026-11-24", "2026-11-17"]
    for key in (
        "2026-11-17_tzgg",
        "2026-11-17_zctz",
        "2026-11-24_tzgg",
        "2026-11-24_zctz",
    ):
        assert (
            store.raw_sha(lottery_gov.PROVIDER, lottery_gov.DATASET, key) is not None
        ), key
    store.close()


def test_http_failure_honest_stop_and_beat_row(tmp_path: Path) -> None:
    """首页失败：诚实停（不硬闯）、拍行 http_failure、零 raw 零条目。"""
    store = make_store(tmp_path)
    pages = _pages()
    url = "https://www.lottery.gov.cn/xxgk/tzgg/index.html"
    pages[url] = httpx.ConnectError("TLS 指纹断连（前科归因示例）")
    with make_client(pages) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.requests == 1
    assert stats.pages == 0
    assert stats.status == lottery_gov.STATUS_HTTP_FAILURE
    beats = store.lottery_gov_beats()
    assert beats[0]["status"] == "http_failure"
    assert store.lottery_gov_known_entries() == set()
    assert (
        store.raw_sha(lottery_gov.PROVIDER, lottery_gov.DATASET, "2026-11-17_tzgg")
        is None
    )
    store.close()


def test_second_page_failure_keeps_first_page_diff(tmp_path: Path) -> None:
    """次页失败：首页 raw+条目保留（部分面如实落账），拍行 http_failure。"""
    store = make_store(tmp_path)
    pages = _pages()
    pages["https://www.lottery.gov.cn/xxgk/tzgg/zctz/"] = httpx.ConnectError(
        "WAF 拒绝（前科归因示例）"
    )
    with make_client(pages) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.pages == 1
    assert stats.entries_seen == 2  # 主列表页两公告已入面
    assert stats.new_entries == 2
    assert stats.status == lottery_gov.STATUS_HTTP_FAILURE
    store.close()


def test_request_cap_stops_before_second_page(tmp_path: Path) -> None:
    """单拍请求帽：cap=1 → 只拍首页、stopped=cap（安全阀不冒充 ok）。"""
    store = make_store(tmp_path)
    with make_client(_pages()) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            request_cap=1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.requests == 1
    assert stats.pages == 1
    assert stats.stopped == "cap"
    assert stats.status == "cap"
    store.close()


def test_polite_gap_sleeps_between_pages(tmp_path: Path) -> None:
    """页间礼貌间距：两次 sleeper 调用（首页后各一次间距=2.4s 下界）。"""
    store = make_store(tmp_path)
    gaps: list[float] = []

    def spy_sleep(seconds: float) -> None:
        gaps.append(seconds)

    with make_client(_pages()) as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=spy_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert gaps == [lottery_gov.REQUEST_GAP_SECONDS]
    store.close()


def test_beat_row_accumulates_on_same_day_retry(tmp_path: Path) -> None:
    """同日失败重试：请求计数累加、状态以最新为准（news_pit 同语义）。"""
    store = make_store(tmp_path)
    fail_pages = _pages()
    fail_pages["https://www.lottery.gov.cn/xxgk/tzgg/index.html"] = httpx.ConnectError(
        "断连"
    )
    with make_client(fail_pages) as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    with make_client(_pages()) as client:
        lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T05:00:00+00:00"),
        )
    beats = store.lottery_gov_beats()
    assert len(beats) == 1
    assert beats[0]["status"] == "ok"  # 最新状态覆盖
    assert beats[0]["requests"] == 3  # 失败 1 + 重试 2 累加
    store.close()


def test_e14_verify_notes_carry_open_anchors() -> None:
    """E-14 open 项随车注记位：2026 停售新规补核锚（census §d）在册。"""
    assert lottery_gov.E14_VERIFY_NOTES["status"] == "open"
    anchors = lottery_gov.E14_VERIFY_NOTES["anchors"]
    assert "20260113/10051945.html" in str(anchors["2026 春节休市公告"])
    assert "20201023/2185866.html" in str(anchors["2020-11-01 财综42号公告"])


def test_thin_face_scope_pinned() -> None:
    """最小薄面钉死：只拍两列表页、页间 2.4s、单拍帽 6、状态词表/超时收口。"""
    assert [page_id for page_id, _url in lottery_gov.LIST_PAGES] == ["tzgg", "zctz"]
    assert all(
        url.endswith(("/index.html", "/")) for _pid, url in lottery_gov.LIST_PAGES
    )
    assert lottery_gov.REQUEST_GAP_SECONDS == 2.4
    assert lottery_gov.BEAT_REQUEST_CAP == 6
    assert lottery_gov.REQUEST_TIMEOUT_SECONDS == 25.0  # tasks.py 出网客户端同值
    assert lottery_gov.PROVIDER == "lottery_gov"
    # 拍行状态词表单处收口（corr-F2/F4：empty_parse/cap 分立）
    assert lottery_gov.STATUS_OK == "ok"
    assert lottery_gov.STATUS_HTTP_FAILURE == "http_failure"
    assert lottery_gov.STATUS_CAPPED == "cap"
    assert lottery_gov.STATUS_EMPTY_PARSE == "empty_parse"


def test_checkpoint_tables_registered(tmp_path: Path) -> None:
    """checkpoint 表名 ⊆ corpus_store 单处登记面（规格核对）。"""
    from goalx_backend.data import corpus_store

    registered = corpus_store.checkpoint_table_names()
    assert {"lottery_gov_beats", "lottery_gov_entries"} <= set(registered)


#: 200+无详情锚页（WAF 挑战页/改版页形态——非空 body、解析零条目）
CHALLENGE_HTML = """<html><head><title>请开启 JavaScript</title></head>
<body><div class="captcha">访问验证：请完成人机验证后继续。</div></body></html>"""


@pytest.mark.parametrize(
    ("index", "zctz", "seen", "status"),
    [
        (INDEX_HTML, ZCTZ_HTML, 3, lottery_gov.STATUS_OK),
        # 空 body（合法空拍）与有 body 零解析分立（corr-F2）：前者仍 ok
        ("", "", 0, lottery_gov.STATUS_OK),
        (CHALLENGE_HTML, CHALLENGE_HTML, 0, lottery_gov.STATUS_EMPTY_PARSE),
    ],
)
def test_entries_seen_counts_across_pages(
    tmp_path: Path, index: str, zctz: str, seen: int, status: str
) -> None:
    """覆盖账：跨页条目计数（空页=零条目拍，beat 行仍落）。"""
    store = make_store(tmp_path)
    with make_client(_pages(index, zctz)) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.entries_seen == seen
    assert stats.status == status
    store.close()


def test_challenge_page_beat_lands_empty_parse_row(tmp_path: Path) -> None:
    """corr-F2 回归：200+无详情锚 HTML → 拍行 empty_parse（晨检黄显数源）。

    旧病：拍行静默 ok——WAF 软封禁/页面改版期间晨检永绿（解析致盲）。
    raw 字节快照照落（人查 raw 的证据面）。
    """
    store = make_store(tmp_path)
    with make_client(_pages(CHALLENGE_HTML, CHALLENGE_HTML)) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.status == lottery_gov.STATUS_EMPTY_PARSE
    assert stats.entries_seen == 0
    assert stats.new_entries == 0
    beats = store.lottery_gov_beats()
    assert beats[0]["status"] == "empty_parse"
    assert (
        store.raw_sha(lottery_gov.PROVIDER, lottery_gov.DATASET, "2026-11-17_tzgg")
        is not None
    )
    store.close()


def test_gbk_page_title_readable_via_header_charset(tmp_path: Path) -> None:
    """corr-F6 回归：GBK 编码页（头带 charset=GBK）→ 标题可读非 mojibake。"""
    gbk_title = "关于调整足球彩票部分奖期竞猜场次安排的通知"
    gbk_html = (
        '<html><body><ul><li class="clearfix"><p>'
        '<a href="/xxgk/tzgg/zctz/20261103/10056437.html">'
        f"{gbk_title}</a></p>"
        '<span class="news-date fs-12">(2026-11-03)</span></li></ul></body></html>'
    ).encode("gbk")
    pages: dict[str, str | bytes | httpx.Response | Exception] = {
        "https://www.lottery.gov.cn/xxgk/tzgg/index.html": httpx.Response(
            200,
            content=gbk_html,
            headers={"Content-Type": "text/html; charset=GBK"},
        ),
        "https://www.lottery.gov.cn/xxgk/tzgg/zctz/": "",
    }
    store = make_store(tmp_path)
    with make_client(pages) as client:
        stats = lottery_gov.run_lottery_gov_beat(
            store,
            client,
            now=DAY1,
            sleeper=no_sleep,
            clock=fixed_clock("2026-11-17T01:30:00+00:00"),
        )
    assert stats.status == lottery_gov.STATUS_OK
    assert stats.entries_seen == 1
    entries_conn = sqlite3.connect(store.checkpoint_path)
    try:
        row = entries_conn.execute(
            "SELECT title FROM lottery_gov_entries WHERE entry_key = ?",
            ("/xxgk/tzgg/zctz/20261103/10056437.html",),
        ).fetchone()
    finally:
        entries_conn.close()
    assert row is not None
    assert str(row[0]) == gbk_title  # 旧病：硬编码 UTF-8 decode → mojibake
    store.close()
