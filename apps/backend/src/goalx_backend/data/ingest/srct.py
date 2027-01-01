"""
源T（srct）轨迹语料采集：CorpusStore 上的按日闭环（规格 v2，票 59 起）。

单命令按日闭环：Over 日页（GB18030）发现 CorpusScope 场次 sid → 逐场按
端点注册表拉页 → 每响应 gzip+sha256 落 CorpusStore raw/ → checkpoint
断点可续。夜班调度/预算/熔断的编排层在 srct_night.py（本模块持有
NightBudget 语义，避免反向依赖）。

**端点集数据驱动（票 59）**：SPEC_ENDPOINTS 是
`.scratch/goalx-quant/collection-spec.md` §一规格表的机器面——先改表再
改码，新端点=一行注册表 + 一对抓取/解析函数；测试 test_ingest_srct_spec
钉死注册表与规格一致（防规格再漂移）。changeDetail 单书亚盘轨迹已按
规格 v2 撤采（历史两端点多庄页即得、当期轨迹由当期班快照自建），数据集
常量留档供存量 silver 口径引用。

口径沿 zucai/srcb 模式：网络薄（固定桌面 UA+对应 Referer）、解析纯函数、
实测样本裁剪单测（书商名一律打码，代称红线）。HTTP 访问套件（用户裁定
2026-09-23）：httpx 客户端 + tenacity 重试 + limits 滑动窗口限流
（MemoryStorage，不依赖外部存储）。防封基线（research/20 §九 定案 4）：
2.4s±0.8s 抖动（间距）、25/分钟滑动窗口（硬顶）、传输失败指数退避重试、
单页失败不炸整跑。端点 URL 模板从 config 注入（代称红线：实名/路径不落
码库，真值进本地 .env）。

三时间口径：源页时间→published_at 属 silver 层；采集只记抓取时刻
fetched_at（observed_at 语义）。行不带 fixture_id——身份绑定后置（定则 1）。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import re
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, timezone
from datetime import date as dt_date
from functools import partial
from pathlib import Path
from typing import Literal, cast

import httpx
from loguru import logger
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from goalx_backend.config import Settings
from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest.shell import DESKTOP_UA
from goalx_backend.data.leagues import (
    CORPUS_SCOPE_LEAGUES,
    apac_early_label_of,
    scope_label_of,
)
from goalx_backend.db import utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.rate_limit import (
    PRIORITY_BACKFILL,
    PriorityTokenBucket,
    RateSpec,
    SlidingWindowLimiter,
    default_limiter,
    srct_priority_bucket,
    throttle,
)

PARSE_VERSION = "srct_day_v1"
SRCT_PROVIDER = "srct"
DAY_DATASET = "day_page"
ODDS_DATASET = "odds_1x2d"
ASIANODDS_DATASET = "asian_odds"  # 亚盘多庄页（规格 v2 端点 3；初/即时/终三组）
OVERDOWN_DATASET = "over_down"  # 大小球多庄页（规格 v2 端点 4；与亚盘多庄同构）
DETAIL_DATASET = (
    "match_detail"  # 详情页（规格 v2 端点 5；xG/阵容/事件/场地，票 66 撤 stats 切此）
)
ANALYSIS_DATASET = "match_analysis"  # 分析页（规格 v2 端点 6；特征面 bronze-only）
STATS_DATASET = "match_stats"  # 47 键技术统计（含 xG，键集逐年演进；票 66 撤切 detail）
# 撤采留档（票 59，规格 v2 裁决）：changeDetail 单书亚盘轨迹不再采集；数据集
# 常量与版本保留——silver odds_change_event 的 ah 面与历史对账仍引用该口径
HANDICAP_DATASET = "asian_handicap"
# odds_change_event 的输入数据集族（票 11 起单一落点：odds 全量/增量构建与
# remat 计数护栏共用，防四处字面量漂移）
ODDS_FAMILY: tuple[str, ...] = (
    ODDS_DATASET,
    HANDICAP_DATASET,
    ASIANODDS_DATASET,
    OVERDOWN_DATASET,
)
# 每解析器独立版本（spec story 8：记录可追溯到确切解析器版本；修一个只
# 重物化其数据集）。day_page=PARSE_VERSION（srct_day_v1）：一行=一日
# CorpusScope 完场清单，silver fixture_universe 的唯一输入（切片 14）
BRONZE_VERSIONS: dict[str, str] = {
    DAY_DATASET: PARSE_VERSION,
    ODDS_DATASET: "srct_odds_v1",
    ASIANODDS_DATASET: "srct_ah_multi_v2",  # v2=初盘组 title 开盘时刻入 bronze
    OVERDOWN_DATASET: "srct_ou_multi_v2",  # 同构同升（v2=initial_at）
    DETAIL_DATASET: "srct_detail_v3",  # v3=两代模板分发（旧模板 2016-2020 入列）
    ANALYSIS_DATASET: "srct_analysis_v3",  # 同（旧模板 2019-2020 数组面同构）
    STATS_DATASET: "srct_stats_v1",
    HANDICAP_DATASET: "srct_hdp_v1",
}

# CorpusScope 15 项（ADR-0010 定案 1）：日页联赛名按字面量精确匹配。
# 欧战两词为 2026-09-23 实测钉死的站点字面量（欧冠杯/欧罗巴杯——资格赛与
# 正赛同名随行，正赛区分已落切片 14 silver fixture_universe 的 stage 列，
# 按开球月窗口派生）；欧会杯（Conference）/欧联U19 等由精确匹配天然排除。
# 定义唯一落点=data/leagues.py（U11 信号③ evaluation 侧同消费，edge-deep
# 票 13 下沉）；此处再导出保持既有公共面不变。
CORPUS_SCOPE: tuple[str, ...] = CORPUS_SCOPE_LEAGUES

# 防封参数（research/20 §九 定案 4）：请求间隔 2.4s±0.8s 均匀抖动（间距）+
# 滑动窗口硬顶 30/分钟（2026-09-28 提速令；jitter 均值 ≈24/min 在顶之下）
JITTER_RANGE: tuple[float, float] = (1.4, 2.6)
RATE_LIMIT_PER_MINUTE = 30
_REQUEST_WINDOW = RateSpec.per_minute(RATE_LIMIT_PER_MINUTE)
# 公开别名（票 65 当期班同窗共用；测试经本属性放宽窗口）
REQUEST_WINDOW = _REQUEST_WINDOW
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_CAP_SECONDS = 60.0
MAX_RETRIES = 3

# 夜班预算（切片 13，research/20 §九 定案 4 + spec story 3/5）：~8K 请求/日
# 上限与连败 5 场熔断；编排（窗口/台账/摘要）在 srct_night.py
NIGHT_REQUEST_CAP = 8000
FAILURE_STREAK_CAP = 5

# 亚太早场五赛事赛后两页补采（Ticket 07 / Ex-R7，G-R1 = 选项 A 定稿）：
# 仅对过去 120 天滚动窗（90d 球员冲击窗 + 30d 冷启动缓冲）内完场的亚太五赛事
# 拉取 match_stats + match_analysis 落入 raw/，严守欧洲 CorpusScope 分母零改动。
APAC_POSTMATCH_LOOKBACK_DAYS = 120
APAC_POSTMATCH_DATASETS: tuple[str, ...] = (STATS_DATASET, ANALYSIS_DATASET)

# 采集深度（票 18 老季分层，Phase2/3 扩展批）：全深=每场全端点；
# 浅深=只 日页+1x2 轨迹 两请求（浅深成员见 SPEC_ENDPOINTS.in_shallow——
# checkpoint 不记跳过端点，升深重跑天然只补深端点）。判定/持久/探针
# 编排在 srct_night.py
DEPTH_FULL = "full"
DEPTH_SHALLOW = "shallow"

# 伪 200/坏响应按内容判别的标记
_CONTENT_404_MARKER = "error_404.gif"
_STATS_MARKER = "var jsonData"

_SID_RE = re.compile(r"analysis\((\d+)\)")
_ROW_FIELDS_RE = re.compile(r"\|?[^|]*\|([^|]+)\|(\d+日\d+:\d+)\|完\|")
_TEAMS_RE = re.compile(r"\|([^|]{2,20})\|(\d+)\|-\|(\d+)\|([^|]{2,20})\|")
# 排名前缀两种形态：联赛内 [17]、跨联赛排名 [西甲8]（欧战行）
_RANK_RE = re.compile(r"\[[^\]]{1,10}\]")


# —— 端点规格注册表（票 59）：collection-spec.md §一 的机器面 ——
# 先改表再改码：新端点=本表一行 + _ENDPOINT_WIRING 一对抓取/解析；
# test_ingest_srct_spec 钉死本表与规格表一致（防漂移契约）。
#
# 状态：active=采集面；retired=撤采留档（数据集常量供存量 silver 引用，
# 不再进采集循环/升深补抓）。票 66 落地后 match_stats 转 retired、
# 四新端点（票 60/61/62）转 active——本表是唯一改动点。
@dataclass(frozen=True)
class SpecEndpoint:
    """规格表一行：数据集 / raw 扩展名 / 深度与状态成员资格。"""

    dataset: str
    ext: str
    per_day: bool = False  # 日页=按日一键（不进每场端点循环）
    in_shallow: bool = False  # 浅深（老季两请求层）是否包含
    status: str = "active"


SPEC_ENDPOINTS: tuple[SpecEndpoint, ...] = (
    SpecEndpoint(DAY_DATASET, ".htm", per_day=True),
    SpecEndpoint(ODDS_DATASET, ".js", in_shallow=True),
    SpecEndpoint(ASIANODDS_DATASET, ".html"),
    SpecEndpoint(OVERDOWN_DATASET, ".html"),
    SpecEndpoint(DETAIL_DATASET, ".html"),
    SpecEndpoint(ANALYSIS_DATASET, ".html"),
    SpecEndpoint(STATS_DATASET, ".html"),
    SpecEndpoint(HANDICAP_DATASET, ".html", status="retired"),
)


def match_endpoint_datasets(
    depth: str = DEPTH_FULL, *, include_legacy_detail: bool = True
) -> tuple[str, ...]:
    """该深度的每场端点数据集（注册表序；浅深只含 in_shallow 成员）。"""
    return tuple(
        spec.dataset
        for spec in SPEC_ENDPOINTS
        if spec.status == "active"
        and not spec.per_day
        and (depth == DEPTH_FULL or spec.in_shallow)
        and (include_legacy_detail or spec.dataset != DETAIL_DATASET)
    )


def deep_endpoint_datasets(*, include_legacy_detail: bool = True) -> tuple[str, ...]:
    """全深独占的每场端点（浅深跳过）：升深补抓判据与中断证据重放集。"""
    shallow = set(match_endpoint_datasets(DEPTH_SHALLOW))
    return tuple(
        d
        for d in match_endpoint_datasets(include_legacy_detail=include_legacy_detail)
        if d not in shallow
    )


def retired_endpoint_datasets() -> tuple[str, ...]:
    """撤采留档数据集（不进采集循环；常量供存量 silver/对账引用）。"""
    return tuple(spec.dataset for spec in SPEC_ENDPOINTS if spec.status == "retired")


# 多庄对比页（亚盘/大小球同构，2026-09-25 实测）：每数据行自带 changeDetail
# 链接（companyID=cid，大小写混见）；页题标记用于真页判别（空表≠坏页，
# 定则 4）；数据行 ≥12 格：勾选/名/盘序 + 初/即时/终三组 + 详情
_MULTI_BOOK_CID_RE = re.compile(r"companyID=(\d+)", re.I)
_ASIANODDS_TITLE_MARKER = "亚指指数"
_OVERDOWN_TITLE_MARKER = "大小指数"
_MULTI_BOOK_MIN_CELLS = 12


def _js_var(text: str, name: str) -> str | None:
    """`var name="v"` / `var name='v'` / `var name=数值` 取值（缺变量 None）。"""
    found = re.search(rf'var {name}\s*=\s*("([^"]*)"|\'([^\']*)\'|[^;]*)', text)
    if found is None:
        return None
    for group in (found.group(2), found.group(3)):
        if group is not None:
            return group
    return found.group(1).strip() or None


def _js_array_rows(text: str, name: str) -> list[str] | None:
    """`name=Array("r1","r2",…);` → 原始行串数组（无此数组 None）。"""
    block = re.search(rf"{name}=Array\((.*?)\);", text, re.S)
    if block is None:
        return None
    return re.findall(r'"([^"]*)"', block.group(1))


class SrctContentError(GoalxError):
    """内容判别失败（伪 200/标记缺失）——确定性坏响应，不退避重试。"""

    default_http_status = 502


class NightStop(GoalxError):
    """夜班停机信号（预算触顶/熔断）——进度已落库，次夜断点续传。"""

    default_http_status = 503

    reason: str = "night_stop"


class BudgetExhausted(NightStop):
    """请求预算触顶（当晚收手；越界误差 ≤ 一场请求串）。"""

    reason = "budget"


class CircuitOpen(NightStop):
    """连败熔断（当晚收手留痕，不再消耗预算试探源端）。"""

    reason = "circuit"


@dataclass
class NightBudget:
    """
    夜班双重护栏：请求预算硬顶 + 连败熔断（spec story 3/5）。

    charge 在闸门内逐请求计（重试也计）；note 记连续失败事件——场级（一场
    任一端点传输失败）与日页级（传输失败/伪 200）共用同一连败计数，连续
    FAILURE_STREAK_CAP 次熔断（源端软封锁最常见的两种形态都落在护栏内），
    任一成功事件清零。
    """

    request_cap: int = NIGHT_REQUEST_CAP
    failure_streak_cap: int = FAILURE_STREAK_CAP
    requests: int = 0
    failure_streak: int = 0

    def charge(self, count: int = 1) -> None:
        """计线上请求；触顶抛 BudgetExhausted（当次请求不再发出）。"""
        self.requests += count
        if self.requests >= self.request_cap:
            raise BudgetExhausted(f"预算触顶 {self.requests}/{self.request_cap}")

    def note(self, failed: bool) -> None:
        """按场记成败；连续失败达 cap 抛 CircuitOpen。"""
        if not failed:
            self.failure_streak = 0
            return
        self.failure_streak += 1
        if self.failure_streak >= self.failure_streak_cap:
            raise CircuitOpen(f"连败 {self.failure_streak} 场熔断")


@dataclass(frozen=True)
class DayMatch:
    """日页一行完赛场次（sid 全站唯一主键）。"""

    sid: str
    league: str
    kickoff_label: str
    home: str
    away: str
    score: str


@dataclass
class SrctCollectStats:
    """一次按日采集的统计（CLI/夜班摘要口径：请求/新增/解析/失败）。"""

    date: str
    scope_sids: list[str] = field(default_factory=list)
    day_page_cached: bool = False
    requests: int = 0  # 全部线上请求（含重试）
    raw_new: int = 0
    skipped: int = 0  # 全端点 raw 缓存的场次
    parsed_ok: int = 0
    parse_failed: dict[str, str] = field(default_factory=dict)
    xg_matches: int = 0  # 统计页解析成功且含 xG 的场数（coverage 摘要）
    stats_nonempty: int = 0  # 统计页 stats 非空场数（票 18 老季深度探针证据）
    asian_odds_nonempty: int = 0  # 亚盘多庄页有报价行场数（同上，票 59 起接管）
    asian_odds_books: int = 0  # 亚盘多庄页逐盘行累计（书商×多盘；CLI 摘要）
    over_down_nonempty: int = 0  # 大小球多庄页有报价行场数（票 60 起）
    over_down_books: int = 0  # 大小球多庄页逐盘行累计（CLI 摘要）
    detail_nonempty: int = 0  # 详情页有技统/首发场数（票 61 起）
    analysis_nonempty: int = 0  # 分析页有特征数据场数（票 62 起）
    bronze_repaired: int = 0  # raw 有而 bronze 缺的本地重解析回补数
    day_page_shape_skips: int = 0  # 日页 sid 行形状解析失败数（票 03 缺账）
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None  # 夜班停机原因（budget/circuit；None=干净跑完）


_TD_RE = re.compile(r"<td([^>]*)>(.*?)</td>", re.S)
_HDP_VAL_RE = re.compile(r"id='hdp_\d+' val='([^']*)'")
#: 行尾最少格数：亚让、进球数、「析」（盘口列按此定位，见 parse_day_page_lines）
_LINE_MIN_CELLS = 3


@dataclass(frozen=True)
class DayLine:
    """日页一行的盘口列（亚让/进球数=该页当时展示的盘口线；完场页即收盘线）。"""

    sid: str
    hdp: str  # 亚让：新页取 hdp_N 的 val，旧页取格内文字；空串=该页无盘口线
    ou: str  # 进球数（同上）
    status: str
    score: str | None


def parse_day_page_lines(html: str) -> list[DayLine]:
    """
    Over 日页 → 逐行的亚让/进球数列（带状态与比分）。

    两代页面同位：都在「析」格前的两格。新页（约 2021 起）带
    ``id='hdp_N' val=…'``，取 val（规范数值）；旧页只有盘口名文字，取文字。
    行形不合（「析」格不在末位）的行不出——宁可少报，不把别格错当盘口线
    （2026-11-30 实测 2016-04-02 页 1,011 行里 1 行不合）。
    """
    lines: list[DayLine] = []
    rows = {row.sid: row for row in parse_schedule_rows(html)}
    for chunk in re.split(r"<tr", html):
        found = _SID_RE.search(chunk)
        if found is None:
            continue
        cells = _TD_RE.findall(chunk)
        if len(cells) < _LINE_MIN_CELLS or "析" not in re.sub(
            r"<[^>]+>", "", cells[-1][1]
        ):
            continue
        row = rows.get(found.group(1))
        if row is None:
            continue
        val = _HDP_VAL_RE.search(cells[-3][0])
        lines.append(
            DayLine(
                sid=row.sid,
                hdp=(
                    val.group(1)
                    if val
                    else re.sub(r"<[^>]+>", "", cells[-3][1]).strip()
                ),
                ou=re.sub(r"<[^>]+>", "", cells[-2][1]).strip(),
                status=row.status,
                score=row.score,
            )
        )
    return lines


def parse_over_page(
    html: str, *, shape_skips: list[int] | None = None
) -> list[DayMatch]:
    """
    Over 日页 → 完赛场次行（无副作用；非完赛/无 sid 行跳过）。

    shape_skips（缺账惯例，ingest-orchestration 票 03）：可选出参计数。
    只计"完赛标记在（联赛/时间/完 齐）而队名/比分形状解析失败"的行——
    这是页改版/数据残缺的真漂移面；完赛标记不在的行（推迟/腰斩/取消，
    Over 页常驻合法非完赛行）照旧静默跳过。
    ponytail: 若改版恰好只吃"完"标记本身，本计数失明——该形态十年未
    见，升级路径=全页 sid 行零解析且零计数时按面级疑点告警。
    """
    matches: list[DayMatch] = []
    for chunk in re.split(r"<tr", html):
        sid = _SID_RE.search(chunk)
        if sid is None:
            continue
        text = re.sub(r"<[^>]+>", "|", chunk)
        text = re.sub(r"&nbsp;", " ", text)
        text = re.sub(r"\|+", "|", text)
        fields = _ROW_FIELDS_RE.match(text)
        teams = _TEAMS_RE.search(text)
        if fields is None or teams is None:
            if fields is not None and shape_skips is not None:
                shape_skips.append(1)  # 完赛标记在 → 真形状漂移
            continue
        matches.append(
            DayMatch(
                sid=sid.group(1),
                league=fields.group(1).strip(),
                kickoff_label=fields.group(2),
                home=_RANK_RE.sub("", teams.group(1)).strip(),
                away=_RANK_RE.sub("", teams.group(4)).strip(),
                score=f"{teams.group(2)}-{teams.group(3)}",
            )
        )
    return matches


#: 日页状态格取值（实测：完/推迟/腰斩/中断；「推」为旧页缩写，「取消」留作字面兜底）
_DAY_STATUSES: frozenset[str] = frozenset({"完", "推", "推迟", "腰斩", "中断", "取消"})
#: 状态格之前至少有「<tr 属性残片」「联赛」「开球」三格
_STATUS_MIN_INDEX = 2
#: 比分占三格：主队进球、"-"、客队进球
_SCORE_CELL_COUNT = 3


def _is_score(cells: list[str]) -> bool:
    """三格是否为比分（"0" "-" "0"）。"""
    return cells[1] == "-" and cells[0].isdigit() and cells[2].isdigit()


@dataclass(frozen=True)
class ScheduleRow:
    """
    日页一行赛程成员（含非完赛状态）。

    与 :class:`DayMatch` 的分工：完赛语料（fixture_universe/day_catalog）只收
    「完」，推迟/腰斩/中断行在两层完赛解析里都被静默跳过——赛历母体因此
    看不到已开赛中止与改期的场（quant-data-repair 票 02/05：瑞超 1211376
    腰斩 0–0 后行政判 0–3，两层赛程均缺）。本类只供独立赛历核对，不进模型输入。
    """

    sid: str
    league: str
    kickoff_label: str
    home: str
    away: str
    score: str | None  # 推迟行无比分格 → None
    status: str


def _day_row_text(chunk: str) -> str:
    """<tr 片段 → 竖线分格文本（parse_over_page 同一归一）。"""
    text = re.sub(r"<[^>]+>", "|", chunk)
    text = re.sub(r"&nbsp;", " ", text)
    return re.sub(r"\|+", "|", text)


def parse_schedule_rows(html: str) -> list[ScheduleRow]:
    """
    Over 日页 → 带状态的赛程成员行（完赛与非完赛同收；无 sid 行跳过）。

    按格位解析：找到状态格后，前两格是联赛与开球，其后依次是主队、
    （有则）比分、客队。排名徽标格（[17]/[西甲8]）与空格在归一后剔除。
    """
    rows: list[ScheduleRow] = []
    for chunk in re.split(r"<tr", html):
        sid = _SID_RE.search(chunk)
        if sid is None:
            continue
        cells = [
            cell
            for cell in (part.strip() for part in _day_row_text(chunk).split("|"))
            if cell and not _RANK_RE.fullmatch(cell)
        ]
        status_at = next(
            (i for i, cell in enumerate(cells[:4]) if cell in _DAY_STATUSES), None
        )
        if status_at is None or status_at < _STATUS_MIN_INDEX:
            continue
        rest = cells[status_at + 1 :]
        if not rest:
            continue  # 状态格即末格（残行）
        home_cell, *tail = rest
        if not home_cell:
            continue
        # 比分格归一后是三格 "0" "-" "0"（与 _TEAMS_RE 的 \d+\|-\|\d+ 同形）
        if len(tail) > _SCORE_CELL_COUNT and _is_score(tail[:_SCORE_CELL_COUNT]):
            score = f"{tail[0]}-{tail[2]}"
            away = tail[_SCORE_CELL_COUNT]
        else:
            score = None
            away = tail[0] if tail else ""
        if not away or (score is None and cells[status_at] == "完"):
            # 完赛行无比分=形状漂移（同 parse_over_page 的跳过口径）
            continue
        rows.append(
            ScheduleRow(
                sid=sid.group(1),
                league=cells[status_at - 2],
                kickoff_label=cells[status_at - 1],
                home=_RANK_RE.sub("", home_cell).strip(),
                away=_RANK_RE.sub("", away).strip(),
                score=score,
                status=cells[status_at],
            )
        )
    return rows


def scope_label(league: str, scope: tuple[str, ...] = CORPUS_SCOPE) -> str | None:
    """
    日页原始赛事标签 → CorpusScope 名；不在范围=None。

    字面同名直接命中；已确认的标签差（瑞超↔「瑞典超」，续修批 2）经
    ``RAW_LABEL_TO_SCOPE`` 归一——精确映射，不做前缀/模糊并入。判据单源在
    :func:`goalx_backend.data.leagues.scope_label_of`（下层消费方不必上翻到本模块）。
    """
    return scope_label_of(league, scope)


def filter_scope(
    matches: list[DayMatch], scope: tuple[str, ...] = CORPUS_SCOPE
) -> list[DayMatch]:
    """按 CorpusScope 过滤（字面同名或已确认标签差）；联赛归一为 scope 名。"""
    out: list[DayMatch] = []
    for m in matches:
        label = scope_label(m.league, scope)
        if label is None:
            continue
        out.append(m if label == m.league else replace(m, league=label))
    return out


def is_content_404(text: str) -> bool:
    """GBK 404 伪 200 按内容判别（HTTP 200 但页面是 404 图）。"""
    return _CONTENT_404_MARKER in text


def decode_day_page(body: bytes) -> str:
    """日页 GB18030 解码（容忍替换，raw 字节已另存）。"""
    return body.decode("gb18030", errors="replace")


def decode_odds_js(body: bytes) -> str:
    """1x2d 轨迹 JS 解码（UTF-8+BOM）。"""
    return body.decode("utf-8-sig", errors="replace")


def parse_odds_page_names(body: bytes) -> tuple[str | None, str | None]:
    """
    1x2d 轨迹页 → (hometeam, guestteam) 英文名（identity-alias 票 01）。

    源页同时携带中英双名（``hometeam_cn``/``hometeam`` var 对）；中文 meta
    归 parse_odds_page，此处只取英文名供身份登记——不动 game 数组语义与
    采集热路径，历史归档与增量重解析同一条零网络路径。
    """
    text = decode_odds_js(body)
    return _js_var(text, "hometeam"), _js_var(text, "guestteam")


def _fetch_bytes(
    client: httpx.Client, url: str, *, referer: str | None = None
) -> bytes:
    """GET 原始字节（Mac-Chrome UA 常驻；vip/zq 域须带 Referer）。"""
    headers = {"User-Agent": DESKTOP_UA}
    if referer is not None:
        headers["Referer"] = referer
    response = client.get(url, headers=headers, timeout=30.0)
    response.raise_for_status()
    return response.content


def fetch_day_page(client: httpx.Client, settings: Settings, date: str) -> bytes:
    """拉一日 Over 页原始字节；伪 200 抛 SrctContentError。"""
    body = _fetch_bytes(
        client, settings.srct_day_url.format(date=date.replace("-", ""))
    )
    if is_content_404(decode_day_page(body)):
        msg = f"day page {date}: 伪 200（404 内容）"
        raise SrctContentError(msg)
    return body


def fetch_odds_js(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场 1x2d 轨迹原始字节（内容判别在解析层）。"""
    return _fetch_bytes(
        client,
        settings.srct_odds_url.format(sid=sid),
        referer=settings.srct_odds_referer.format(sid=sid),
    )


