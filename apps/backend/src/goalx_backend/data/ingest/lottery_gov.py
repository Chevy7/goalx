"""
lottery.gov.cn 公告列表页最小爬拍薄面（edge-deep 票 13 / U11 E-49）。

E-36 重扫唤醒信号②「JC 规则抽水变化」的公告证据腿（census §d 缺口 B）：
规则变更史（2014-10 单固、2019-02-11 返奖 73%→71%、2020-11-01 财综
〔2020〕42号 71%→70%、2026 停售新规）全走该站公告页——本模块每周
对**两个列表页**拍字节快照落语料树 raw + 新条目 diff（checkpoint 表），
公告内容变化从「人工想起来去查」变成「缺档/新条目可见」。

**最小薄面（spec U11 US22）**：只拍列表页（`/xxgk/tzgg/index.html` 通知
公告 + `/xxgk/tzgg/zctz/` 足彩通知子栏），**不进详情页、不做全站采集、
不翻 75 页存档**——详情原文按需人查（E-14 补核锚见 ``E14_VERIFY_NOTES``）。

出网身份走采集壳（shell.py：WAF/TLS 前科——请求头逐字节不变、浏览器
TLS 画像；gov 站按源T 前科同等防御对待，失败模式按指纹/头归因如实
报告不硬闯）。节奏护栏=页间 2.4s（srct 抖动带下界）+ 单拍请求帽。

PIT/时间戳纪律：条目 ``publish_date`` 贴源页面钟面（`(YYYY-MM-DD)`
括号串），``first_seen_at``=拍班时刻——快照只证「何时可见」，不倒填。

checkpoint（news_pit 先例，语料库 DDL 零运行面迁移）：
``lottery_gov_beats`` 逐拍摘要（缺周可见）+ ``lottery_gov_entries``
已知条目账（diff 单一真相源；entry_key=公告详情 URL path，跨栏目唯一）。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from loguru import logger

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest.shell import MAC_CHROME_UA
from goalx_backend.db import utc_now_iso

PROVIDER = "lottery_gov"
#: raw 数据集=列表页字节快照（重放零损；一拍两页两键）
DATASET = "tzgg_list"
BASE_URL = "https://www.lottery.gov.cn"
#: 最小薄面：只拍两个列表页（census §d URL 考据，2026-11-13 实测可达）
LIST_PAGES: tuple[tuple[str, str], ...] = (
    ("tzgg", f"{BASE_URL}/xxgk/tzgg/index.html"),
    ("zctz", f"{BASE_URL}/xxgk/tzgg/zctz/"),
)
#: 页间间距（srct 抖动带下界——gov 站保守取下界，一拍仅 2 请求）
REQUEST_GAP_SECONDS = 2.4
#: 单拍请求帽（安全阀：薄面 2 页/拍；超帽=形态漂移，诚实停）
BEAT_REQUEST_CAP = 6
#: 单请求超时秒（tasks.lottery_ann_weekly 出网客户端同值——双写收口，轴1-P2）
REQUEST_TIMEOUT_SECONDS = 25.0
#: 拍行状态值域（lottery_gov_beats.status；值收口单处定义）
STATUS_OK = "ok"
STATUS_HTTP_FAILURE = "http_failure"
#: 请求帽停走（cap 停走 ≠ 出网失败——晨检成因文案分立，corr-F4）
STATUS_CAPPED = "cap"
#: fetched 页有 body 解析零条目（200+WAF 挑战页/改版页不再静默 ok，corr-F2）
STATUS_EMPTY_PARSE = "empty_parse"

#: E-14 open 项随车注记位（2026 停售新规官方原文补核——feed 实证 2026-06
#: vs 媒体 2026-08 未裁决；锚 URL=census §d 考据）。爬拍面只做列表页
#: diff，原文逐字核对按需人查详情页（E-14 维持 open 直到核到）。
E14_VERIFY_NOTES: dict[str, object] = {
    "status": "open",
    "item": "2026 停售新规官方公告原文未逐字核到（E-14 open 延续）",
    "anchors": {
        "2026 春节休市公告": f"{BASE_URL}/xxgk/tzggz/20260113/10051945.html",
        "2020-11-01 财综42号公告": f"{BASE_URL}/xxgk/tzggz/20201023/2185866.html",
    },
    "note": "列表页 diff 命中规则类新公告 → 人查详情页逐字核对后销项",
}

# ---- 列表页解析（纯；两种 li 布局同构：详情锚 + 标题 + (日期) 括号串） ----

#: 公告详情 URL path（entry_key；两形态：主栏 tzggz/YYYYMMDD/id.html 与
#: 子栏 tzgg/{zctz|jcgg|…}/YYYYMMDD/id.html——日期前至多一个子栏段）
_DETAIL_HREF_RE = re.compile(
    r'href="(/xxgk/(?:tzgg|tzggz)/(?:[a-z]+/)?\d{8}/\d+\.html)"'
)
_DATE_RE = re.compile(r"\((\d{4}-\d{2}-\d{2})\)")


def html_headers() -> dict[str, str]:
    """出网头（浏览器画像 + 本站 Referer；值冻结勿顺手统一——WAF 前科）。"""
    return {
        "User-Agent": MAC_CHROME_UA,
        "Referer": f"{BASE_URL}/",
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"),
        "Accept-Language": "zh-CN,zh;q=0.9",
    }


def parse_list_entries(html: str) -> list[dict[str, str]]:
    """
    列表页 → 条目清单（纯；``{entry_key, title, publish_date}``）。

    兼容站内两种 li 布局（2026-11-13 实测）：主列表页（栏别锚+详情锚+
    右浮日期）与足彩子栏（标题锚+摘要+查看详情+日期 span）——逐 ``li``
    块取**详情形态**锚的第一个（标题=锚文本去空白），日期取同块内首个
    ``(YYYY-MM-DD)`` 括号串。同键去重保序。
    """
    entries: dict[str, dict[str, str]] = {}
    for block in re.split(r"<li\b", html)[1:]:
        href = _DETAIL_HREF_RE.search(block)
        if href is None:
            continue
        key = href.group(1)
        title_match = re.search(
            rf'href="{re.escape(key)}"[^>]*>\s*([^<]+?)\s*</a>', block
        )
        if title_match is None:
            continue
        date_match = _DATE_RE.search(block)
        if key not in entries:
            entries[key] = {
                "entry_key": key,
                "title": title_match.group(1),
                "publish_date": date_match.group(1) if date_match else "",
            }
    return list(entries.values())


# ---- 拍编排（news_pit 先例：幂等心跳/诚实停/预算帽） ----


@dataclass
class LotteryGovBeatStats:
    """一次周拍的统计（拍行入 lottery_gov_beats）。"""

    beat_date: str = ""
    observed_at: str = ""
    requests: int = 0
    pages: int = 0
    new_entries: int = 0
    entries_seen: int = 0
    status: str = STATUS_OK
    stopped: str | None = None  # http_failure|cap|done_today


def stats_dict(stats: LotteryGovBeatStats) -> dict[str, object]:
    """统计 → 日志/CLI 字典。"""
    return dict(stats.__dict__)


def _fetch_page(client: httpx.Client, url: str) -> httpx.Response:
    """拉一页（raise_for_status——HTTP 4xx/5xx 按失败诚实停）。"""
    response = client.get(url, headers=html_headers(), timeout=REQUEST_TIMEOUT_SECONDS)
    response.raise_for_status()
    return response


def run_lottery_gov_beat(
    store: CorpusStore,
    client: httpx.Client,
    *,
    now: datetime | None = None,
    request_cap: int | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], str] = utc_now_iso,
) -> LotteryGovBeatStats:
    """
    推进一次周拍：两列表页字节快照落 raw + 条目 diff + 拍行落账。

    幂等：同日已 ok 重跑零请求心跳（news_pit 先例——ok 行即该日记录）。
    页间 ``REQUEST_GAP_SECONDS`` 礼貌间距；首页失败即诚实停（第二页
    次拍自续——raw 键带拍日不覆写）。HTTP 失败按 TLS/WAF 前科归因如实
    报告（status=http_failure），不重试硬闯。fetched 页有 body 解析零条目
    （200+WAF 挑战页/改版页形态）=``empty_parse`` 拍行（corr-F2——零解析
    静默 ok 会让晨检永绿）；空 body（合法空拍）仍 ok，两者分立。
    clock/sleeper 注入口只服务测试接缝。
    """
    beat_date = (now or datetime.now(UTC)).date().isoformat()
    stats = LotteryGovBeatStats(beat_date=beat_date, observed_at=clock())
    prior = store.lottery_gov_beats(limit=1)
    if (
        prior
        and str(prior[0]["beat_date"]) == beat_date
        and str(prior[0]["status"]) == STATUS_OK
    ):
        stats.stopped = "done_today"
        return stats
    cap = BEAT_REQUEST_CAP if request_cap is None else request_cap
    parsed_all: dict[str, dict[str, str]] = {}
    status = STATUS_OK
    saw_body = False  # fetched 页 body 非空标记（空 body 与有 body 零解析分立）
    for index, (page_id, url) in enumerate(LIST_PAGES):
        if index and stats.requests >= cap:
            stats.stopped = stats.stopped or STATUS_CAPPED
            status = stats.stopped
            break
        try:
            response = _fetch_page(client, url)
        except httpx.HTTPError as exc:
            logger.warning(
                "lottery-gov 页 {} 拉取失败: {}: {}", page_id, type(exc).__name__, exc
            )
            stats.requests += 1
            stats.stopped = "http_failure"
            status = STATUS_HTTP_FAILURE
            break
        stats.requests += 1
        stats.pages += 1
        body = response.content
        store.ingest_raw(PROVIDER, DATASET, f"{beat_date}_{page_id}", body, ext=".html")
        if body.strip():
            saw_body = True
        # 解码优先响应头 charset（httpx 已从头解析，GBK 页可读——corr-F6），
        # 无头回落 UTF-8 replace（httpx default_encoding 同旧行为）
        for entry in parse_list_entries(response.text):
            parsed_all.setdefault(entry["entry_key"], entry)
        if index < len(LIST_PAGES) - 1:
            sleeper(REQUEST_GAP_SECONDS)
    stats.entries_seen = len(parsed_all)
    if status == STATUS_OK and saw_body and not parsed_all:
        status = STATUS_EMPTY_PARSE
    new_entries = store.insert_lottery_gov_entries(
        parsed_all, first_seen_at=stats.observed_at
    )
    stats.new_entries = new_entries
    stats.status = status
    store.record_lottery_gov_beat(
        {
            "beat_date": stats.beat_date,
            "observed_at": stats.observed_at,
            "requests": stats.requests,
            "status": stats.status,
            "new_entries": stats.new_entries,
            "total_entries": len(store.lottery_gov_known_entries()),
        }
    )
    return stats