def fetch_asianodds_page(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场亚盘多庄页原始字节（UTF-8；vip 域 2026-09-26 起强制 Referer）。"""
    return _fetch_bytes(
        client,
        settings.srct_asianodds_url.format(sid=sid),
        referer=settings.srct_odds_referer.format(sid=sid),
    )


def fetch_sharp_ah_detail(
    client: httpx.Client,
    settings: Settings,
    sid: str,
    *,
    cid: str = "47",
) -> bytes:
    """Fetch sharp AH change-detail trajectory page (default Pinnacle ``cid=47``)."""
    if not settings.srct_sharp_ah_detail_url:
        msg = "GOALX_SRCT_SHARP_AH_DETAIL_URL 未配置"
        raise RuntimeError(msg)
    return _fetch_bytes(
        client,
        settings.srct_sharp_ah_detail_url.format(sid=sid, cid=cid),
        referer=settings.srct_odds_referer.format(sid=sid)
        if settings.srct_odds_referer
        else None,
    )


SHARP_AH_DETAIL_DATASET = "sharp_ah_detail"
SHARP_AH_DETAIL_BRONZE_VERSION = "srct_sharp_ah_detail_v1"
_HALF_AH_MIN_CELLS = 5


def parse_half_ah_quotes(body: bytes) -> list[dict[str, object]]:
    """Extract half-time handicap quotes from UTF-8 or GBK/GB18030 AH detail HTML."""
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = body.decode("gb18030", errors="replace")
    if is_content_404(text):
        raise SrctContentError("sharp_ah_detail: 伪 200（404 内容）")
    quotes: list[dict[str, object]] = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, flags=re.S | re.I):
        cells = [
            _clean_html(raw)
            for raw in re.findall(r"<td\b[^>]*>(.*?)</td>", row, flags=re.S | re.I)
        ]
        if len(cells) < _HALF_AH_MIN_CELLS:
            continue
        if "半场" not in cells[0] and not re.search(r"\bHT\b", cells[0], flags=re.I):
            continue
        quotes.append(
            {
                "label": cells[0],
                "home_water": cells[1],
                "line_raw": cells[2],
                "away_water": cells[3],
                "observed_raw": cells[4],
            }
        )
    return quotes


def fetch_overdown_page(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场大小球多庄页原始字节（UTF-8；vip 域 2026-09-26 起强制 Referer）。"""
    return _fetch_bytes(
        client,
        settings.srct_overdown_url.format(sid=sid),
        referer=settings.srct_odds_referer.format(sid=sid),
    )


def fetch_detail_page(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场详情页原始字节（live 主机，UTF-8；实测免 Referer，2026-09-25）。"""
    return _fetch_bytes(client, settings.srct_detail_url.format(sid=sid))


def fetch_analysis_page(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场分析页原始字节（zq 主机，UTF-8；zq 域 2026-09-26 起强制 Referer）。"""
    return _fetch_bytes(
        client,
        settings.srct_analysis_url.format(sid=sid),
        referer=settings.srct_odds_referer.format(sid=sid),
    )


def fetch_stats_page(client: httpx.Client, settings: Settings, sid: str) -> bytes:
    """拉一场 47 键统计页原始字节（UTF-8；实测免 Referer）。"""
    return _fetch_bytes(client, settings.srct_stats_url.format(sid=sid))


def parse_odds_page(body: bytes) -> dict[str, object]:
    """
    1x2d 轨迹页（UTF-8+BOM）→ 元数据 + game/gameDetail 原始行数组。

    行保留 | 分隔原串（bronze 贴源；字段规范化归 silver 层）。缺 game
    数组（伪 200/改版）抛 SrctContentError。
    """
    text = decode_odds_js(body)
    game = _js_array_rows(text, "game")
    if game is None:
        msg = "odds: 缺 game 数组（伪 200 或坏响应）"
        raise SrctContentError(msg)
    game_detail = _js_array_rows(text, "gameDetail") or []
    return {
        "meta": {
            "league": _js_var(text, "matchname_cn"),
            "home": _js_var(text, "hometeam_cn"),
            "away": _js_var(text, "guestteam_cn"),
            "match_time": _js_var(text, "MatchTime"),
            "schedule_id": _js_var(text, "ScheduleID"),
        },
        "game": game,
        "game_detail": game_detail,
    }


def _quote_triple(cells: list[str], start: int) -> dict[str, str | None]:
    """水|线|水 三格 → 贴源报价组（值归一归 silver；空串为源页空格）。"""
    keys = ("home_water", "line", "away_water")
    return {keys[i]: cells[start + i].strip() or None for i in range(3)}


# 初盘组 td 的 title=开盘时刻（"YYYY-MM-DD HH:MM" 北京钟面；三格共用同时刻，
# 2026-10-01 实测历史页/当期 live 页同形态：仅初盘组带 title，即时/终组无时刻）
_INITIAL_AT_RE = re.compile(r'title="(\d{4}-\d{2}-\d{2} \d{2}:\d{2})"')


def _initial_at(attrs: list[str]) -> str | None:
    """初盘组（格 3-5）td 标签 → 开盘时刻；无 title 行（空盘/无报价）None。"""
    for attr in attrs[3:6]:
        found = _INITIAL_AT_RE.search(attr)
        if found is not None:
            return found.group(1)
    return None


def _top_tables(text: str) -> list[str]:
    """顶层 table 内容列表（深度扫描；嵌套表归父表，防 sloppy HTML 误配对）。"""
    out: list[str] = []
    depth = 0
    start = 0
    for m in re.finditer(r"<table[^>]*>|</table>", text, re.I):
        if m.group(0).startswith("<table"):
            if depth == 0:
                start = m.end()
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                out.append(text[start : m.start()])
    return out


# 矩阵数据行 td 的格底色（图例钉死 2026-10-01：早餐盘/即时盘=盘前两态、
# 走地盘=场内；与"空比分=盘前"双信号互验 8 文件全吻合）
_MATRIX_BG_RE = re.compile(r"background:\s*(#[0-9A-Fa-f]{6})")
# 矩阵变化时间列（页尾右二/右一 = 比分|变化时间，时间 "M-D(D) H(H):MM" 无年份）
_CHANGE_TIME_RE = re.compile(r"^\d{1,2}-\d{1,2} \d{1,2}:\d{2}$")
# 矩阵列=站点固定 11 家书商模板（2026-10-01 实测 120 页 120 稳定：表头名
# 序恒定、列绑书商身份非当页汇总顺序——cid22 缺席页其列恒空，汇总首现序
# 会错位；遮罩名每场轮换不可名字 join，只能模板钉死）
_MATRIX_TEMPLATE_CIDS: tuple[str, ...] = (
    "1",
    "3",
    "8",
    "12",
    "14",
    "17",
    "22",
    "24",
    "31",
    "35",
    "42",
)


def _parse_change_matrix(text: str) -> tuple[list[str], list[dict[str, object]]]:
    """
    变价矩阵表（页下方大表）→ (列名, 变化行)。

    表结构（2026-10-01 实测钉死）：表头 th=固定 11 家书商遮罩名+比分+变化
    时间；数据行严格 13 格、恰一书商格有值（线+双水 span），格底色=报价
    相位（#dcfbff 早餐盘/#FFFFFF 即时盘/#eaeaff 走地盘），比分空=盘前、
    时间无年份（年归 silver 按开球锚推）。行序新→旧（贴源保留，source
    order=文档序）。列 i ↔ _MATRIX_TEMPLATE_CIDS[i]。仅跟主盘（盘1）轨迹：
    矩阵首条盘前盘口=盘1 终线吻合（85/87）。
    """
    names: list[str] = []
    changes: list[dict[str, object]] = []
    matrix = next((t for t in _top_tables(text) if "变化时间" in t), None)
    if matrix is None:
        return names, changes
    for chunk in matrix.split("</tr>"):
        if "<th" in chunk and not names:
            names = [n.strip() for n in re.findall(r"<th[^>]*>([^<]*)</th>", chunk)]
            continue
        tds = re.findall(r"<td([^>]*)>(.*?)</td>", chunk, re.S | re.I)
        if not names or len(tds) != len(names):
            continue
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
            for _, inner in tds
        ]
        score = cells[-2]
        time_raw = cells[-1]
        for idx in range(len(names) - 2):
            if not cells[idx]:
                continue  # 该书商此刻无变化（空=无数据；模板书商缺席=整列空）
            inner = tds[idx][1]
            line_raw = re.split(r"<br", inner, maxsplit=1)[0]
            line_raw = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", line_raw)).strip()
            waters = [
                w.strip() or None
                for w in re.findall(r"<span[^>]*>([^<]*)</span>", inner)
            ]
            bg = _MATRIX_BG_RE.search(tds[idx][0])
            changes.append(
                {
                    "cid": (
                        _MATRIX_TEMPLATE_CIDS[idx]
                        if idx < len(_MATRIX_TEMPLATE_CIDS)
                        else ""
                    ),
                    "name_raw": names[idx],
                    "time": time_raw if _CHANGE_TIME_RE.match(time_raw) else None,
                    "score": score or None,
                    "line": line_raw or None,
                    "home_water": waters[0] if len(waters) > 0 else None,
                    "away_water": waters[1] if len(waters) > 1 else None,
                    "bg": bg.group(1) if bg else None,
                }
            )
    return names[: max(len(names) - 2, 0)], changes


def _parse_multi_book_page(
    body: bytes, title_marker: str, label: str
) -> dict[str, object]:
    """
    多庄对比页公共行解析（亚盘 AsianOdds_n / 大小球 OverDown_n 同构）。

    汇总表行结构（2026-09-25 实测，两页同 13 格）：勾选|公司名+状态|盘序
    |初(水线水)|即时(水线水)|终(水线水)|详情，每行一 changeDetail 链接
    =一书一盘。多盘=同书商同时挂的相邻盘口档位（盘1=主盘，盘2/3/4=备选
    档），各一组三报价。三组贴源存原文——
    - initial=初盘（页方口径，可能与 changeDetail 首行水位差一拍：后者有截断先例）；
    - latest=抓取时点最新价（完场后=场内末价，2026-09-25 实测与存档 92' 临场行一致）；
    - close=终盘（完场后=盘前末价，实测与 changeDetail 盘前末行逐值一致）。

    initial_at=初盘组 title 开盘时刻（v2 起；贴源北京钟面字符串）。
    changes=页下方变价矩阵（v2 起；主盘轨迹，见 _parse_change_matrix）。

    内容判别（定则 4 空≠无）：页题标记在而零书商行=合法空表（老场无报价，
    照常返回 []）；标记缺/伪 200 图=坏响应抛 SrctContentError。公司名原串
    入 bronze（语料数据面；repo 侧一律代称/打码）。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if title_marker not in text or is_content_404(text):
        msg = f"{label}: 非多庄对比页（伪 200 或改版）"
        raise SrctContentError(msg)
    books: list[dict[str, object]] = []
    for chunk in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
        cid = _MULTI_BOOK_CID_RE.search(chunk)
        if cid is None:
            continue
        cell_tags = re.findall(r"<t[dh][^>]*>", chunk, re.I)
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", cell)).strip()
            for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", chunk, re.S | re.I)
        ]
        if len(cells) < _MULTI_BOOK_MIN_CELLS:
            continue
        books.append(
            {
                "cid": cid.group(1),
                "name_raw": cells[1],  # 公司名+封/即状态原串（silver 层代称化）
                "multi": cells[2] or "盘1",  # 多盘标记（盘2/盘3/…；空=主盘）
                "initial": _quote_triple(cells, 3),
                "initial_at": _initial_at(cell_tags),
                "latest": _quote_triple(cells, 6),
                "close": _quote_triple(cells, 9),
            }
        )
    columns, changes = _parse_change_matrix(text)
    return {"books": books, "columns": columns, "changes": changes}


def parse_asianodds_page(body: bytes) -> dict[str, object]:
    """亚盘多庄页 → {"books", "columns", "changes"}（见 _parse_multi_book_page）。"""
    return _parse_multi_book_page(body, _ASIANODDS_TITLE_MARKER, "asianodds")


def parse_overdown_page(body: bytes) -> dict[str, object]:
    """
    大小球多庄页（UTF-8）→ {"books", "columns", "changes"}。

    与亚盘多庄同构（行语义见 _parse_multi_book_page），差异仅线值语义：
    line=进球数盘口线（"2.5/3" 等），水=大球/小球水位（票面口径：大球/进球数）。
    """
    return _parse_multi_book_page(body, _OVERDOWN_TITLE_MARKER, "overdown")


# detail 详情页（live 主机，UTF-8，规格 v2 端点 5）：页题标记=现场分析。
# 分区结构（2026-09-25 实测历史页 2025-05）：技统条 li.lists>div.data 三
# span（主/名/客，当期页含 xG 行）；事件 eventtable>li；阵容 homeN/guestN
# 标题（队名+阵型+教练）+ plays>home/guest 首发块（em.num+名）+ 替补块
# （name>i 号）；头部 场地/天气/温度。xG 历史页可缺（老页真无，非坏页）。
_DETAIL_TITLE_MARKER = "现场分析"
_DETAIL_TECH_MIN_SPANS = 3  # 技统条行最少 span 数（主/名/客）
_DETAIL_KICKOFF_RE = re.compile(r"var strTime = '([^']+)'")
_DETAIL_VENUE_RE = re.compile(r"场地：\s*(.+?)\s*天气：\s*(.+?)\s*温度：\s*(\S+)")
_DETAIL_REFEREE_RE = re.compile(r"主裁判[:：]\s*([^\s<]+)")
_DETAIL_FORMATION_RE = re.compile(r"\d+(?:-\d+)+")
_DETAIL_COACH_RE = re.compile(r"主教练[:：]\s*([^)<]+)")
# —— 首发三形态（edge-correct 票 11 E-70 修复；票 07 考古定代）——
# 现代（2024-25 尾起）：em.num 号+name div（下行 EM 规则，现行服务窗）。
# 形态A（2020-24 主形态）：<i>号</i> 先于 name div（<i> 在 name div 外），
# 替补仍 name div 内 <i>（两形态 i 位置互斥，规则序防串）。
# 形态B（2020-22 five 容器页）：号码融合锚文本「N 名」，首发/替补块内
# 形态同构——按 plays/backupPlay 节归属（替补容器两代变体 backupPlay /
# backupPlay backupPlay2；E0/E1 2019-26 raw 普查：变体 6,524/6,524 页、
# plain 0 页）。
_DETAIL_STARTER_EM_RE = re.compile(r'<em class="num">\s*(\d+)\s*</em>')
_DETAIL_STARTER_I_RE = re.compile(
    r"<i>\s*(\d+)\s*</i>\s*<div class='name'><a[^>]*>([^<]+)</a>"
)
_DETAIL_NAME_ANCHOR_RE = re.compile(r"<div class='name'><a[^>]*>([^<]+)</a>")
_DETAIL_BENCH_I_RE = re.compile(
    r"<div class='name'><i>\s*(\d+)\s*</i><a[^>]*>([^<]+)</a>"
)
_DETAIL_NUM_NAME_RE = re.compile(r"\s*(\d+)\s+(.+)")  # 号码融合锚文本（B 形态）
_DETAIL_PID_URL_RE = re.compile(r"player/\d+/(\d+)\.html")  # pid 缺 setImgUrl 时兜底
# 主客容器标记（v3 同款宽容形态：home five 等后缀 class 变体页实测在库）
_DETAIL_CONTAINER_RES = (
    re.compile(r'class="home[^"]*"'),
    re.compile(r'class="guest[^"]*"'),
)


def _clean_html(fragment: str) -> str:
    """去标签压空白（事件/头部等贴源清洗共用）。"""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment)).strip()


def _detail_tech(text: str) -> list[dict[str, str]]:
    """技统条 li.lists → (home, name, away) 三元组（值贴源字符串）。"""
    rows: list[dict[str, str]] = []
    for data in re.findall(
        r"<li class='lists'>.*?<div class='data'>(.*?)</div>", text, re.S
    ):
        cells = [
            _clean_html(c) for c in re.findall(r"<span[^>]*>(.*?)</span>", data, re.S)
        ]
        cells = [c for c in cells if c]
        if len(cells) >= _DETAIL_TECH_MIN_SPANS:
            rows.append({"home": cells[0], "name": cells[1], "away": cells[2]})
    return rows


def _detail_lineup(text: str) -> dict[str, object]:
    """
    阵容区：首发三形态与替补两形态提取（形态定义见模块常量注记）。

    主客归属=该条目之前最近一次 class="home…"/"guest…" 容器标记（骨架实测：
    plays>home 首发块→guest 首发块→替补 home/guest 块顺序稳定；home five
    等后缀变体页按 v3 同款前缀匹配）。pid 取 setImgUrl(pid) 的球员 id，
    缺则 player URL 兜底（同 id，形态B 页实测唯一 pid 载体）；队长标=紧邻
    条目前的 captain div。
    """
    start = text.find("首发阵容")
    seg = text[start:] if start >= 0 else ""
    markers = sorted(
        (m.start(), cls)
        for cls, pattern in zip(("home", "guest"), _DETAIL_CONTAINER_RES, strict=True)
        for m in pattern.finditer(seg)
    )
    backup_at = seg.find('class="backupPlay')  # 前缀：两代变体统一命中
    hurt_at = seg.find('class="hurtPlay"')
    starters: dict[str, list[dict[str, object]]] = {"home": [], "guest": []}
    bench: dict[str, list[dict[str, object]]] = {"home": [], "guest": []}
    for m in re.finditer(r"<div class='play'[^>]*>(.*?)</span>", seg, re.S):
        chunk = m.group(0)
        side = next((cls for pos, cls in reversed(markers) if pos <= m.start()), "home")
        entry: dict[str, object] = {
            "pid": None,
            # 队长标在 play 块内部（<div class="captain"> 先于球员 span）
            "captain": 'class="captain"' in chunk,
        }
        pid = re.search(r"setImgUrl\((\d+)\)", chunk)
        if pid is None:
            pid = _DETAIL_PID_URL_RE.search(chunk)
        if pid is not None:
            entry["pid"] = pid.group(1)
        num = _DETAIL_STARTER_EM_RE.search(chunk)
        if num is not None:
            name = _DETAIL_NAME_ANCHOR_RE.search(chunk)
            entry.update(num=num.group(1), name=name.group(1) if name else None)
            starters[side].append(entry)
            continue
        form_a = _DETAIL_STARTER_I_RE.search(chunk)
        if form_a is not None:
            entry.update(num=form_a.group(1), name=form_a.group(2))
            starters[side].append(entry)
            continue
        bench_num = _DETAIL_BENCH_I_RE.search(chunk)
        if bench_num is not None:
            entry.update(num=bench_num.group(1), name=bench_num.group(2))
            bench[side].append(entry)
            continue
        # 形态B：号码融合锚文本——backupPlay 节前=首发、节内=替补；伤停节
        # （hurtPlay，display:none 伤病名单）对形态B不入账（em.num/name>i
        # 两旧规则沿用历史行为不设节界——现代页 hurtPlay 缺席、2019-24 页
        # 伤停块罕见空容器，实测 bench 计数未受染）
        anchor = _DETAIL_NAME_ANCHOR_RE.search(chunk)
        if anchor is None or (hurt_at >= 0 and m.start() >= hurt_at):
            continue
        num_name = _DETAIL_NUM_NAME_RE.fullmatch(anchor.group(1))
        if num_name is None:
            continue
        entry.update(num=num_name.group(1), name=num_name.group(2).strip())
        target = starters if backup_at < 0 or m.start() < backup_at else bench
        target[side].append(entry)
    return {
        "home_starters": starters["home"],
        "away_starters": starters["guest"],
        "home_bench": bench["home"],
        "away_bench": bench["guest"],
    }


def parse_detail_page(body: bytes) -> dict[str, object]:
    """
    Detail 详情页（UTF-8）→ meta/tech/events/lineup 分区（bronze 贴源）。

    分区缺=空（老页无 xG/裁判等，空≠无，定则 4）；页题标记缺/伪 200 图
    =坏响应抛 SrctContentError。与旧 47 键 stats 端点并存（票 61 expand：
    独立数据集 match_detail，撤切在票 66）。事件保留清洗串（进球/助攻/
    换人原文），字段级解读归 silver。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if _DETAIL_TITLE_MARKER not in text or is_content_404(text):
        msg = "detail: 非详情分析页（伪 200 或改版）"
        raise SrctContentError(msg)
    head_window = _clean_html(
        text[: text.find("首发阵容") if "首发阵容" in text else 4000]
    )
    venue = _DETAIL_VENUE_RE.search(head_window)
    referee = _DETAIL_REFEREE_RE.search(head_window)
    formations: dict[str, str | None] = {}
    coaches: dict[str, str | None] = {}
    for side, cls in (("home", "homeN"), ("away", "guestN")):
        block = re.search(rf'class="{cls}"[^>]*>(.*?)</div>', text, re.S)
        if block is not None:
            seg = block.group(1)
            fmt = _DETAIL_FORMATION_RE.search(_clean_html(seg))
            coach = _DETAIL_COACH_RE.search(seg)
            formations[side] = fmt.group(0) if fmt else None
            coaches[side] = coach.group(1).strip() if coach else None
    event_start = text.find("eventtable")
    events = (
        [
            _clean_html(li)
            for li in re.findall(
                r"<li[^>]*>(.*?)</li>", text[event_start : event_start + 12000], re.S
            )
            if _clean_html(li)
        ]
        if event_start >= 0
        else []
    )
    tech = _detail_tech(text)
    kickoff = _DETAIL_KICKOFF_RE.search(text)
    return {
        "meta": {
            "home": _js_var(text, "homeTeamName"),
            "away": _js_var(text, "guestTeamName"),
            "kickoff": kickoff.group(1) if kickoff else None,
            "venue": venue.group(1).strip() if venue else None,
            "weather": venue.group(2).strip() if venue else None,
            "temperature": venue.group(3) if venue else None,
            "referee": referee.group(1) if referee else None,
            "home_formation": formations.get("home"),
            "away_formation": formations.get("away"),
            "home_coach": coaches.get("home"),
            "away_coach": coaches.get("away"),
        },
        "tech": tech,
        "has_xg": any(
            "xg" in r["name"].lower() or "预期进球" in r["name"] for r in tech
        ),
        "events": events,
        "lineup": _detail_lineup(text),
    }


# 分析页（zq 主机，UTF-8，规格 v2 端点 6）：特征面，bronze-only（票 62——
# silver 消费按 YAGNI 挂起，特征线开票时再接）。数据层=JS 数组 var（近况/
# 交战/盘路对比/积分榜），未来五场在 HTML 表（单格行=队名切换主客块）。
_ANALYSIS_TITLE_MARKER = "数据分析"
_ANALYSIS_ARRAY_VARS: tuple[tuple[str, str], ...] = (
    # (payload 键, 源 var 名)——键贴源 var 名，零转译；silver 层再语义化
    ("h_data", "h_data"),  # 主队近况（近 47 行）
    ("a_data", "a_data"),  # 客队近况
    ("h2_data", "h2_data"),  # 主队近况（主客拆分口径）
    ("a2_data", "a2_data"),
    ("v_data", "v_data"),  # 交战历史（h2h）
    ("Vs_hOdds", "Vs_hOdds"),  # 盘路对比（逐书，行首 scheduleId+cid）
    ("Vs_eOdds", "Vs_eOdds"),  # 欧赔对比（逐书）
    ("homeScoreStr", "homeScoreStr"),  # 主队积分榜
    ("guestScoreStr", "guestScoreStr"),  # 客队积分榜
)
_ANALYSIS_FUTURE_DATE_RE = re.compile(r"\d{2}-\d{2}")
_ANALYSIS_FUTURE_HEADER = frozenset(("时间", "赛事", "对阵", "分析", "直播", "相隔"))
_ANALYSIS_HOME_BLOCK = 1  # 单格行（队名块头）计数：1=主队块，>1=客队块

# —— 解析器 v3（backtest-decade A组票 01/02）：站点 2020 换模板前的旧模板 ——
# detail 旧模板 2016-01→2020 尾 19,878 张、analysis 旧模板 2019-2020 5,841
# 张，v2 守卫按设计跳过（门⑤ template_mismatch 桶）。v3 与 v2 并存（版本
# 函数隔离：v2 函数与既有行不动），分发入口按页内标记路由，重物化经既有
# append_bronze 回补通道零网络重跑。payload 形状与 v2 同构——silver
# match_detail/match_analysis 摘要面零改动即扩窗。
#
# 旧模板 detail（真树实测钉死）：页题/表头标记=「详细事件」（新模板页亦
# 含此串——分发先查新标记）；技统 th 两代变体（2016「技术统计」/2017+
# 「本场技术统计」），行=bar|主值|名|客值|bar 五格；事件表首行=半场比分
# 行（colspan 3 格天然跳过），行=主侧|主图标|时刻|客图标|客侧，2016 图标
# 无 title——事件语义取页内图例（bf_img/N.png→标签）；阵容=teamNames
# （队名+阵型）+ plays 容器（class="home five"/"home"，号+名融合在锚文本，
# pid 在 player URL，无队长标）+ backupPlay 替补块；无 xG/裁判/教练
# （真无，空≠无，定则 4）。
_DETAIL_V3_MARKER = "详细事件"
# 技统/事件表数据行固定 5 格（bar|主|名|客|bar / 主|图标|时刻|图标|客）
_DETAIL_V3_ROW_CELLS = 5
# 头部清洗窗（场地/裁判行所在；v2 按锚文本定位，旧模板无稳定锚取定窗）
_DETAIL_V3_HEAD_BYTES = 20000
_DETAIL_V3_TECH_TH_RE = re.compile(r"<th[^>]*>(?:本场)?技术统计</th>")
_DETAIL_V3_EVENT_TH_RE = re.compile(r"<th[^>]*>详细事件</th>")
_V3_KICKOFF_RE = re.compile(  # 旧模板两页共用（v2 版要求等号两侧带空格）
    r"var strTime\s*=\s*'([^']+)'"
)
_DETAIL_V3_NAME_SPAN_RE = re.compile(r'<span class="name">([^<]+)</span>')
# 加时分钟可达 100'-120'+（欧冠杯等两回合赛制页实测 210 行）——三位数
_DETAIL_V3_EVENT_TIME_RE = re.compile(r"\d{1,3}(?:\+\d{1,2})?'")
_DETAIL_V3_ICON_RE = re.compile(r"/images/bf_img/(\d+)\.png")
_ICON_LEGEND_RE = re.compile(
    r'<div class="icon">\s*<img src="/images/bf_img/(\d+)\.png"\s*/>([^<]*)</div>'
)
# play 开标签（两种引号形态并存）；条目切片=到下一 play 开标签（部分页
# play 块无 span 包裹，不能以 </span> 收口——真树 sid 1549846 实测）
_DETAIL_V3_PLAY_OPEN_RE = re.compile(r"<div class=['\"]play['\"]")
_DETAIL_V3_CONTAINER_RES = (
    re.compile(r'class="home[^"]*"'),
    re.compile(r'class="guest[^"]*"'),
)
# 头部三段独立提取（v2 三段同串在 2016 仅场地页连坐丢 venue——2,063 页
# 实测；raw 文本惰性到下一标签/标签词，各段独立降级）
_V3_VENUE_RE = re.compile(r"场地：\s*(.+?)(?:天气：|<)", re.S)
_V3_WEATHER_RE = re.compile(r"天气：\s*(.+?)(?:温度：|<)", re.S)
_V3_TEMPERATURE_RE = re.compile(r"温度：\s*([^\s<]+)")


def _clean_source(fragment: str) -> str:
    """去标签压空白并剥 &nbsp;（旧模板表格格清洗；v2 _clean_html 无 nbsp 面）。"""
    return re.sub(
        r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment.replace("&nbsp;", " "))
    ).strip()


def _seg_until(text: str, start: int, stops: tuple[str, ...]) -> str:
    """从 start 起的段，截至首个命中的停界标（无命中=到文尾）。"""
    end = len(text)
    for stop in stops:
        pos = text.find(stop, start)
        if pos >= 0:
            end = min(end, pos)
    return text[start:end]


def _detail_v3_team(text: str, team_id: str) -> str | None:
    """头部 id="home"/"guest" 容器内首个 span.name（队名；真树全量在）。"""
    start = text.find(f'id="{team_id}"')
    if start < 0:
        return None
    found = _DETAIL_V3_NAME_SPAN_RE.search(text, start, start + 1500)
    return found.group(1).strip() if found else None


def _detail_v3_icon_legend(text: str) -> dict[str, str]:
    """页内图例（icons 区 bf_img/N.png → 语义标签）：2016 事件图标无 title。"""
    return {
        m.group(1): m.group(2).strip()
        for m in _ICON_LEGEND_RE.finditer(text)
        if m.group(2).strip()
    }


def _detail_v3_tech(text: str) -> list[dict[str, str | None]]:
    """
    旧模板技统表（th 技术统计/本场技术统计）→ (主, 名, 客) 三元组行。

    行=bar|主值|名|客值|bar 五格（两代同构，2016/2017 实测）；值空=源页
    &nbsp;/空格 → None（空≠无）。
    """
    header = _DETAIL_V3_TECH_TH_RE.search(text)
    if header is None:
        return []
    end = text.find("</table>", header.end())
    rows: list[dict[str, str | None]] = []
    for chunk in text[header.end() : end].split("</tr>"):
        cells = [
            _clean_source(inner)
            for _, inner in re.findall(r"<td([^>]*)>(.*?)</td>", chunk, re.S | re.I)
        ]
        if len(cells) < _DETAIL_V3_ROW_CELLS or not cells[2]:
            continue
        rows.append(
            {"home": cells[1] or None, "name": cells[2], "away": cells[3] or None}
        )
    return rows


def _detail_v3_events(text: str, legend: dict[str, str]) -> list[str]:
    """
    旧模板事件表 → 事件串（"时刻 [图例标签] 侧文本"）。

    行=主侧|主图标|时刻|客图标|客侧 五格；首行半场比分（3 格 colspan）与
    表头天然跳过。图标语义取页内图例（侧图标列 title 2016 缺席）；侧文本
    =有值一侧的贴源清洗串（换人行含出入两将，序贴源）。
    """
    header = _DETAIL_V3_EVENT_TH_RE.search(text)
    if header is None:
        return []
    end = text.find("</table>", header.end())
    events: list[str] = []
    for chunk in text[header.end() : end].split("</tr>"):
        tds = re.findall(r"<td([^>]*)>(.*?)</td>", chunk, re.S | re.I)
        if len(tds) != _DETAIL_V3_ROW_CELLS:
            continue
        cells = [_clean_source(inner) for _, inner in tds]
        time_cell = cells[2].strip('"')  # 个别页时刻带引号（"118'"）
        if not _DETAIL_V3_EVENT_TIME_RE.fullmatch(time_cell):
            continue
        icons = _DETAIL_V3_ICON_RE.findall(
            "".join((tds[1][0], tds[1][1], tds[3][0], tds[3][1]))
        )
        labels = " ".join(dict.fromkeys(legend[i] for i in icons if i in legend))
        sides = " ".join(c for c in (cells[0], cells[4]) if c)
        if not (sides or labels):
            continue
        events.append(" ".join(p for p in (time_cell, labels, sides) if p))
    return events


def _detail_v3_entries(seg: str) -> dict[str, list[dict[str, object]]]:
    """plays/backupPlay 段 → 两侧条目（主客=最近 class="home|guest" 容器标记）。"""
    markers = sorted(
        (m.start(), cls)
        for cls, pattern in zip(
            ("home", "guest"), _DETAIL_V3_CONTAINER_RES, strict=True
        )
        for m in pattern.finditer(seg)
    )
    starts = [m.start() for m in _DETAIL_V3_PLAY_OPEN_RE.finditer(seg)]
    sides: dict[str, list[dict[str, object]]] = {"home": [], "guest": []}
    for i, start in enumerate(starts):
        chunk = seg[start : starts[i + 1] if i + 1 < len(starts) else len(seg)]
        anchor = re.search(r"<a[^>]*>([^<]+)</a>", chunk)
        if anchor is None:
            continue  # 无球员锚的 play 块（真无，跳过）
        side = next((cls for pos, cls in reversed(markers) if pos <= start), "home")
        pid = re.search(r"player/\d+/(\d+)\.html", chunk)
        entry: dict[str, object] = {
            "pid": pid.group(1) if pid else None,
            "captain": False,  # 旧模板无队长标（真无）
        }
        num_name = re.fullmatch(r"\s*(\d+)\s+(.+)", anchor.group(1))
        if num_name is not None:
            entry.update(num=num_name.group(1), name=num_name.group(2).strip())
        else:
            entry.update(num=None, name=anchor.group(1).strip())
        sides[side].append(entry)
    return sides


def _detail_v3_lineup(text: str) -> dict[str, object]:
    """
    旧模板阵容：plays 容器（首发）+ backupPlay（替补），块缺=空。

    替补容器两代变体（票 11 E-70 修复B）：``class="backupPlay"``（2016-19）
    与 ``class="backupPlay backupPlay2"``（2019-20 起；E0/E1 raw 普查变体
    100%、plain 0 页）——段终结与替补定位按 ``class="backupPlay`` 前缀统一
    命中；修复前字面量失配变体页致 plays 段吞入替补、首发出 18-20/侧被
    11+11 滤拒。
    """
    starters: dict[str, list[dict[str, object]]] = {"home": [], "guest": []}
    bench: dict[str, list[dict[str, object]]] = {"home": [], "guest": []}
    plays_at = text.find('class="plays"')
    if plays_at >= 0:
        starters = _detail_v3_entries(
            _seg_until(
                text, plays_at, ('class="backupPlay', 'class="hurtPlay"', 'id="icons"')
            )
        )
    bench_at = text.find('class="backupPlay')
    if bench_at >= 0:
        bench = _detail_v3_entries(
            _seg_until(text, bench_at, ('class="hurtPlay"', 'id="icons"'))
        )
    return {
        "home_starters": starters["home"],
        "away_starters": starters["guest"],
        "home_bench": bench["home"],
        "away_bench": bench["guest"],
    }


def _detail_v3_formations(text: str) -> dict[str, str | None]:
    """阵容头块（队名+阵型，2016/2017+ 两代在）→ 主/客阵型。"""
    names_at = text.find('class="teamNames"')
    seg = _seg_until(text, names_at, ('class="plays"',)) if names_at >= 0 else ""
    formations: dict[str, str | None] = {}
    for side, cls in (("home", "home"), ("away", "guest")):
        block = re.search(rf'class="{cls}"[^>]*>(.*?)</div>', seg, re.S)
        cleaned = _clean_source(block.group(1)) if block else ""
        found = _DETAIL_FORMATION_RE.search(cleaned)
        formations[side] = found.group(0) if found else None
    return formations


def parse_detail_page_v3(body: bytes) -> dict[str, object]:
    """
    旧模板 Detail 详情页（2016-01→2020 换模板前）→ 与 v2 同构 payload。

    差异面（真树实测）：技统 th 两代变体、事件表 5 格行+图例图标、阵容
    playBox/backupPlay（号+名融合锚文本）、无 xG/裁判/教练（真无，空≠无，
    定则 4）。页题标记缺/伪 200 图=坏响应抛 SrctContentError。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if _DETAIL_V3_MARKER not in text or is_content_404(text):
        msg = "detail v3: 非旧模板详情页（伪 200 或改版）"
        raise SrctContentError(msg)
    head_window = text[:_DETAIL_V3_HEAD_BYTES]
    venue = _V3_VENUE_RE.search(head_window)
    weather = _V3_WEATHER_RE.search(head_window)
    temperature = _V3_TEMPERATURE_RE.search(head_window)
    referee = _DETAIL_REFEREE_RE.search(_clean_source(head_window))
    formations = _detail_v3_formations(text)
    kickoff = _V3_KICKOFF_RE.search(text)
    tech = _detail_v3_tech(text)
    return {
        "meta": {
            "home": _detail_v3_team(text, "home"),
            "away": _detail_v3_team(text, "guest"),
            "kickoff": kickoff.group(1) if kickoff else None,
            "venue": venue.group(1).strip() if venue else None,
            "weather": weather.group(1).strip() if weather else None,
            "temperature": temperature.group(1) if temperature else None,
            "referee": referee.group(1) if referee else None,
            "home_formation": formations["home"],
            "away_formation": formations["away"],
            "home_coach": None,  # 旧模板无教练信息（真无）
            "away_coach": None,
        },
        "tech": tech,
        "has_xg": any(
            "xg" in str(r["name"]).lower() or "预期进球" in str(r["name"]) for r in tech
        ),
        "events": _detail_v3_events(text, _detail_v3_icon_legend(text)),
        "lineup": _detail_v3_lineup(text),
    }


# 旧模板 analysis（2019-2020，真树实测钉死 199/199）：数组面与新模板同构
# ——七 var 全在（等号两侧带空格，_analysis_array_rows 已容忍）；两积分榜
# var 缺席（积分榜=HTML 表，本代不解析，键留空=空≠无）；meta hometeam/
# guestteam 在、strTime 缺（kickoff None，silver 经 fixture_universe join）；
# 未来五场=外层表两 50% 半区（主左客右）各含内层 TABLE，v2 单格行切换法
# 不适用。守卫标记=「var h_data」（两代页 64KB 头窗 100% 命中，门⑤共用）。
_ANALYSIS_V3_MARKER = "var h_data"
_ANALYSIS_V3_FUTURE_SPLIT_RE = re.compile(r"width=['\"]?50%['\"]?")
_ANALYSIS_V3_BOTH_HALVES = 2  # 主左客右两半区都在才有客队块


def _analysis_v3_future(text: str) -> dict[str, list[list[str]]]:
    """旧模板未来五场：两 50% 半区（主左客右），行=首格日期形态（MM-DD）。"""
    start = text.find("未来五场")
    seg = text[start:] if start >= 0 else ""
    halves = _ANALYSIS_V3_FUTURE_SPLIT_RE.split(seg)[1:]

    def rows(half: str) -> list[list[str]]:
        out: list[list[str]] = []
        for row in re.findall(r"<tr[^>]*>(.*?)</tr>", half, re.S | re.I):
            cells = [
                _clean_source(c)
                for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)
            ]
            cells = [c for c in cells if c]
            # 表头行缺 </tr> 时表头格与首条赛程并块——剥表头前缀（v2 同法）
            while cells and cells[0] in _ANALYSIS_FUTURE_HEADER:
                cells.pop(0)
            if cells and _ANALYSIS_FUTURE_DATE_RE.fullmatch(cells[0]):
                out.append(cells)
        return out

    return {
        "home": rows(halves[0]) if halves else [],
        "away": rows(halves[1]) if len(halves) >= _ANALYSIS_V3_BOTH_HALVES else [],
    }


def parse_analysis_page_v3(body: bytes) -> dict[str, object]:
    """
    旧模板分析页（2019-2020）→ 与 v2 同构 payload（票 02 bronze 贴源）。

    数组面七 var 与新模板同构；homeScoreStr/guestScoreStr 缺=空；未来五场
    两半区版式。守卫=「var h_data」；伪 200 同拒。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if _ANALYSIS_V3_MARKER not in text or is_content_404(text):
        msg = "analysis v3: 非旧模板分析页（伪 200 或改版）"
        raise SrctContentError(msg)
    kickoff = _V3_KICKOFF_RE.search(text)
    return {
        "meta": {
            "home": _js_var(text, "hometeam"),
            "away": _js_var(text, "guestteam"),
            "kickoff": kickoff.group(1) if kickoff else None,
        },
        "arrays": {
            key: _analysis_array_rows(text, var) for key, var in _ANALYSIS_ARRAY_VARS
        },
        "future_fixtures": _analysis_v3_future(text),
    }


def parse_detail_dispatch(body: bytes) -> dict[str, object]:
    """
    Detail 当前解析入口（srct_detail_v3）：新模板→v2，旧模板→v3 分发。

    新模板页亦含「详细事件」串——先查新标记（现场分析）再落 v3。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if _DETAIL_TITLE_MARKER in text and not is_content_404(text):
        return parse_detail_page(body)
    return parse_detail_page_v3(body)


def parse_analysis_dispatch(body: bytes) -> dict[str, object]:
    """Analysis 当前解析入口（srct_analysis_v3）：新模板→v2，旧模板→v3。"""
    text = body.decode("utf-8-sig", errors="replace")
    if _ANALYSIS_TITLE_MARKER in text and not is_content_404(text):
        return parse_analysis_page(body)
    return parse_analysis_page_v3(body)


# 端点页模板标记（公开面，2026-10-07 门⑤裁决；v3 起多标记）：数据集 →
# 解析守卫所依的页内标记组（任一命中=可解析模板页）。detail/analysis v3
# 分发后两代模板页都产 bronze 行，门⑤分母全量纳入；其余端点仍单标记。
# 缺全部标记=再改版/伪 200 页——解析器按设计跳过，门⑤单列 template_
# mismatch，不视为管线损坏。
_STATS_JSON_MARKER = "var jsonData"
TEMPLATE_MARKERS: dict[str, tuple[str, ...]] = {
    ASIANODDS_DATASET: (_ASIANODDS_TITLE_MARKER,),
    OVERDOWN_DATASET: (_OVERDOWN_TITLE_MARKER,),
    DETAIL_DATASET: (_DETAIL_TITLE_MARKER, _DETAIL_V3_MARKER),
    ANALYSIS_DATASET: (_ANALYSIS_TITLE_MARKER, _ANALYSIS_V3_MARKER),
    STATS_DATASET: (_STATS_JSON_MARKER,),
}
# 伪 200 判别标记（公开面）：GBK/UTF-8 页内出现即 404 内容页（与
# is_content_404 同源；门⑤单列 pseudo_200 用，勿在代码里复写字面量）
CONTENT_404_MARKER = _CONTENT_404_MARKER


def _analysis_array_rows(text: str, name: str) -> list[str]:
    """`var name=[[..],[..]];` → 顶层数组行原文串列表（贴源；缺 var 空）。"""
    m = re.search(rf"var {name}\s*=\s*(\[.*?\]);", text, re.S)
    if m is None:
        return []
    return [
        row.strip()
        for row in re.split(r"\],\s*\[", m.group(1).strip()[1:-1])
        if row.strip()
    ]


def _analysis_future_fixtures(text: str) -> dict[str, list[list[str]]]:
    """未来五场：单格行（队名）切换主客块，含日期形态的行=赛程行。"""
    start = text.find("未来五场")
    seg = text[start:] if start >= 0 else ""
    sides: dict[str, list[list[str]]] = {"home": [], "away": []}
    block = 0  # 单格行（队名）计数：1=主队块，2=客队块
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S | re.I):
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)
        ]
        cells = [c for c in cells if c and c != "&nbsp;"]
        while cells and cells[0] in _ANALYSIS_FUTURE_HEADER:  # 行内残留表头格剥掉
            cells.pop(0)
        if not cells:
            continue
        if len(cells) == 1:
            block += 1
            continue
        has_date = any(_ANALYSIS_FUTURE_DATE_RE.search(c) for c in cells)
        if block == _ANALYSIS_HOME_BLOCK and has_date:
            sides["home"].append(cells)
        elif block > _ANALYSIS_HOME_BLOCK and has_date:
            sides["away"].append(cells)
    return sides


def parse_analysis_page(body: bytes) -> dict[str, object]:
    """
    分析页（UTF-8）→ 特征面分区（票 62 bronze-only）。

    bronze 贴源：近况/交战/盘路对比/积分/未来五场。页题标记"数据分析"
    判别真页；分区缺=空（老页空≠无）。silver 消费按 YAGNI 挂起。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if _ANALYSIS_TITLE_MARKER not in text or is_content_404(text):
        msg = "analysis: 非数据分析页（伪 200 或改版）"
        raise SrctContentError(msg)
    kickoff = _DETAIL_KICKOFF_RE.search(text)
    return {
        "meta": {
            "home": _js_var(text, "hometeam"),
            "away": _js_var(text, "guestteam"),
            "kickoff": kickoff.group(1) if kickoff else None,
        },
        "arrays": {
            key: _analysis_array_rows(text, var) for key, var in _ANALYSIS_ARRAY_VARS
        },
        "future_fixtures": _analysis_future_fixtures(text),
    }


def parse_stats_page(body: bytes) -> dict[str, object]:
    """
    47 键统计页（UTF-8）→ 键值数组 + xG coverage；缺键容忍（定则 4）。

    键集逐年演进（2018 页 24 键无 xG、2025 页 47 键含 xG），缺 xG 照常
    返回（has_xg=False），缺 jsonData 块或伪 200 图抛 SrctContentError
    （404 图守卫 2026-10-07 补齐——与其余四端点同契，门⑤伪 200 分桶
    同源）。
    """
    text = body.decode("utf-8-sig", errors="replace")
    if is_content_404(text):
        msg = "stats: 伪 200（404 内容）"
        raise SrctContentError(msg)
    block = re.search(rf"{_STATS_JSON_MARKER}\s*=\s*(\{{.*)", text, re.S)
    if block is None:
        msg = "stats: 缺 jsonData 块（伪 200 或坏响应）"
        raise SrctContentError(msg)
    try:
        decoded, _ = json.JSONDecoder().raw_decode(block.group(1))
    except ValueError as exc:
        msg = f"stats: jsonData 非法 JSON（{exc}）"
        raise SrctContentError(msg) from exc
    obj = cast(dict[str, object], decoded)
    tech = cast(dict[str, object], obj.get("techStat") or {})
    items = cast(list[dict[str, object]], tech.get("itemList") or [])
    stats: list[dict[str, object]] = [
        {
            "kind": item.get("kind"),
            "name": item.get("name"),
            "home_value": cast(dict[str, object], item.get("home") or {}).get("value"),
            "away_value": cast(dict[str, object], item.get("away") or {}).get("value"),
        }
        for item in items
    ]
    kinds = {str(item["kind"]) for item in stats if item["kind"]}
    return {
        "stats": stats,
        "has_xg": any(k.startswith("XG") or k == "EXPECTED_GOALS" for k in kinds),
    }


def _retrying(sleeper: Callable[[float], None]) -> Retrying:
    """
    Tenacity 重试策略（用户裁定套件，不手搓退避循环）。

    传输类失败（httpx.HTTPError）指数退避 2/4/8s（封顶 60s）重试 3 次；
    内容错误（SrctContentError）不匹配谓词直抛。
    """
    return Retrying(
        retry=retry_if_exception_type(httpx.HTTPError),
        stop=stop_after_attempt(MAX_RETRIES + 1),
        wait=wait_exponential(
            multiplier=BACKOFF_BASE_SECONDS, exp_base=2, max=BACKOFF_CAP_SECONDS
        ),
        sleep=sleeper,
        reraise=True,
    )


# 活跃端点 → 必配 settings 字段（URL 模板；1x2 轨迹另需 Referer）
_ENDPOINT_SETTINGS: dict[str, tuple[str, ...]] = {
    DAY_DATASET: ("srct_day_url",),
    ODDS_DATASET: ("srct_odds_url", "srct_odds_referer"),
    ASIANODDS_DATASET: ("srct_asianodds_url",),
    OVERDOWN_DATASET: ("srct_overdown_url",),
    DETAIL_DATASET: ("srct_detail_url",),
    ANALYSIS_DATASET: ("srct_analysis_url",),
    STATS_DATASET: ("srct_stats_url",),
}


def _require_endpoints(
    settings: Settings, datasets: tuple[str, ...] | None = None
) -> None:
    """活跃端点的必配 settings 字段校验；datasets 限定只校验该子集（缺省=全部）。"""
    allowed = (
        {
            DAY_DATASET,
            *match_endpoint_datasets(
                DEPTH_FULL, include_legacy_detail=settings.srct_fetch_legacy_detail
            ),
        }
        if datasets is None
        else set(datasets)
    )
    required = [
        field
        for spec in SPEC_ENDPOINTS
        if spec.status == "active" and spec.dataset in allowed
        for field in _ENDPOINT_SETTINGS[spec.dataset]
    ]
    missing = [f"GOALX_{f.upper()}" for f in required if not getattr(settings, f)]
    if missing:
        msg = (
            f"srct 端点未配置：{' / '.join(missing)}"
            "（真值见 research/20 §二，进本地 .env）"
        )
        raise RuntimeError(msg)


_FetchFn = Callable[[httpx.Client, Settings, str], bytes]
_ParseFn = Callable[[bytes], dict[str, object]]


@dataclass(frozen=True)
class _EndpointSpec:
    """一场一个端点：数据集名 / raw 扩展名 / 拉取 / 解析。"""

    dataset: str
    ext: str
    fetch: Callable[[str], bytes]
    parse: _ParseFn


# 每场端点接线表：数据集 → (抓取, 解析)。新端点入列 = 注册表一行 + 此一对
# （retired 数据集不接线——撤采后永不回采集循环）
_ENDPOINT_WIRING: dict[str, tuple[_FetchFn, _ParseFn]] = {
    ODDS_DATASET: (fetch_odds_js, parse_odds_page),
    ASIANODDS_DATASET: (fetch_asianodds_page, parse_asianodds_page),
    OVERDOWN_DATASET: (fetch_overdown_page, parse_overdown_page),
    DETAIL_DATASET: (fetch_detail_page, parse_detail_dispatch),
    ANALYSIS_DATASET: (fetch_analysis_page, parse_analysis_dispatch),
    STATS_DATASET: (fetch_stats_page, parse_stats_page),
}


def endpoint_wiring(dataset: str) -> tuple[_FetchFn, _ParseFn]:
    """公开访问器（票 65 当期班共用接线——与夜班同抓取/解析，零漂移）。"""
    return _ENDPOINT_WIRING[dataset]


def raw_ext_for_dataset(dataset: str) -> str:
    """数据集对应的 raw 文件扩展名（日页 .htm；其余查注册表）。"""
    if dataset == DAY_DATASET:
        return ".htm"
    for spec in SPEC_ENDPOINTS:
        if spec.dataset == dataset:
            return spec.ext
    return ""


def srct_bronze_replayer(
    dataset: str,
) -> tuple[str, Callable[[str, bytes, str, str], dict[str, object] | None] | None]:
    """
    为 ``CorpusStore.heal_corrupt_bronze`` 提供零网络本地 raw 重放器。

    严格保留传入的 ``fetched_at``（来自 ``raw_artifacts`` 或 ``raw_mtime``），
    并在非台账兜底时在信封写入 ``timestamp_provenance`` 标记来源。
    已撤采（retired，如 ``asian_handicap``）数据集返回 ``(ext, None)``，
    自愈时只保留完好前缀而不抛 ``KeyError``。
    """
    ext = raw_ext_for_dataset(dataset)
    if dataset == DAY_DATASET:
        parse: _ParseFn = _day_payload
    elif dataset in _ENDPOINT_WIRING:
        parse = _ENDPOINT_WIRING[dataset][1]
    else:
        return ext, None

    def _replay(
        key: str, body: bytes, fetched_at: str, provenance: str
    ) -> dict[str, object] | None:
        try:
            payload = parse(body)
        except (SrctContentError, ValueError, KeyError, TypeError):
            return None
        base_sid = key.split("@", 1)[0]
        row = _bronze_row(base_sid, dataset, _page_sha(body), fetched_at, payload)
        if provenance != "raw_artifacts":
            row["timestamp_provenance"] = provenance
        return row

    return ext, _replay


def _endpoint_specs(
    client: httpx.Client, settings: Settings, *, depth: str = DEPTH_FULL
) -> tuple[_EndpointSpec, ...]:
    """
    注册表驱动的每场端点集（票 59 数据驱动化）。

    全深=全部 active 每场端点；浅深=仅 in_shallow 成员（老季两请求层）；
    retired 永不进；日页 per_day 不进（按日单独走 `_load_day_page`）。
    """
    allowed = set(
        match_endpoint_datasets(
            depth, include_legacy_detail=settings.srct_fetch_legacy_detail
        )
    )
    specs: list[_EndpointSpec] = []
    for spec in SPEC_ENDPOINTS:
        wiring = _ENDPOINT_WIRING.get(spec.dataset)
        if wiring is None or spec.dataset not in allowed:
            continue
        specs.append(
            _EndpointSpec(
                dataset=spec.dataset,
                ext=spec.ext,
                fetch=partial(wiring[0], client, settings),
                parse=wiring[1],
            )
        )
    return tuple(specs)


def _bronze_row(
    sid: str,
    dataset: str,
    raw_sha: str,
    fetched_at: str,
    payload: dict[str, object],
) -> dict[str, object]:
    """Bronze 行信封（ADR-0011 决策 1）：六字段 + payload，可回溯 raw 件。"""
    return {
        "provider": SRCT_PROVIDER,
        "dataset": dataset,
        "sid": sid,
        "fetched_at": fetched_at,  # 抓取时刻（observed_at 语义，非解析时刻）
        "parser_version": BRONZE_VERSIONS[dataset],
        "raw_sha": raw_sha,
        "payload": payload,
    }


def _gated(
    fetch: Callable[[], bytes],
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: NightBudget | None,
    wire: list[int],
    *,
    priority_bucket: PriorityTokenBucket | None = None,
) -> Callable[[], bytes]:
    """闸门包裹：滑窗 → 计数 → 预算计费 → 拉取（日页/端点共用形状）。"""

    def gated() -> bytes:
        throttle(
            limiter,
            _REQUEST_WINDOW,
            sleeper,
            priority_bucket=priority_bucket,
            priority=PRIORITY_BACKFILL,
        )
        wire[0] += 1
        if budget is not None:
            budget.charge(1)  # 逐请求计（重试也计）；触顶时本次请求不发出
        return fetch()

    return gated


def _attempt_fetch(
    spec: _EndpointSpec,
    sid: str,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: NightBudget | None = None,
    *,
    priority_bucket: PriorityTokenBucket | None = None,
) -> tuple[bytes | None, int, str | None]:
    """闸门+计数+重试拉一页；失败返回 (None, 线上请求数, 错误摘要)。"""
    wire = [0]
    gated = _gated(
        lambda: spec.fetch(sid),
        limiter,
        sleeper,
        budget,
        wire,
        priority_bucket=priority_bucket,
    )
    try:
        return _retrying(sleeper)(gated), wire[0], None
    except httpx.HTTPError as exc:
        logger.warning("srct fetch {}:{} failed ({})", sid, spec.dataset, exc)
        return None, wire[0], str(exc)[:120]


#: 日页作用域口径版本：2=标签差对齐（瑞超收编）。bronze 日页行携带该
#: 版本；缺=旧口径行 → ``reparse_day_pages`` 从归档 raw 零网络重解析回填
DAY_SCOPE_VERSION = 2


def _day_payload(body: bytes) -> dict[str, object]:
    """日页 → bronze payload：CorpusScope 完赛场清单（fixture_universe 输入）。"""
    return {
        "scope_version": DAY_SCOPE_VERSION,
        "matches": [
            {
                "sid": m.sid,
                "league": m.league,
                "kickoff_label": m.kickoff_label,
                "home": m.home,
                "away": m.away,
                "score": m.score,
            }
            for m in filter_scope(parse_over_page(decode_day_page(body)))
        ],
    }


def reparse_day_pages(store: CorpusStore) -> dict[str, int]:
    """
    归档日页零网络重解析（续修批 2）：作用域口径修正后从现存 raw 恢复完场行。

    逐日页取当前解析器版本最新 bronze 行；其 ``scope_version`` 旧于现行
    （如瑞超「瑞典超」标签此前被字面量排除）→ 读归档 raw 重解析并追加一
    行（append-only 后行胜出，silver fixture_universe 下次物化即收编）。
    幂等：首夜扫完全量后其后每夜零动作；raw 缺席/解析失败只计数不抛
    （下一夜重试）。只恢复日页已有的完场行——深端点（盘口/技统）原件
    未采的场仍缺，不在本函数职责内。
    """
    latest = silver.latest_bronze_rows(
        store, SRCT_PROVIDER, DAY_DATASET, BRONZE_VERSIONS[DAY_DATASET]
    )
    counts = {
        "stale": 0,
        "reparsed": 0,
        "rows_recovered": 0,
        "raw_missing": 0,
        "failed": 0,
    }
    for key, row in sorted(latest.items()):
        payload = row.get("payload")
        holder: dict[str, object] | None = (
            cast("dict[str, object]", payload) if isinstance(payload, dict) else None
        )
        if holder is not None and holder.get("scope_version") == DAY_SCOPE_VERSION:
            continue
        counts["stale"] += 1
        if not store.has(SRCT_PROVIDER, DAY_DATASET, key):
            counts["raw_missing"] += 1
            continue
        try:
            page = store.read_raw(SRCT_PROVIDER, DAY_DATASET, key, ext=".htm")
            fresh = _day_payload(page)
        except (OSError, EOFError, ValueError, SrctContentError, zlib.error) as exc:
            # 单页数据故障（截断的 gzip 抛 EOFError、坏页解析判失败）只计 failed，
            # 下一夜重试；解析器回归之类的意外异常不在此列——照常上抛，别把
            # 系统性故障摊成 N 条逐页 warning
            counts["failed"] += 1
            logger.warning("srct day_page {} 重解析失败: {}", key, exc)
            continue
        prior_matches: list[dict[str, object]] = (
            cast("list[dict[str, object]]", holder.get("matches", []))
            if holder is not None
            else []
        )
        counts["rows_recovered"] += max(
            0, len(day_page_sids(fresh)) - len(prior_matches)
        )
        store.append_bronze(
            SRCT_PROVIDER,
            DAY_DATASET,
            [_bronze_row(key, DAY_DATASET, _page_sha(page), utc_now_iso(), fresh)],
            shard_monthly=True,
        )
        counts["reparsed"] += 1
    if counts["stale"]:
        logger.info("srct day_page 作用域重解析: {}", counts)
    return counts


def _note_evidence(
    dataset: str, payload: dict[str, object], stats: SrctCollectStats
) -> None:
    """票 18 探针证据计数：统计/亚盘多庄/大小球多庄有内容（新旧两路径共用）。"""
    if dataset == STATS_DATASET and payload.get("stats"):
        stats.stats_nonempty += 1
    elif dataset == ASIANODDS_DATASET and payload.get("books"):
        stats.asian_odds_nonempty += 1
        stats.asian_odds_books += len(cast("list[object]", payload["books"]))
    elif dataset == OVERDOWN_DATASET and payload.get("books"):
        stats.over_down_nonempty += 1
        stats.over_down_books += len(cast("list[object]", payload["books"]))
    elif dataset == DETAIL_DATASET and (
        payload.get("tech")
        or cast("dict[str, object]", payload.get("lineup") or {}).get("home_starters")
    ):
        stats.detail_nonempty += 1
    elif dataset == ANALYSIS_DATASET and any(
        cast("dict[str, list[object]]", payload.get("arrays") or {}).values()
    ):
        stats.analysis_nonempty += 1


def _bronze_append(
    store: CorpusStore,
    dataset: str,
    parse: Callable[[bytes], dict[str, object]],
    key: str,
    page: bytes,
    fetched_at: str,
    stats: SrctCollectStats,
) -> bool:
    """解析并追加 bronze 行；解析失败只计数不写行（raw 已留档）。"""
    try:
        payload = parse(page)
    except SrctContentError as exc:
        stats.parse_failed[f"{key}:{dataset}"] = str(exc)[:120]
        logger.warning("srct parse {}:{} failed ({})", key, dataset, exc)
        return False
    store.append_bronze(
        SRCT_PROVIDER,
        dataset,
        [_bronze_row(key, dataset, _page_sha(page), fetched_at, payload)],
        shard_monthly=True,
    )
    stats.parsed_ok += 1
    if dataset == STATS_DATASET and payload.get("has_xg"):
        stats.xg_matches += 1
    _note_evidence(dataset, payload, stats)
    return True


def _handle_cached(
    store: CorpusStore,
    dataset: str,
    ext: str,
    parse: Callable[[bytes], dict[str, object]],
    key: str,
    in_bronze: bool,
    stats: SrctCollectStats,
) -> bool:
    """
    Raw 在缓存：bronze 齐则纯跳过；缺（中断窗口）则本地重解析回补，零重抓。

    返回 ``True`` 表示缓存可读且处理完毕；返回 ``False`` 表示缓存缺失或
    解压损坏（已隔离原件并清登记，由调用方发起一次受控重抓）。
    """
    path = store.raw_path(SRCT_PROVIDER, dataset, key, ext=ext)
    if not path.exists():
        store.clear_raw_artifact(SRCT_PROVIDER, dataset, key)
        return False
    try:
        page = store.read_raw(SRCT_PROVIDER, dataset, key, ext=ext)
    except (EOFError, OSError, zlib.error) as exc:
        logger.warning("srct raw 缓存损坏已隔离 {}:{} ({})", key, dataset, exc)
        store.quarantine_raw(
            SRCT_PROVIDER,
            dataset,
            key,
            ext=ext,
            reason=f"{type(exc).__name__}: {exc}",
        )
        return False
    if in_bronze:
        if dataset in deep_endpoint_datasets():
            # 票 18：中断探针日续传时，已落库深端点的证据要从缓存重放
            # （宁可错升不错漏——漏=数据永久缺口）；xg_matches 不重复记
            with contextlib.suppress(SrctContentError):
                _note_evidence(dataset, parse(page), stats)
        return True
    # 补写行的 fetched_at=raw 台账原抓取时刻（observed_at 语义：页是当时看到
    # 的；盖补写时刻会把观测时间错档到补写夜）。raw 在缓存=台账行必在，
    # 缺席才回退文件 mtime（绝不伪造成当前系统时间）
    fetched_at = store.raw_fetched_at(SRCT_PROVIDER, dataset, key)
    if fetched_at is None:
        fetched_at = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC).isoformat(
            timespec="seconds"
        )
    if _bronze_append(store, dataset, parse, key, page, fetched_at, stats):
        stats.bronze_repaired += 1
    return True


def day_page_sids(payload: dict[str, object]) -> list[str]:
    """日页 bronze payload → CorpusScope sid 清单（票 18 升深补抓完整性判据）。"""
    matches = cast("list[dict[str, object]]", payload.get("matches", []))
    return [str(m["sid"]) for m in matches if m.get("sid") is not None]


def _bronze_sids(store: CorpusStore, dataset: str) -> set[str]:
    """该数据集当前解析器版本已落 bronze 的 sid 集（防重/回补判断）。"""
    return store.bronze_sids(SRCT_PROVIDER, dataset, BRONZE_VERSIONS[dataset])


def _page_sha(page: bytes) -> str:
    """Bronze 信封的 raw_sha（与 corpus_store 落盘同口径）。"""
    return hashlib.sha256(page).hexdigest()


#: 全 XI 侧判据（E-70 回补账口径：11+11 入 XI 面，票 07 分层账 L4）
_XI_SIDE_FULL = 11
#: pre-fix 垃圾形态判定阈（票 14）：v3 backupPlay2 变体吞替补的残留行
#: 单侧首发膨胀（XI+替补并流 ≈16-20 人）下界——正常 XI 恒 11，sub-11 为
#: 源侧真缺员形态（票 11 普查余 18 页十人vs十人实证），均 <12 不误吞
_BACKFILL_GARBAGE_STARTERS_MIN = 12
#: 回补账 parse_failed 样本上限（防账目膨胀；全额走分桶计数）
_BACKFILL_EXAMPLES_MAX = 10
#: 回补账分桶键（outcome 计数 + 追加数）
_BACKFILL_TALLY_KEYS = (
    "recovered_11_11",
    "recovered_partial",
    "still_empty",
    "still_garbage",
    "raw_missing",
    "parse_error",
    "appended",
)
#: 逐队覆盖行键（静默零覆盖可见纪律）
_TEAM_ROW_KEYS = ("matches", "xi_recovered", "partial", "empty")
#: apply 批量 append 批大小（correctness F5）：逐 sid 单行 append=每行一次
#: open→write→close→checkpoint——2.16 万行即 2.16 万个截断 gzip member 崩溃
#: 窗口（flock 只防交错不防截断；2026-10-03 四数据集尾部 BAD 先例）。批量
#: 化把崩溃窗口数量级收敛；幂等语义不变（已 append 行 latest-wins starters
#: 非空不再入选，重跑零重复、余量批补齐）。
BACKFILL_APPEND_BATCH = 500


def _backfill_target_sides(
    old_row: dict[str, object],
    sid_teams: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[tuple[str, str], ...]:
    """
    旧行 meta → ((主队名, lineup 键), (客队名, lineup 键))。

    meta 缺位以 corpus sid→(home,away) 兜底归属（correctness F4——真库
    dry-run 21,236 侧位旧行 meta 全 None=2020-22 形态B 死区主体，静默
    「?」桶不可定位到队）；双缺计 "?"。
    """
    old_payload = cast("dict[str, object]", old_row.get("payload") or {})
    old_meta = cast("dict[str, object]", old_payload.get("meta") or {})
    fb_home, fb_away = (sid_teams or {}).get(str(old_row.get("sid") or ""), ("?", "?"))
    return (
        (str(old_meta.get("home") or fb_home or "?"), "home_starters"),
        (str(old_meta.get("away") or fb_away or "?"), "away_starters"),
    )


def _corpus_fallback_sides(
    old_row: dict[str, object], sid_teams: Mapping[str, tuple[str, str]] | None
) -> int:
    """Corpus 映射可兜底归属的 meta 缺位侧数（0-2；F4 兜底账可见性输入）。"""
    if not sid_teams:
        return 0
    old_payload = cast("dict[str, object]", old_row.get("payload") or {})
    old_meta = cast("dict[str, object]", old_payload.get("meta") or {})
    fb_home, fb_away = sid_teams.get(str(old_row.get("sid") or ""), ("?", "?"))
    return int(not old_meta.get("home") and fb_home != "?") + int(
        not old_meta.get("away") and fb_away != "?"
    )


def _is_garbage_shape_side(starters: list[object], bench: list[object]) -> bool:
    """
    单侧 pre-fix 垃圾形态（票 14 判定式写死）：

    ``len(starters) >= _BACKFILL_GARBAGE_STARTERS_MIN(12) and len(bench) == 0``

    ——v3「backupPlay 前缀失配变体」把替补并入首发（starters 膨胀至
    11+替补数 ≈16-20）同时 bench 吞尽为 0 的复合签名（2019-20 E0/E1
    732 场 latest-wins 残留：(18,18,0,0)×721、(18,17,0,0)×6、(17,18,0,0)×3
    及零星）。正常 11/11 行、双侧空行（11b 语义）、sub-11 真缺员行均不
    命中；两条件须同时成立——首发膨胀而替补在册非本 bug 形态不误吞。
    """
    return len(starters) >= _BACKFILL_GARBAGE_STARTERS_MIN and not bench


def _lineup_is_garbage_shape(lineup: Mapping[str, object]) -> bool:
    """Lineup 任一侧命中 pre-fix 垃圾形态签名（选择与复检共用单源）。"""
    return _is_garbage_shape_side(
        cast("list[object]", lineup.get("home_starters") or []),
        cast("list[object]", lineup.get("home_bench") or []),
    ) or _is_garbage_shape_side(
        cast("list[object]", lineup.get("away_starters") or []),
        cast("list[object]", lineup.get("away_bench") or []),
    )


def _select_backfill_targets(
    store: CorpusStore, version: str, wanted: set[str] | None
) -> dict[str, dict[str, object]]:
    """
    当前版本回补目标行 → 目标集（每 sid 末次出现=append 序时间序）。

    目标=latest-wins 行 lineup 命中任一回补签名：①双侧 starters 全空
    （11b 死区签名，票 07 分层账 L3=0 形态）；②任一侧 pre-fix 垃圾形态
    （票 14 判定式见 :func:`_is_garbage_shape_side`——starters≥12 且
    bench==0 的 partial 行族，2019-20 E0/E1 732 场）。修复行 latest-wins
    11+11（或非垃圾形态）后两签名均不命中=幂等。
    """
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(SRCT_PROVIDER, DETAIL_DATASET):
        row = cast("dict[str, object]", json.loads(line))
        if row.get("parser_version") != version:
            continue
        sid = row.get("sid")
        if sid is not None:
            latest[str(sid)] = row
    targets: dict[str, dict[str, object]] = {}
    for sid, row in latest.items():
        if wanted is not None and sid not in wanted:
            continue
        payload = cast("dict[str, object]", row.get("payload") or {})
        lineup = cast("dict[str, object]", payload.get("lineup") or {})
        hs = cast("list[object]", lineup.get("home_starters") or [])
        as_ = cast("list[object]", lineup.get("away_starters") or [])
        if (not hs and not as_) or _lineup_is_garbage_shape(lineup):
            targets[sid] = row
    return targets


def _bump_team_row(team_row: Counter[str], side_starters: int) -> None:
    """逐队覆盖行侧计数（≥11 回收 / 0<侧<11 部分 / 0 空）。"""
    if side_starters >= _XI_SIDE_FULL:
        team_row["xi_recovered"] += 1
    elif side_starters > 0:
        team_row["partial"] += 1
    else:
        team_row["empty"] += 1


def _backfill_one(
    store: CorpusStore,
    sid: str,
    old_row: dict[str, object],
    sid_teams: Mapping[str, tuple[str, str]] | None = None,
) -> dict[str, object]:
    """
    单目标处理：raw 重解析 → {outcome, page?, payload?, error?}。

    outcome ∈ {recovered_11_11, recovered_partial, still_empty, still_garbage,
    raw_missing, parse_error}——recovered* 携带 page/payload 供调用方追加。
    still_garbage（票 14）=重解析仍命中 pre-fix 垃圾形态签名：不追加——
    否则 latest-wins 永远垃圾 ⇒ 每次复跑重复追加破坏幂等；如实单列对账。
    """
    sides = _backfill_target_sides(old_row, sid_teams)
    if not store.has(SRCT_PROVIDER, DETAIL_DATASET, sid):
        return {"outcome": "raw_missing"}
    try:
        page = store.read_raw(SRCT_PROVIDER, DETAIL_DATASET, sid, ext=".html")
        payload = parse_detail_dispatch(page)
    except (SrctContentError, OSError, EOFError, zlib.error) as exc:
        if isinstance(exc, (EOFError, zlib.error)):
            store.quarantine_raw(
                SRCT_PROVIDER,
                DETAIL_DATASET,
                sid,
                ext=".html",
                reason=f"backfill: {type(exc).__name__}: {exc}",
            )
        return {"outcome": "parse_error", "error": f"{sid}: {str(exc)[:80]}"}
    lineup = cast("dict[str, object]", payload.get("lineup") or {})
    counts = {
        key: len(cast("list[object]", lineup.get(key) or [])) for _team, key in sides
    }
    if not any(counts[key] for _team, key in sides):
        return {"outcome": "still_empty"}
    if _lineup_is_garbage_shape(lineup):
        return {"outcome": "still_garbage"}
    both = all(n == _XI_SIDE_FULL for n in counts.values())
    return {
        "outcome": "recovered_11_11" if both else "recovered_partial",
        "page": page,
        "payload": payload,
        "counts": counts,
    }


def _record_backfill_accounting(
    sides: tuple[tuple[str, str], ...],
    result: dict[str, object],
    team_rows: dict[str, Counter[str]],
    tally: Counter[str],
    examples: list[str],
) -> None:
    """单目标对账入账：outcome 分桶+逐队覆盖行（matches/回收/部分/空）。"""
    outcome = str(result["outcome"])
    tally[outcome] += 1
    if outcome == "parse_error" and len(examples) < _BACKFILL_EXAMPLES_MAX:
        examples.append(str(result["error"]))
    counts = cast(
        "dict[str, int]", result.get("counts") or {key: 0 for _t, key in sides}
    )
    for team, key in sides:
        row = team_rows.setdefault(team, Counter())
        row["matches"] += 1
        _bump_team_row(row, counts.get(key, 0))


def backfill_detail_lineups(
    store: CorpusStore,
    *,
    sids: Iterable[str] | None = None,
    dry_run: bool = True,
    fetched_at: str | None = None,
    sid_teams: Mapping[str, tuple[str, str]] | None = None,
) -> dict[str, object]:
    """
    E-70 死区回补：空 starters 行+pre-fix 垃圾形态行 raw 重解析追加修复行。

    edge-correct 票 11/14；append-only，消费面 latest-wins。
    目标=当前解析器版本 bronze latest-wins 行 lineup 命中任一回补签名：
    ①首发双侧全空（票 11 死区签名——票 07 分层账 L3=0 形态）；②任一侧
    pre-fix 垃圾形态（票 14 判定式见 :func:`_is_garbage_shape_side`：
    starters≥12 且 bench==0——2019-20 E0/E1 732 场 v3 吞替补残留，raw
    100% 在档零网络可恢复）。修复行 fetched_at=回补时刻 → prematch/
    XI 面装载的 latest-wins 判定自然胜出，旧行保留（append-only 审计）。
    raw 缺/重解析仍空/重解析仍垃圾/解析异常各单列不写行；幂等=修复行
    两签名均不命中不再入选。对账账目含**逐队覆盖行**（队名取旧行
    payload.meta，缺位以 ``sid_teams``（corpus sid→(home,away)，
    correctness F4）兜底归属，双缺计 "?" 行）——静默零覆盖可见（31 队
    别名 no_mapping 先例纪律）。
    apply 修复行按 ``BACKFILL_APPEND_BATCH``/批批量追加（correctness F5
    ——逐行 append=每行一个截断 gzip member 崩溃窗口；崩在批间=已落批行
    latest-wins 签名不命中不再入选，重跑零重复）。dry_run=True 只读
    对账零写入。
    """
    version = BRONZE_VERSIONS[DETAIL_DATASET]
    now = fetched_at or utc_now_iso()
    wanted = {str(s) for s in sids} if sids is not None else None
    targets = _select_backfill_targets(store, version, wanted)

    tally: Counter[str] = Counter()
    examples: list[str] = []
    team_rows: dict[str, Counter[str]] = {}
    fallback_sides = 0

    def _flush(pending: list[dict[str, object]]) -> None:
        if not pending:
            return
        store.append_bronze(SRCT_PROVIDER, DETAIL_DATASET, pending, shard_monthly=True)
        tally["appended"] += len(pending)

    pending: list[dict[str, object]] = []
    for sid, old_row in sorted(targets.items()):
        sides = _backfill_target_sides(old_row, sid_teams)
        fallback_sides += _corpus_fallback_sides(old_row, sid_teams)
        result = _backfill_one(store, sid, old_row, sid_teams)
        _record_backfill_accounting(sides, result, team_rows, tally, examples)
        outcome = str(result["outcome"])
        if outcome not in ("recovered_11_11", "recovered_partial") or dry_run:
            continue
        pending.append(
            _bronze_row(
                sid,
                DETAIL_DATASET,
                _page_sha(cast("bytes", result["page"])),
                now,
                cast("dict[str, object]", result["payload"]),
            )
        )
        if len(pending) >= BACKFILL_APPEND_BATCH:
            _flush(pending)
            pending = []
    _flush(pending)
    return {
        "dry_run": dry_run,
        "parser_version": version,
        "fetched_at": now,
        "targets": len(targets),
        "team_name_corpus_fallback_sides": fallback_sides,
        **{key: tally[key] for key in _BACKFILL_TALLY_KEYS},
        "parse_failed_examples": examples,
        "teams": [
            {"team": name, **{key: row[key] for key in _TEAM_ROW_KEYS}}
            for name, row in sorted(team_rows.items())
        ],
    }


def _load_day_page(  # noqa: PLR0913 与 collect_day 同集接缝（防封/预算/统计）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    date: str,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: NightBudget | None,
    stats: SrctCollectStats,
    *,
    refresh: bool = False,
    priority_bucket: PriorityTokenBucket | None = None,
) -> bytes | None:
    """
    日页字节：缓存命中本地读，否则闸门+重试+预算计费+落 raw。

    ``refresh=True`` 绕过日页缓存强制出网（尾随重收窗——Over 段凌晨
    收尾场滞后，晚到行随覆写进 raw，晨建 day_catalog 自愈；票 14 #7）。

    None = 夜班停机（预算触顶），stats.stopped 已记，进度已落库。
    """
    if store.has(SRCT_PROVIDER, DAY_DATASET, date) and not refresh:
        day_path = store.raw_path(SRCT_PROVIDER, DAY_DATASET, date, ext=".htm")
        if day_path.exists():
            try:
                body = store.read_raw(SRCT_PROVIDER, DAY_DATASET, date, ext=".htm")
            except (EOFError, OSError, zlib.error) as exc:
                logger.warning("srct day_page {} 缓存损坏已隔离: {}", date, exc)
                store.quarantine_raw(
                    SRCT_PROVIDER,
                    DAY_DATASET,
                    date,
                    ext=".htm",
                    reason=f"{type(exc).__name__}: {exc}",
                )
            else:
                stats.day_page_cached = True
                # 回补：raw 在而 bronze 缺（切片 14 前存量/中断窗口）——直接用已读字节
                if date not in _bronze_sids(store, DAY_DATASET):
                    fetched_at = store.raw_fetched_at(SRCT_PROVIDER, DAY_DATASET, date)
                    if fetched_at is None:
                        fetched_at = datetime.fromtimestamp(
                            day_path.stat().st_mtime, tz=UTC
                        ).isoformat(timespec="seconds")
                    if _bronze_append(
                        store, DAY_DATASET, _day_payload, date, body, fetched_at, stats
                    ):
                        stats.bronze_repaired += 1
                return body
        else:
            store.clear_raw_artifact(SRCT_PROVIDER, DAY_DATASET, date)
    day_wire = [0]
    fetch_day = _gated(
        lambda: fetch_day_page(client, settings, date),
        limiter,
        sleeper,
        budget,
        day_wire,
        priority_bucket=priority_bucket,
    )
    try:
        body = _retrying(sleeper)(fetch_day)
    except NightStop as stop:
        stats.stopped = stop.reason
        return None
    # httpx.HTTPError 原样上抛给 srct_night.run_night：触发熔断并阻止把未抓到日标为 done
    stats.requests += day_wire[0]
    store.ingest_raw(SRCT_PROVIDER, DAY_DATASET, date, body, ext=".htm")
    # 日页也进 bronze（切片 14）：sid=date，一行=一日 CorpusScope 完场清单
    _bronze_append(store, DAY_DATASET, _day_payload, date, body, utc_now_iso(), stats)
    return body


def _account_day_page_shape(
    date: str, parsed: list[DayMatch], shape_skips: list[int], stats: SrctCollectStats
) -> None:
    """
    票 03 缺账：日页 sid 行形状漂移计数，整页零行可解析进 parse_failed。

    借既有列流进夜摘要 parse_failed_count，零 schema 迁移。
    """
    if not shape_skips:
        return
    stats.day_page_shape_skips = len(shape_skips)  # collect_day 每日单次调用
    logger.warning(
        "srct {} 日页 {} 完赛行队名/比分形状解析失败（页改版候选）",
        date,
        len(shape_skips),
    )
    if not parsed:
        stats.parse_failed[f"{date}:day_page"] = (
            f"shape_broken: {len(shape_skips)} final rows, 0 parsed"
        )


def collect_day(  # noqa: PLR0913 端点循环分支与防封/测试接缝随护栏/切片累加
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    date: str,
    jitter: tuple[float, float] | None = JITTER_RANGE,
    sleeper: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    rate_limiter: SlidingWindowLimiter | None = None,
    budget: NightBudget | None = None,
    depth: str = DEPTH_FULL,
    refresh_day_page: bool = False,
    priority_bucket: PriorityTokenBucket | None = None,
) -> SrctCollectStats:
    """
    一日闭环：日页发现 sid → 每场按注册表端点集 → raw+bronze。

    断点续传：日页与每场每端点以 (provider, dataset, key) 查 checkpoint，
    已完成零重抓（日页从 raw 本地重解析）。rate_limiter 缺省每次运行新建
    滑动窗口（夜班应注入跨日期共享的 limiter）。

    budget（夜班注入）：触顶/熔断不抛出——记 stats.stopped 后正常返回，
    中断点前的进度已全部落库，次夜按 checkpoint 续传。

    depth（票 18）：shallow 只打 日页+1x2 轨迹（老季浅深）；跳过端点不记
    checkpoint——升深重跑按缓存只补深端点，零重抓（端点集见 SPEC_ENDPOINTS）。

    refresh_day_page（票 14 #7）：绕日页 checkpoint 强制重抓（尾随重收窗
    专用——晚到完场行覆写进 raw；每场端点缓存语义不变，新出现场次正常
    补端点）。
    """
    datetime.strptime(date, "%Y-%m-%d")  # 键格式确定性
    _require_endpoints(settings)
    store.ensure_tree()  # 目录树随首条命令落地（gold/duckdb 先空占位）
    limiter = rate_limiter if rate_limiter is not None else default_limiter()
    stats = SrctCollectStats(date=date)
    body = _load_day_page(
        store,
        settings,
        client,
        date,
        limiter,
        sleeper,
        budget,
        stats,
        refresh=refresh_day_page,
        priority_bucket=priority_bucket,
    )
    if body is None:
        return stats
    shape_skips: list[int] = []
    parsed = parse_over_page(decode_day_page(body), shape_skips=shape_skips)
    _account_day_page_shape(date, parsed, shape_skips, stats)
    scope = filter_scope(parsed)
    stats.scope_sids = [m.sid for m in scope]
    jitter_rng = random.Random() if rng is None else rng  # noqa: S311 抖动非加密用途
    specs = _endpoint_specs(client, settings, depth=depth)
    bronze_sids = {spec.dataset: _bronze_sids(store, spec.dataset) for spec in specs}
    for match in scope:
        cached = 0
        failed_before = len(stats.failed)
        try:
            for spec in specs:
                sid, dataset = match.sid, spec.dataset
                if store.has(SRCT_PROVIDER, dataset, sid) and _handle_cached(
                    store,
                    dataset,
                    spec.ext,
                    spec.parse,
                    sid,
                    sid in bronze_sids[dataset],
                    stats,
                ):
                    cached += 1
                    continue
                page, wire, error = _attempt_fetch(
                    spec,
                    sid,
                    limiter,
                    sleeper,
                    budget,
                    priority_bucket=priority_bucket,
                )
                stats.requests += wire
                # 抖动对成败两态都生效——失败连发后立即打下一场同样扰站
                if jitter is not None:
                    sleeper(jitter_rng.uniform(*jitter))
                if page is None:
                    stats.failed[f"{sid}:{dataset}"] = error or "unknown"
                    continue
                store.ingest_raw(SRCT_PROVIDER, dataset, sid, page, ext=spec.ext)
                stats.raw_new += 1
                _bronze_append(
                    store, dataset, spec.parse, sid, page, utc_now_iso(), stats
                )
            if cached == len(specs):
                stats.skipped += 1  # 全端点 raw 在缓存（回补不重抓）
            if budget is not None:
                budget.note(len(stats.failed) > failed_before)
        except NightStop as stop:
            stats.stopped = stop.reason  # 进度已落库；次夜按 checkpoint 续传
            return stats
    return stats


@dataclass
class ApacPostmatchBackfillStats:
    """亚太早场五赛事近窗赛后两页（match_stats + match_analysis）补采统计。"""

    lookback_days: int
    days_in_window: int = 0
    sids_seen: int = 0
    sids_complete: int = 0
    requests: int = 0
    raw_new: int = 0
    skipped_cached: int = 0
    parse_failed: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None


def is_within_apac_lookback(
    day_key: str, *, today: dt_date, lookback_days: int
) -> bool:
    """完场日键是否落在 ``[today - lookback_days, today]`` 闭区间滚动窗内。"""
    if lookback_days <= 0:
        return False
    try:
        day_val = dt_date.fromisoformat(day_key)
    except ValueError:
        return False
    age_days = (today - day_val).days
    return 0 <= age_days <= lookback_days


def _apac_endpoint_specs(
    client: httpx.Client, settings: Settings
) -> tuple[_EndpointSpec, ...]:
    """亚太赛后补采固定双端点（match_stats + match_analysis；零赔率端点）。"""
    ext_by_ds = {spec.dataset: spec.ext for spec in SPEC_ENDPOINTS}
    specs: list[_EndpointSpec] = []
    for dataset in APAC_POSTMATCH_DATASETS:
        fetch_fn, parse_fn = _ENDPOINT_WIRING[dataset]
        specs.append(
            _EndpointSpec(
                dataset=dataset,
                ext=ext_by_ds[dataset],
                fetch=partial(fetch_fn, client, settings),
                parse=parse_fn,
            )
        )
    return tuple(specs)


def _apac_raw_cached(store: CorpusStore, dataset: str, ext: str, sid: str) -> bool:
    """检查亚太单端点 raw 原件是否已在盘且登记在册（不覆写完好原件）。"""
    if not store.has(SRCT_PROVIDER, dataset, sid):
        return False
    path = store.raw_path(SRCT_PROVIDER, dataset, sid, ext=ext)
    if not path.is_file():
        store.clear_raw_artifact(SRCT_PROVIDER, dataset, sid)
        return False
    return True


def _load_apac_day_matches(
    store: CorpusStore, day_key: str, stats: ApacPostmatchBackfillStats
) -> list[DayMatch]:
    """读取单日归档日页并提取完场的亚太早场五赛事行（坏档隔离留痕，伪 200 跳过）。"""
    day_path = store.raw_path(SRCT_PROVIDER, DAY_DATASET, day_key, ext=".htm")
    if not day_path.is_file():
        return []
    try:
        day_body = store.read_raw(SRCT_PROVIDER, DAY_DATASET, day_key, ext=".htm")
    except (EOFError, OSError, zlib.error) as exc:
        logger.warning("srct apac day_page {} 损坏已隔离: {}", day_key, exc)
        store.quarantine_raw(
            SRCT_PROVIDER,
            DAY_DATASET,
            day_key,
            ext=".htm",
            reason=f"apac_window: {type(exc).__name__}: {exc}",
        )
        stats.failed[f"{day_key}:apac_day_page"] = str(exc)[:120]
        return []
    decoded = decode_day_page(day_body)
    if is_content_404(decoded):
        return []
    return [
        m for m in parse_over_page(decoded) if apac_early_label_of(m.league) is not None
    ]


def _fetch_apac_sid_specs(  # noqa: PLR0913 限流/抖动/预算/统计与主循环共享上下文
    store: CorpusStore,
    sid: str,
    total_specs: int,
    missing_specs: list[_EndpointSpec],
    *,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    jitter: tuple[float, float] | None,
    jitter_rng: random.Random,
    budget: NightBudget | None,
    priority_bucket: PriorityTokenBucket | None,
    stats: ApacPostmatchBackfillStats,
) -> None:
    """抓取单场缺失的亚太赛后端点并落入 ``raw/``（预算/熔断经 ``NightStop`` 上抛）。"""
    failed_before = len(stats.failed)
    completed_for_sid = total_specs - len(missing_specs)
    for spec in missing_specs:
        page, wire, error = _attempt_fetch(
            spec,
            sid,
            limiter,
            sleeper,
            budget,
            priority_bucket=priority_bucket,
        )
        stats.requests += wire
        if jitter is not None:
            sleeper(jitter_rng.uniform(*jitter))
        if page is None:
            stats.failed[f"{sid}:{spec.dataset}"] = error or "unknown"
            continue
        store.ingest_raw(SRCT_PROVIDER, spec.dataset, sid, page, ext=spec.ext)
        stats.raw_new += 1
        completed_for_sid += 1
        try:
            spec.parse(page)
        except SrctContentError as exc:
            stats.parse_failed[f"{sid}:{spec.dataset}"] = str(exc)[:120]
            logger.warning("srct apac parse {}:{} failed ({})", sid, spec.dataset, exc)
    if completed_for_sid == total_specs:
        stats.sids_complete += 1
    if budget is not None:
        budget.note(len(stats.failed) > failed_before)


def collect_apac_postmatch_window(  # noqa: PLR0913 夜班防封/预算/测试接缝同集
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    today: dt_date,
    lookback_days: int = APAC_POSTMATCH_LOOKBACK_DAYS,
    jitter: tuple[float, float] | None = JITTER_RANGE,
    sleeper: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    rate_limiter: SlidingWindowLimiter | None = None,
    budget: NightBudget | None = None,
    priority_bucket: PriorityTokenBucket | None = None,
    should_stop: Callable[[], str | None] | None = None,
) -> ApacPostmatchBackfillStats:
    """
    亚太早场五赛事滚动近窗赛后两页补采（Ticket 07 / Ex-R7，G-R1 = 选项 A）。

    仅枚举已归档且完场日期处于 ``[today - lookback_days, today]`` 内的日页，
    筛选 ``apac_early_label_of(league)`` 命中的完场 ``sid``，经全局 ``30/min``
    ``PriorityTokenBucket`` 与 ``NightBudget`` 拉取 ``match_stats`` 与
    ``match_analysis`` 落入 ``CorpusStore`` ``raw/``：

    - 窗外历史日页（``> lookback_days``）严格零读取、零外部 HTTP 请求；
    - 零历史赔率页请求，零向欧洲 ``bronze/srct/day_page`` 或欧洲技统/分析铜层
      混入亚太行，欧洲 15 项 ``CorpusScope`` 分母保持 0 变动；
    - 已落盘 ``raw/`` 原件幂等跳过、绝不覆写；预算触顶优雅收手，次夜断点续补。
    """
    stats = ApacPostmatchBackfillStats(lookback_days=lookback_days)
    if lookback_days <= 0:
        return stats
    _require_endpoints(settings, APAC_POSTMATCH_DATASETS)
    store.ensure_tree()
    in_window_days = sorted(
        (
            key
            for key in store.raw_keys(SRCT_PROVIDER, DAY_DATASET)
            if is_within_apac_lookback(key, today=today, lookback_days=lookback_days)
        ),
        reverse=True,
    )
    stats.days_in_window = len(in_window_days)
    if not in_window_days:
        return stats
    limiter = rate_limiter if rate_limiter is not None else default_limiter()
    effective_bucket = (
        priority_bucket
        if priority_bucket is not None
        else (srct_priority_bucket() if sleeper is time.sleep else None)
    )
    jitter_rng = random.Random() if rng is None else rng  # noqa: S311 抖动非加密用途
    specs = _apac_endpoint_specs(client, settings)
    seen_sids: set[str] = set()
    for day_key in in_window_days:
        for match in _load_apac_day_matches(store, day_key, stats):
            sid = match.sid
            if sid in seen_sids:
                continue
            seen_sids.add(sid)
            stats.sids_seen += 1
            missing_specs = [
                spec
                for spec in specs
                if not _apac_raw_cached(store, spec.dataset, spec.ext, sid)
            ]
            stats.skipped_cached += len(specs) - len(missing_specs)
            if not missing_specs:
                stats.sids_complete += 1
                continue
            if should_stop is not None and (stop_reason := should_stop()) is not None:
                stats.stopped = stop_reason
                return stats
            try:
                _fetch_apac_sid_specs(
                    store,
                    sid,
                    len(specs),
                    missing_specs,
                    limiter=limiter,
                    sleeper=sleeper,
                    jitter=jitter,
                    jitter_rng=jitter_rng,
                    budget=budget,
                    priority_bucket=effective_bucket,
                    stats=stats,
                )
            except NightStop as stop:
                stats.stopped = stop.reason
                return stats
    return stats


# —— 定向核取（spec 票 05）：已知缺陷原件（空页/仅初盘摘要）的留痕重取 ——
#: 核取键日期的业务时区（北京当日；与当期班拍键同口径）
_RECHECK_TZ = timezone(timedelta(hours=8))
_RECHECK_DAY_FMT = "%Y%m%d"

#: 单 sid 核取结果类别
RecollectOutcome = Literal[
    "ok",  # 解析出 gameDetail 变价行
    "summary_only",  # 仅初盘摘要行（game 有、gameDetail 零）
    "empty",  # 空页（零书商行）
    "content_error",  # 伪 200/坏体（缺 game 数组）
    "http_error",  # 重试耗尽（raw 未落）
    "yielded",  # 预算触顶/连败熔断让位（请求未发）
    "resumed",  # 崩溃窗续写：raw 已落而 bronze 缺 → 零请求补写（原抓取时刻）
    "skipped",  # 当日键已在：bronze 已含该键，或空页/坏体按设计只留 raw
]

#: skipped 的两种来由（RecollectResult.detail；空串=本次有动作）
_DETAIL_RAW_ONLY_NO_CONTENT = "raw_only_no_content"
_DETAIL_BRONZE_REPAIRED = "bronze_repaired_from_raw"


def recheck_key(sid: str, day: str) -> str:
    """定向核取 raw 键：``{sid}@recheck-<YYYYMMDD>``（day=北京当日）。"""
    return f"{sid}@recheck-{day}"


def recollect_sids_from_census(path: Path, classes: set[str]) -> list[str]:
    """
    原件普查产物 → 核取清单（票 05：空页/仅摘要的定向核取母体）。

    普查行形状同 ``core15-raw-audit.jsonl``（``{"sid", "league", "state",
    "raw_key"}``）：按 ``state`` 分类名取 sid，去重后按数值序——确定、可重跑。
    要的分类在普查里零命中即抛 ValueError 并列出实有分类与条数：拼错的分类名
    不让清单静默变空（空清单跑完全是零请求，看着像「已核取」）。
    """
    available: Counter[str] = Counter()
    picked: set[str] = set()
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = cast("dict[str, object]", json.loads(line))
            state = str(row.get("state") or "")
            available[state] += 1
            if state in classes and row.get("sid") is not None:
                picked.add(str(row["sid"]))
    missing = sorted(classes - set(available))
    if missing:
        raise ValueError(
            f"普查 {path.name} 无这些分类: {missing}；"
            + f"实有: {dict(sorted(available.items()))}"
        )
    return sorted(picked, key=lambda sid: (len(sid), sid))


@dataclass(frozen=True)
class RecollectResult:
    """单 sid 核取结果。"""

    sid: str
    key: str
    outcome: RecollectOutcome
    bytes: int = 0  # 响应体字节数（未取到页为 0）
    game_detail_rows: int = 0  # 解析出的 gameDetail 变价行数（0=未解析出）
    detail: str = ""  # 失败摘要 / 让位原因


@dataclass
class RecollectReport:
    """定向核取报告（reason 留痕 + 逐 sid 结果；CLI/flow 返回口径）。"""

    reason: str
    day: str  # 核取键日期（北京当日 YYYYMMDD）
    requests: int = 0
    stopped: str | None = None  # 预算/熔断让位原因；None=清单跑完
    results: list[RecollectResult] = field(default_factory=list)


def _content_outcome(payload: dict[str, object]) -> RecollectOutcome | None:
    """有内容页的落盘类别（ok/summary_only）；空页 None（只留 raw，不写 bronze）。"""
    games = cast("list[object]", payload.get("game") or [])
    details = cast("list[object]", payload.get("game_detail") or [])
    if not games and not details:
        return None
    return "ok" if details else "summary_only"


def _recollect_page(
    store: CorpusStore,
    spec: _EndpointSpec,
    sid: str,
    key: str,
    page: bytes | None,
    error: str | None,
) -> RecollectResult:
    """
    一场核取落盘：HTTP 失败只留痕；有页即落核取键 raw（原件不覆写）。

    bronze 只在页有内容时追加（行 sid=裸 sid，raw_sha 回指核取键工件）：
    空页/坏体只留 raw——silver latest-per-sid 后行胜出，再写一行空页只会
    把好页挤出最新视图（源端下架老页的形态），不带来新信息。
    """
    if page is None:
        return RecollectResult(
            sid=sid, key=key, outcome="http_error", detail=error or "unknown"
        )
    store.ingest_raw(SRCT_PROVIDER, ODDS_DATASET, key, page, ext=spec.ext)
    try:
        payload = spec.parse(page)
    except SrctContentError as exc:
        logger.warning("srct 核取 {} 坏体（{}）", key, exc)
        return RecollectResult(
            sid=sid,
            key=key,
            outcome="content_error",
            bytes=len(page),
            detail=str(exc)[:120],
        )
    content = _content_outcome(payload)
    outcome: RecollectOutcome = "empty"
    if content is not None:
        outcome = content
        store.append_bronze(
            SRCT_PROVIDER,
            ODDS_DATASET,
            [_bronze_row(sid, ODDS_DATASET, _page_sha(page), utc_now_iso(), payload)],
            shard_monthly=True,
        )
    return RecollectResult(
        sid=sid,
        key=key,
        outcome=outcome,
        bytes=len(page),
        game_detail_rows=len(cast("list[object]", payload.get("game_detail") or [])),
    )


def _bronze_raw_shas(store: CorpusStore, sids: set[str]) -> set[str]:
    """这些 sid 的现行 bronze 信封指向的 raw_sha 集（一次流式扫，内存=命中信封）。"""
    return {
        str(env["raw_sha"])
        for env in silver.iter_bronze_envelopes_for_sids(
            store, SRCT_PROVIDER, ODDS_DATASET, BRONZE_VERSIONS[ODDS_DATASET], sids
        )
    }


def _recollect_held(
    store: CorpusStore,
    spec: _EndpointSpec,
    held: dict[int, tuple[str, str, bytes]],
) -> dict[int, RecollectResult]:
    """
    当日键 raw 已在的 sid → 结果（零请求）。``held``：清单下标 → (sid, 键, 页字节)。

    跳过与否看 **bronze 是否已含该键**，不看 raw 在不在：raw 落盘与 bronze
    追加之间崩溃留下的页，这里重解析后续写，行 fetched_at 取台账原抓取时刻
    （不盖补写时钟）。归属按 raw_sha 判——同 sid 的缺陷原件行（另一个
    raw_sha）不算核取键已落。空页/坏体按设计只留 raw，照旧 skipped。
    """
    out: dict[int, RecollectResult] = {}
    content: dict[int, dict[str, object]] = {}
    for index, (sid, key, page) in held.items():
        try:
            payload = spec.parse(page)
        except SrctContentError:
            outcome: RecollectOutcome | None = None
        else:
            outcome = _content_outcome(payload)
            if outcome is not None:
                content[index] = payload
        if outcome is None:
            out[index] = RecollectResult(
                sid=sid, key=key, outcome="skipped", detail=_DETAIL_RAW_ONLY_NO_CONTENT
            )
    wanted = {held[index][0] for index in content}
    in_bronze: set[str] = _bronze_raw_shas(store, wanted) if wanted else set()
    written: set[str] = set()  # 同 sid 在清单里重复出现：只续写一次
    for index in sorted(content):
        sid, key, page = held[index]
        payload = content[index]
        sha = _page_sha(page)
        if sha in in_bronze or sha in written:
            out[index] = RecollectResult(sid=sid, key=key, outcome="skipped")
            continue
        written.add(sha)
        store.append_bronze(
            SRCT_PROVIDER,
            ODDS_DATASET,
            [
                _bronze_row(
                    sid,
                    ODDS_DATASET,
                    sha,
                    store.raw_fetched_at(SRCT_PROVIDER, ODDS_DATASET, key)
                    or utc_now_iso(),
                    payload,
                )
            ],
            shard_monthly=True,
        )
        out[index] = RecollectResult(
            sid=sid,
            key=key,
            outcome="resumed",
            bytes=len(page),
            game_detail_rows=len(
                cast("list[object]", payload.get("game_detail") or [])
            ),
            detail=_DETAIL_BRONZE_REPAIRED,
        )
    return out


def recollect_odds(  # noqa: PLR0913 接缝与 collect_day 同集（防封/预算/测试）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    sids: list[str],
    *,
    reason: str,
    sleeper: Callable[[float], None] | None = None,
    jitter: tuple[float, float] | None = JITTER_RANGE,
    rng: random.Random | None = None,
    rate_limiter: SlidingWindowLimiter | None = None,
    budget: NightBudget | None = None,
) -> RecollectReport:
    """
    定向核取（spec 票 05）：对给定 sid 重新请求 1X2 欧赔页。

    **不覆盖**既有 ``{sid}``/``{sid}@open`` 键——以新键
    ``{sid}@recheck-<YYYYMMDD>``（北京当日）落 raw。bronze 行 sid 仍为裸 sid
    （拍键惯例）：silver latest-per-sid 后行胜出，核取到的完整轨迹自然接管
    缺陷原件（下次 remat 生效；增量按 raw 键剥后缀归 sid）。空页/坏体只留
    raw 不写 bronze（见 ``_recollect_page``）。

    同日重跑可重入：跳过与否看 bronze 是否已含当日键（见 ``_recollect_held``）
    ——raw 已落而 bronze 未写（崩溃窗）的页零请求续写，不等到次日换键。

    逐 sid 结果：ok（解析出 gameDetail 行）/ summary_only（仅初盘摘要行）/
    empty（空页）/ content_error（伪 200 坏体）/ http_error（重试耗尽）/
    yielded（预算触顶或连败熔断让位，请求未发）/ resumed（崩溃窗续写）/
    skipped（当日键已在且无需动作）。

    防封与夜班同口径（闸门滑窗 + 抖动 + 指数退避重试）。budget 缺省不设
    （有界清单）；注入后与夜班同一护栏语义——预算触顶/连败熔断即停，其后
    sid 记 yielded，报告 stopped 留原因（不抛：让位是正常返回）。
    """
    _require_endpoints(settings, (ODDS_DATASET,))
    sleep_fn = sleeper if sleeper is not None else time.sleep
    limiter = rate_limiter if rate_limiter is not None else default_limiter()
    jitter_rng = random.Random() if rng is None else rng  # noqa: S311 抖动非加密用途
    day = datetime.now(_RECHECK_TZ).strftime(_RECHECK_DAY_FMT)
    report = RecollectReport(reason=reason, day=day)
    results = report.results
    spec = next(
        s for s in _endpoint_specs(client, settings) if s.dataset == ODDS_DATASET
    )

    def _yield(start: int, why: str) -> None:
        """预算/熔断让位：start 起的 sid 记 yielded（请求未发）。"""
        report.stopped = why
        results.extend(
            RecollectResult(
                sid=s, key=recheck_key(s, day), outcome="yielded", detail=why
            )
            for s in sids[start:]
        )

    held: dict[int, tuple[str, str, bytes]] = {}  # 清单下标 → (sid, 当日键, 页字节)
    for index, sid in enumerate(sids):
        key = recheck_key(sid, day)
        if store.has(SRCT_PROVIDER, ODDS_DATASET, key):
            held[index] = (
                sid,
                key,
                store.read_raw(SRCT_PROVIDER, ODDS_DATASET, key, ext=spec.ext),
            )
            continue
        try:
            page, wire, error = _attempt_fetch(spec, sid, limiter, sleep_fn, budget)
        except NightStop as stop:  # 预算触顶：本场请求未发出
            _yield(index, stop.reason)
            break
        report.requests += wire
        # 抖动对成败两态都生效（collect_day 同规——失败连发后立即打下一场同样扰站）
        if jitter is not None:
            sleep_fn(jitter_rng.uniform(*jitter))
        result = _recollect_page(store, spec, sid, key, page, error)
        results.append(result)
        if budget is None:
            continue
        try:
            budget.note(result.outcome == "http_error")  # 传输失败计连败（夜班同口径）
        except NightStop as stop:  # 熔断：本场结果已记，其后让位
            _yield(index + 1, stop.reason)
            break
    if held:
        for index, result in _recollect_held(store, spec, held).items():
            results.insert(index, result)
    tally = Counter(r.outcome for r in results)
    logger.info(
        "srct 核取（{}）：{} sid，请求 {}，{}{}",
        reason,
        len(sids),
        report.requests,
        dict(tally),
        f"，让位 {report.stopped}" if report.stopped else "",
    )
    return report
