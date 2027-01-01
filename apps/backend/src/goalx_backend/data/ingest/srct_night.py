"""
源T 夜班调度与请求预算（票 55 切片 13）：Phase1 回填批自动推进。

编排层（采集循环本体在 srct.collect_day）：按季生成日页任务清单 →
夜班窗口（01:00-08:00 家宽，本机墙钟 Asia/Shanghai）内逐日推进 →
~8K 请求/日预算触顶即停 / 连败 5 场熔断当晚收手留痕 → 每夜摘要落
checkpoint 库（srct_night_summaries，`goalx srct-night --list` 晨检）。

季窗 8 月 1 日-次年 7 月 31 日连续 12 个月（非 8-5 月）：CorpusScope 含
挪超/瑞超夏季历，日期集必须全年连续，季标签只作批次记账。采集顺序 =
最新季最新日倒序——趁源端页面还在热区先固化，越老越后。当季上界 =
前天（today-2）：Over 页只取完场行，凌晨收尾场次存在滞后，隔一日采集
零在跑风险。

断点续传语义：done 由本层报（srct_day_status），日页 raw 在而状态缺 =
中断日，次夜仍 pending，collect_day 按 checkpoint 只补缺口零重抓。日页
伪 200（404 内容）记 not_found 留痕，不再夜夜重试——但伪 200 与传输失败
同样计入连败（源端软封锁的最常见形态不许绕开熔断）。场级失败（传输类）
不拦 done——自动前进 + 每夜 failed 摘要可见，单场缺口走手动
`srct-collect --date` 低成本回补（成功件已在 checkpoint，只补失败端点）；
熔断只对系统性故障（连续 5 次失败事件）生效。

老季深度分层（票 18，Phase2/3 扩展批）：起始年 ≤2019 的季窗默认浅深
（每场只打 日页+1x2 轨迹 两请求，跳过深端点——老场深页大概率空，
空页请求纯浪费）；每季首个 pending 日全深探针，统计/亚盘多庄页非空即
升全深（宁可错升不错漏）。判定落 checkpoint（srct_season_depth，跨夜
不重探）；升深后浅深期 done 日自动重开端点集（day/odds 缓存命中，只补
深端点；端点集注册表驱动，票 59 起）。

补欠探缺（票 63 泛化）：done 日按季深度对探缺端点集做 has() 探测——全
深度季=深端点∪基础端点 odds_1x2d，老季判浅深/未判=只基础端点；完成账
指纹带端点集+odds 解析器版本+日页范围版本，任一变动老日自动重开探一遍
（完整日零网络只重新记账）。

挂接：Prefect srct-night deployment 每日 01:00（schedules.py）；窗口逐日
复判（越 08:00 当场收手），手工白天冒烟走 `--no-window`。
"""

from __future__ import annotations

import json
import random
import time
import zlib
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import cast

import httpx
from limits.strategies import MovingWindowRateLimiter
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct
from goalx_backend.rate_limit import (
    PriorityTokenBucket,
    default_limiter,
    srct_priority_bucket,
)

# 夜班窗口（spec story 3）：家宽低峰 01:00-08:00（本机墙钟，不跨午夜）
NIGHT_WINDOW: tuple[dt_time, dt_time] = (dt_time(1, 0), dt_time(8, 0))
# 开班容差（票 12）：Prefect 对 01:00 cron 的 flow 提交可提前亚秒（实测
# 00:59:59.6/.755 两晚整班判死，且窗口外不落摘要行=晨检查库不可见），开班
# 方向放宽 5 分钟；收班边界严格不动（白天防护语义不变）。
NIGHT_OPEN_GRACE = timedelta(minutes=5)
# 当季采集上界回看天数：隔一日再采，Over 页完场行稳态
CURRENT_SEASON_LAG_DAYS = 2
# 尾随重收窗（票 14 #7）：每夜强制重抓近 N 日日页（绕 checkpoint）。
# Over 段凌晨收尾场滞后——首抓标 done 后晚到行永不再进（checkpoint 跳过），
# 隔夜重收把晚到行覆写进 raw，晨建 day_catalog 自愈；有效前沿 D-2→D-1。
# 伪 200（D-1 页未归档）静默跳过，不记 not_found——未成熟日不许被永久
# 踢出 pending。
TRAILING_REFRESH_DAYS = 2
# 摘要 failed 采样上限（全量进日志，行内截断防爆；tasks/flow 返回同口径）
FAILED_SAMPLE_CAP = 20
# 票 18 老季分层：起始年 ≤2019 的季窗默认浅深（两请求/场），探针可升
# 全深；Phase1 窗口（2023/24 起）不落此界，不受影响
LAYERED_SEASON_MAX_START_YEAR = 2019
_DECEMBER = 12  # 自然月推进的年进位点


@dataclass(frozen=True)
class SeasonWindow:
    """一个回填季：8 月 1 日起的连续 12 个月；end=None = 当季开区间。"""

    label: str
    start: str
    end: str | None


# 回填季窗（ADR-0011 决策 5 窗口 + Phase2 扩展批 + 2026-10-05 用户裁决
# 对齐竞彩史窗至 2016-01-01）：2016/17 整季入列（此前仅老探针零头）+
# 2015/16 半季（2016-01-01 起）；最新季优先即处理顺序；起始年 ≤2019 的
# 季自动走票 18 月度探针分层。
PHASE1_SEASONS: tuple[SeasonWindow, ...] = (
    SeasonWindow("2026/27", "2026-08-01", None),
    SeasonWindow("2025/26", "2025-08-01", "2026-07-31"),
    SeasonWindow("2024/25", "2024-08-01", "2025-07-31"),
    SeasonWindow("2023/24", "2023-08-01", "2024-07-31"),
    SeasonWindow("2022/23", "2022-08-01", "2023-07-31"),
    SeasonWindow("2021/22", "2021-08-01", "2022-07-31"),
    SeasonWindow("2020/21", "2020-08-01", "2021-07-31"),
    SeasonWindow("2019/20", "2019-08-01", "2020-07-31"),
    SeasonWindow("2018/19", "2018-08-01", "2019-07-31"),
    SeasonWindow("2017/18", "2017-08-01", "2018-07-31"),
    SeasonWindow("2016/17", "2016-08-01", "2017-07-31"),
    SeasonWindow("2015/16", "2016-01-01", "2016-07-31"),
)


def season_dates(season: SeasonWindow, today: date) -> list[str]:
    """一季日期串（升序）；当季截到 today-2（完场稳态）。"""
    start = date.fromisoformat(season.start)
    end = (
        date.fromisoformat(season.end)
        if season.end is not None
        else today - timedelta(days=CURRENT_SEASON_LAG_DAYS)
    )
    return [
        (start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)
    ]


def phase1_dates(
    today: date, seasons: tuple[SeasonWindow, ...] = PHASE1_SEASONS
) -> list[tuple[str, str]]:
    """(季标签, 日期) 任务清单：最新季优先，季内最新日倒序。"""
    tasks: list[tuple[str, str]] = []
    for season in seasons:  # seasons 本身已按最新在前排列
        tasks.extend((season.label, d) for d in reversed(season_dates(season, today)))
    return tasks


def pending_dates(
    store: CorpusStore,
    today: date,
    seasons: tuple[SeasonWindow, ...] = PHASE1_SEASONS,
) -> list[tuple[str, str]]:
    """未完成日（夜班待办）：done/not_found 之外全是。"""
    settled = store.day_status_dates("done") | store.day_status_dates("not_found")
    return [(s, d) for s, d in phase1_dates(today, seasons) if d not in settled]


def _is_layered(season: SeasonWindow) -> bool:
    """该季窗是否落老季分层界（票 18：起始年 ≤2019）。"""
    return int(season.start[:4]) <= LAYERED_SEASON_MAX_START_YEAR


def _probe_verdict(stats: srct.SrctCollectStats) -> str | None:
    """
    探针日判定（票 18）：full / shallow / None（不断案）。

    宁可错升不错漏（漏=数据永久缺口，升=多花 1/3 请求）：正证据即升全深。
    2026-10-02 用户裁决加密采样：单日样本会漏季内分段存档（如站点按月
    回填），改月度采样——每月首个有场次日探一日，**任一月有证据即 full**，
    全部 12 月干净零证据才 shallow；空场/中断/失败月不记账留待重探。
    """
    if (
        stats.stats_nonempty
        or stats.asian_odds_nonempty
        or stats.over_down_nonempty
        or stats.detail_nonempty
        or stats.analysis_nonempty
    ):
        return srct.DEPTH_FULL
    if stats.stopped is not None or stats.failed or stats.parse_failed:
        return None
    if not stats.scope_sids:
        return None
    return srct.DEPTH_SHALLOW


def _season_months(season: SeasonWindow) -> set[str]:
    """季窗覆盖的自然月集（判定 shallow 的采样完备判据）。"""
    start = date.fromisoformat(season.start)
    fallback_end = start.replace(year=start.year + 1).isoformat()
    end = date.fromisoformat(season.end or fallback_end)
    months: set[str] = set()
    cursor = start
    while cursor <= end:
        months.add(f"{cursor.year:04d}-{cursor.month:02d}")
        year_step = cursor.year + 1 if cursor.month == _DECEMBER else cursor.year
        cursor = date(year_step, cursor.month % _DECEMBER + 1, 1)
    return months


def _resolve_depth(
    season: str,
    day: str,
    windows: dict[str, SeasonWindow],
    depths: dict[str, str],
    probe_months: set[str],
) -> tuple[str, bool]:
    """该日采集深度：返回 (depth, 是否探针日)。老季未判=每月首日全深探。"""
    window = windows.get(season)
    if window is None or not _is_layered(window):
        return srct.DEPTH_FULL, False  # 非分层季窗：不分层
    known = depths.get(season)
    if known is not None:
        return known, False
    if day[:7] in probe_months:
        return srct.DEPTH_SHALLOW, False  # 本月已采样：非探针日走浅深
    return srct.DEPTH_FULL, True


def _record_probe(
    store: CorpusStore,
    depths: dict[str, str],
    season: str,
    day: str,
    window: SeasonWindow,
    probe_months: set[str],
    stats: srct.SrctCollectStats,
) -> None:
    """
    探针日收尾：记账采样月 + 断案持久。

    失败/中断/零场=无效样本：月账不记、断案不落（次夜本月重探）；干净
    零证据才记账。正证据即 full；shallow 须 12 月采样完备且全零证据。
    """
    verdict = _probe_verdict(stats)
    if verdict is None:
        return
    month = day[:7]
    store.add_season_probe_month(season, month)
    probe_months.add(month)
    if verdict == srct.DEPTH_FULL:
        depths[season] = srct.DEPTH_FULL
        store.set_season_depth(season, srct.DEPTH_FULL)
        logger.info(
            "srct night {}: 老季深度判定 full（探针日 {} 有深端点证据）", season, day
        )
        return
    if probe_months >= _season_months(window):
        depths[season] = srct.DEPTH_SHALLOW
        store.set_season_depth(season, srct.DEPTH_SHALLOW)
        logger.info("srct night {}: 老季深度判定 shallow（12 月采样全零证据）", season)


# 补欠完成账指纹（留案票 01③ 完成账键）= 探缺端点集 + 基础端点解析器版本
# + 日页范围版本。任一变动（注册表扩容 / odds 解析器升版 / 日页范围口径
# 修正后 reparse_day_pages 长出新 scope 场）都令指纹失配 → 老日自动重开
# 探一遍（完整日零网络只重新记账；真缺口不丢）
_LEDGER_VERSIONS = (
    f"odds={srct.BRONZE_VERSIONS[srct.ODDS_DATASET]}|day_scope={srct.DAY_SCOPE_VERSION}"
)
# 全深度季的探缺集：深端点 ∪ 基础端点。odds_1x2d 每场必采（浅深成员），此前
# 补欠只探深端点——范围标签修正后新进 scope 的完场场因此漏采 1X2 页
_FULL_PROBE_DATASETS: tuple[str, ...] = (
    *srct.deep_endpoint_datasets(),
    srct.ODDS_DATASET,
)
# 浅深度季的探缺集：只含基础端点（深端点已判空，不探不采）
_SHALLOW_PROBE_DATASETS: tuple[str, ...] = srct.match_endpoint_datasets(
    srct.DEPTH_SHALLOW
)
_deep_endpoints_fp = ",".join(_FULL_PROBE_DATASETS) + "|" + _LEDGER_VERSIONS
_shallow_endpoints_fp = ",".join(_SHALLOW_PROBE_DATASETS) + "|" + _LEDGER_VERSIONS
#: 采集深度 → 该日干净完成时记的完成账指纹（全深日证全探缺集齐；浅深日
#: 只证浅端点齐——老季日后升深，全探缺集指纹下无账即自动重开）
_LEDGER_FP: dict[str, str] = {
    srct.DEPTH_FULL: _deep_endpoints_fp,
    srct.DEPTH_SHALLOW: _shallow_endpoints_fp,
}


def _full_probe_datasets(*, include_legacy_detail: bool = True) -> tuple[str, ...]:
    return (
        *srct.deep_endpoint_datasets(include_legacy_detail=include_legacy_detail),
        srct.ODDS_DATASET,
    )


def _ledger_fp(depth: str, *, include_legacy_detail: bool = True) -> str:
    if depth == srct.DEPTH_SHALLOW:
        return _shallow_endpoints_fp
    return (
        ",".join(_full_probe_datasets(include_legacy_detail=include_legacy_detail))
        + "|"
        + _LEDGER_VERSIONS
    )


def _probe_set(
    season: SeasonWindow,
    depths: dict[str, str],
    *,
    include_legacy_detail: bool = True,
) -> tuple[tuple[str, ...], str]:
    """
    该季补欠探缺的 (端点集, 完成账指纹)。

    老季判全深=全探缺集；否则（判浅深/未判）=浅端点集。
    """
    if _is_layered(season) and depths.get(season.label) != srct.DEPTH_FULL:
        return _SHALLOW_PROBE_DATASETS, _shallow_endpoints_fp
    return (
        _full_probe_datasets(include_legacy_detail=include_legacy_detail),
        _ledger_fp(srct.DEPTH_FULL, include_legacy_detail=include_legacy_detail),
    )


def _ledgers(
    store: CorpusStore, probes: list[tuple[SeasonWindow, tuple[str, ...], str]]
) -> tuple[set[str], set[str], set[str]]:
    """
    完成账按探缺集深度分账：(全探缺集指纹集, 全深度记账日, 浅深度记账日)。

    全探缺集是浅探缺集的超集——全深记账的日对浅探缺同样齐，所以浅深度账
    含全深度账；反向不成立（浅深记账不能豁免深端点）。
    """
    deep_set = set(srct.deep_endpoint_datasets())
    full_fps = {fp for _, datasets, fp in probes if set(datasets) & deep_set}
    ledger_full: set[str] = set()
    for fp in sorted(full_fps):
        ledger_full |= store.srct_deep_days(fp)
    ledger_shallow: set[str] = set(ledger_full)
    for fp in sorted({fp for _, _, fp in probes} - full_fps):
        ledger_shallow |= store.srct_deep_days(fp)
    return full_fps, ledger_full, ledger_shallow


def _depth_backfill_dates(
    store: CorpusStore,
    today: date,
    seasons: tuple[SeasonWindow, ...],
    depths: dict[str, str],
    *,
    include_legacy_detail: bool = True,
) -> list[tuple[str, str]]:
    """
    补抓清单（票 18 升深 + 票 63 规格扩展泛化）。

    判据=done 日 CorpusScope 场次的任一**探缺端点** raw 缺席（跳过端点不记
    checkpoint；传输失败同形态——重试无害且自愈，预算/熔断照护栏计）。
    探缺端点集按季深度：全深度季=深端点 ∪ 基础端点 ``odds_1x2d``；老季判
    浅深或未判=只 ``odds_1x2d``（基础端点两种深度都采，其完整性不等深度
    裁定；深端点已判空不探）。重跑 day/已采端点命中缓存零重抓，只补缺的
    端点——浅深季的重开日经 ``_resolve_depth`` 以 shallow 采集，不碰深端点。
    适用面：

    - Phase1（不分层季）：规格 v2 新四端点（票 59-62）落地前 done 的存量日
      自动补采新端点（~492 日 ≈ 21.6K 请求 ≈ 2.7 夜，票 63 测算）；范围
      标签修正后新进 scope 的完场场补采漏掉的 1X2 页；
    - 老季分层：判全深季照常补全探缺集（升深后浅深期 done 日自动重开）；
      浅深/未判季只探基础端点。

    顺序=补欠在前、pending 殿后（票 63 裁决：存量日深页有源端老化风险，
    ~2.7 夜补完再续推进新日期；季窗内均为最新日倒序）。
    """
    probes = [
        (
            season,
            *_probe_set(season, depths, include_legacy_detail=include_legacy_detail),
        )
        for season in seasons
    ]
    # 完成账排除（留案票 01③），**按季深度各算各的**（correctness B1）：全探缺
    # 集季只认全探缺集指纹下的记账；浅探缺集季认浅+全（全探缺集是浅探缺集的
    # 超集——全深记账的日对浅探缺同样齐）。不能跨季并集：只要窗口里还有一季
    # 在浅指纹上，并集就把浅指纹也排除掉，升深季在浅深期记的 done 日永远不
    # 会对深端点重开。指纹失配 → 老日自动重开补采（真缺口不丢）
    full_fps, ledger_full, ledger_shallow = _ledgers(store, probes)
    done_all = store.day_status_dates("done")
    # day_page 惰性解析：只为仍需探测的 done 日解析 JSON（4,779 行逐行
    # 重解析随语料线性涨——留案票 01③）。全探缺集记账的日对两种深度都齐，
    # 不必解析
    day_sids: dict[str, list[str]] = {}
    for line in store.iter_bronze_lines(srct.SRCT_PROVIDER, srct.DAY_DATASET):
        row = json.loads(line)
        if str(row["sid"]) not in done_all or str(row["sid"]) in ledger_full:
            continue
        payload = cast("dict[str, object] | None", row.get("payload"))
        if payload is not None:
            day_sids[str(row["sid"])] = srct.day_page_sids(payload)
    backfill: list[tuple[str, str]] = []
    for season, datasets, fp in probes:
        done = done_all - (ledger_full if fp in full_fps else ledger_shallow)
        for day in reversed(season_dates(season, today)):
            if day not in done:
                continue
            members = day_sids.get(day)
            if not members:
                # done 日没有可读的日页 bronze 成员：无从探测——不记账
                # （correctness I4：记了就把这一天永久豁免；等日页重解析后再探）
                continue
            if any(
                not store.has(srct.SRCT_PROVIDER, dataset, sid)
                for sid in members
                for dataset in datasets
            ):
                backfill.append((season.label, day))
            else:
                # 探测即记账（留案票 01③ correctness F1）：干净存量 done 日
                # 当场落完成账（记账判据=探测判据同一 has()），次夜起零探测
                # ——首夜付全量探测后收敛，否则存量 3,960 日永不记账
                store.set_srct_deep_day(day, fp)
    return backfill


@dataclass
class SrctNightSummary:
    """一夜运行摘要（持久化行 + CLI/flow 返回口径）。"""

    night_date: str
    started_at: str
    ended_at: str = ""
    stop_reason: str = "completed"  # completed/budget/circuit/window_closed
    dates_attempted: int = 0
    dates_done: int = 0
    dates_not_found: int = 0
    pending_before: int = 0
    pending_after: int = 0
    requests: int = 0
    raw_new: int = 0
    parsed_ok: int = 0  # 吸收进 bronze 的行数
    bronze_repaired: int = 0
    xg_matches: int = 0
    parse_failed_count: int = 0
    failed_count: int = 0
    budget_cap: int = srct.NIGHT_REQUEST_CAP
    apac_sids_seen: int = 0
    apac_raw_new: int = 0
    failed: dict[str, str] = field(default_factory=dict)

    def to_row(self) -> dict[str, object]:
        """持久化行（failed 采样截断；字段序 = checkpoint 表列）。"""
        row: dict[str, object] = asdict(self)
        row["failed_json"] = json.dumps(
            dict(list(self.failed.items())[:FAILED_SAMPLE_CAP]),
            ensure_ascii=False,
        )
        del row["failed"]
        return row


def _in_window(now: datetime, window: tuple[dt_time, dt_time]) -> bool:
    """窗口内判断（start-grace ≤ t < end；grace 落 0 点截断，不跨午夜回绕）。"""
    midnight = datetime.combine(now.date(), dt_time())
    open_edge = max(
        datetime.combine(now.date(), window[0]) - NIGHT_OPEN_GRACE, midnight
    ).time()
    return open_edge <= now.time() < window[1]


def _absorb(summary: SrctNightSummary, stats: srct.SrctCollectStats) -> None:
    """一日统计并进夜摘要（requests 除外——权威口径是预算计费，见 run_night）。"""
    summary.raw_new += stats.raw_new
    summary.parsed_ok += stats.parsed_ok
    summary.bronze_repaired += stats.bronze_repaired
    summary.xg_matches += stats.xg_matches
    summary.parse_failed_count += len(stats.parse_failed)
    summary.failed.update(stats.failed)


def _refresh_trailing_days(  # noqa: PLR0913 接缝与 collect_day 同集（防封/预算）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    today: date,
    seasons: tuple[SeasonWindow, ...],
    summary: SrctNightSummary,
    *,
    budget: srct.NightBudget,
    limiter: MovingWindowRateLimiter,
    jitter: tuple[float, float] | None,
    sleeper: Callable[[float], None],
    rng: random.Random | None,
    priority_bucket: PriorityTokenBucket | None = None,
) -> bool:
    """
    尾随重收（票 14 #7）：近 ``TRAILING_REFRESH_DAYS`` 日日页强制重抓。

    返回 False=预算/熔断耗尽（主循环应不再推进）。伪 200=页未归档
    （D-1 未成熟），静默跳过不记状态——not_found 会把它永久踢出
    pending。仅当季开窗（end=None）追新；历史季窗无「近几日」。
    """
    if not seasons or seasons[0].end is not None:
        return True
    lower = seasons[0].start
    for offset in range(1, TRAILING_REFRESH_DAYS + 1):
        day = (today - timedelta(days=offset)).isoformat()
        if day < lower:
            continue
        try:
            stats = srct.collect_day(
                store,
                settings,
                client,
                date=day,
                jitter=jitter,
                sleeper=sleeper,
                rng=rng,
                rate_limiter=limiter,
                budget=budget,
                depth=srct.DEPTH_FULL,
                refresh_day_page=True,
                priority_bucket=priority_bucket,
            )
        except srct.SrctContentError:
            logger.info("srct night 重收 {}: 页未归档，跳过（不记 not_found）", day)
            continue
        except httpx.HTTPError as exc:
            summary.failed[f"{day}:refresh_day_page"] = str(exc)[:120]
            continue
        _absorb(summary, stats)
        logger.info(
            "srct night 重收 {}: requests={} raw_new={} failed={}",
            day,
            stats.requests,
            stats.raw_new,
            len(stats.failed),
        )
        if stats.stopped is not None:
            summary.stop_reason = stats.stopped
            return False
    return True


def _run_day_tasks(  # noqa: PLR0913 夜班逐日编排共享上下文
    day_tasks: list[tuple[str, str]],
    *,
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    clock: Callable[[], datetime],
    window: tuple[dt_time, dt_time] | None,
    windows: dict[str, SeasonWindow],
    depths: dict[str, str],
    probe_months: dict[str, set[str]],
    summary: SrctNightSummary,
    budget: srct.NightBudget,
    request_cap: int,
    limiter: MovingWindowRateLimiter,
    jitter: tuple[float, float] | None,
    sleep_fn: Callable[[float], None],
    rng: random.Random | None,
    priority_bucket: PriorityTokenBucket | None,
) -> bool:
    """推进一批 ``(season, day)`` 日页任务；返回 ``True`` 表示因停机信号提前终止。"""
    for season, day in day_tasks:
        # 逐日复判窗口：长夜（退避封顶 60s ×N）越 08:00 当场收手
        if window is not None and not _in_window(clock(), window):
            summary.stop_reason = "window_closed"
            return True
        depth, probing = _resolve_depth(
            season, day, windows, depths, probe_months.get(season, set())
        )
        summary.dates_attempted += 1
        try:
            stats = srct.collect_day(
                store,
                settings,
                client,
                date=day,
                jitter=jitter,
                sleeper=sleep_fn,
                rng=rng,
                rate_limiter=limiter,
                budget=budget,
                depth=depth,
                priority_bucket=priority_bucket,
            )
        except srct.SrctContentError as exc:
            store.set_day_status(day, "not_found")
            summary.dates_not_found += 1
            logger.warning("srct night {}: 日页伪 200，记 not_found（{}）", day, exc)
            try:
                budget.note(True)  # 伪 200 = 失败事件（软封锁形态不许绕开熔断）
            except srct.NightStop as stop:
                summary.stop_reason = stop.reason
                return True
            continue
        except httpx.HTTPError as exc:
            summary.failed[f"{day}:day_page"] = str(exc)[:120]
            try:
                budget.note(True)  # 日页级失败同样计入连败
            except srct.NightStop as stop:
                summary.stop_reason = stop.reason
                return True  # 熔断也落摘要留痕
            continue
        _absorb(summary, stats)
        if probing:
            _record_probe(
                store,
                depths,
                season,
                day,
                windows[season],
                probe_months.setdefault(season, set()),
                stats,
            )
        if stats.stopped is not None:
            summary.stop_reason = stats.stopped
            return True
        store.set_day_status(day, "done")
        # 完成账（留案票 01③）：仅零失败记账——部分传输失败日（stats.failed
        # 非空但未触发熔断）不记，次夜 has() 扫描自愈重开（真缺口不丢）。
        # 按当日采集深度的探缺集指纹记账：全深日证全探缺集齐，浅深日只证
        # 浅端点齐——老季日后升深，全探缺集指纹下无账即自动重开
        if not stats.failed:
            store.set_srct_deep_day(
                day,
                _ledger_fp(
                    depth, include_legacy_detail=settings.srct_fetch_legacy_detail
                ),
            )
        summary.dates_done += 1
        logger.info(
            "srct night {} {}: +{} raw / {} req（{} 剩余预算）",
            season,
            day,
            stats.raw_new,
            stats.requests,
            request_cap - budget.requests,
        )
    return False


def run_night(  # noqa: PLR0912, PLR0913, PLR0915, C901 接缝与逐日编排分支随护栏/分层累加
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    today: date | None = None,
    now_fn: Callable[[], datetime] | None = None,
    window: tuple[dt_time, dt_time] | None = NIGHT_WINDOW,
    request_cap: int = srct.NIGHT_REQUEST_CAP,
    failure_streak_cap: int = srct.FAILURE_STREAK_CAP,
    seasons: tuple[SeasonWindow, ...] | None = None,
    jitter: tuple[float, float] | None = srct.JITTER_RANGE,
    sleeper: Callable[[float], None] | None = None,
    rng: random.Random | None = None,
    jc_phase: bool = True,
    apac_lookback_days: int = srct.APAC_POSTMATCH_LOOKBACK_DAYS,
    priority_bucket: PriorityTokenBucket | None = None,
) -> SrctNightSummary:
    """
    推进一夜 Phase1：pending 清单逐日 collect_day 至预算/熔断/清单尽。

    窗口外直接返回 window_closed（不落摘要行——没干活不留痕）；
    干过活的夜（含零 pending 心跳、预算/熔断停机）都落一行摘要。
    """
    clock = now_fn if now_fn is not None else datetime.now
    sleep_fn = sleeper if sleeper is not None else time.sleep
    effective_bucket = (
        priority_bucket
        if priority_bucket is not None
        else (srct_priority_bucket() if sleep_fn is time.sleep else None)
    )
    scoped_seasons = PHASE1_SEASONS if seasons is None else seasons
    started = clock()
    summary = SrctNightSummary(
        night_date=started.date().isoformat(),
        started_at=started.isoformat(timespec="seconds"),
        budget_cap=request_cap,
    )
    if window is not None and not _in_window(started, window):
        summary.stop_reason = "window_closed"
        return summary
    run_today = today if today is not None else started.date()
    tasks = pending_dates(store, run_today, scoped_seasons)
    summary.pending_before = len(tasks)
    # 归档日页重解析在前（续修批 2：瑞超标签差对齐后从现存 raw 恢复完场
    # 行，零网络；首夜扫全量其后零动作）。失败不炸夜班——下一夜重试
    # 单页坏档由 reparse 自己计数；读档/解压层的系统性故障（如归档目录不可读）
    # 记进夜班摘要让晨检看得见；解析器回归之类的意外异常照常上抛炸夜班
    try:
        counts = srct.reparse_day_pages(store)
    except (OSError, EOFError, ValueError, zlib.error) as exc:
        logger.warning("srct day_page 重解析让位（下一夜重试）: {}", exc)
        summary.parse_failed_count += 1
        summary.failed["day_page_reparse"] = f"{type(exc).__name__}: {exc}"[:120]
    else:
        if counts["failed"]:
            summary.parse_failed_count += counts["failed"]
            summary.failed["day_page_reparse"] = (
                f"{counts['failed']}/{counts['stale']} 页重解析失败（下一夜重试）"
            )
    depths = store.season_depths()
    probe_months = {
        label: store.season_probe_months(label)
        for label in (s.label for s in scoped_seasons if _is_layered(s))
    }
    # 补抓（票 18 升深 + 票 63 规格扩展）：done 日缺探缺端点 raw 即重开
    # （缓存命中零重抓，只补缺端点）——全深度季探深端点∪基础端点，浅深/
    # 未判老季只探基础端点 odds_1x2d。补欠在前、pending 殿后（存量日深页
    # 老化风险 > 新日页下线风险）。
    tasks = (
        _depth_backfill_dates(
            store,
            run_today,
            scoped_seasons,
            depths,
            include_legacy_detail=settings.srct_fetch_legacy_detail,
        )
        + tasks
    )
    windows = {season.label: season for season in scoped_seasons}
    budget = srct.NightBudget(
        request_cap=request_cap, failure_streak_cap=failure_streak_cap
    )
    limiter = default_limiter()  # 跨日期共享滑窗（30/min 硬顶连续生效）
    # 尾随重收在前（票 14 #7）：近 2 日日页强制重抓追晚到完场行——每夜
    # ~2 请求+新场端点，预算占比可忽略；耗尽则主循环不再推进
    stopped = not _refresh_trailing_days(
        store,
        settings,
        client,
        run_today,
        scoped_seasons,
        summary,
        budget=budget,
        limiter=limiter,
        jitter=jitter,
        sleeper=sleep_fn,
        rng=rng,
        priority_bucket=effective_bucket,
    )
    in_window_tasks = [
        item
        for item in tasks
        if srct.is_within_apac_lookback(
            item[1], today=run_today, lookback_days=apac_lookback_days
        )
    ]
    older_tasks = [
        item
        for item in tasks
        if not srct.is_within_apac_lookback(
            item[1], today=run_today, lookback_days=apac_lookback_days
        )
    ]
    if not stopped and in_window_tasks:
        stopped = _run_day_tasks(
            in_window_tasks,
            store=store,
            settings=settings,
            client=client,
            clock=clock,
            window=window,
            windows=windows,
            depths=depths,
            probe_months=probe_months,
            summary=summary,
            budget=budget,
            request_cap=request_cap,
            limiter=limiter,
            jitter=jitter,
            sleep_fn=sleep_fn,
            rng=rng,
            priority_bucket=effective_bucket,
        )
    # 亚太早场五赛事 120 天近窗赛后两页补采（Ticket 07 / Ex-R7）：在近窗日页
    # 归档就绪后、十年陈旧回填前，以同一 NightBudget 与 30/min PriorityTokenBucket
    # 补齐近窗亚太完场 match_stats + match_analysis 原件（欧洲分母零改动）。
    if not stopped and apac_lookback_days > 0:
        apac_stats = srct.collect_apac_postmatch_window(
            store,
            settings,
            client,
            today=run_today,
            lookback_days=apac_lookback_days,
            jitter=jitter,
            sleeper=sleep_fn,
            rng=rng,
            rate_limiter=limiter,
            budget=budget,
            priority_bucket=effective_bucket,
            should_stop=(
                None
                if window is None
                else (lambda: None if _in_window(clock(), window) else "window_closed")
            ),
        )
        summary.apac_sids_seen += apac_stats.sids_seen
        summary.apac_raw_new += apac_stats.raw_new
        summary.raw_new += apac_stats.raw_new
        summary.parse_failed_count += len(apac_stats.parse_failed)
        summary.failed.update(apac_stats.failed)
        if apac_stats.requests or apac_stats.raw_new or apac_stats.failed:
            logger.info(
                "srct night {}: apac 近 {}d 补采——{} sid/+{} raw/{} req（{} 剩余预算）",
                summary.night_date,
                apac_lookback_days,
                apac_stats.sids_seen,
                apac_stats.raw_new,
                apac_stats.requests,
                request_cap - budget.requests,
            )
        if apac_stats.stopped is not None:
            summary.stop_reason = apac_stats.stopped
            stopped = True
    if not stopped and older_tasks:
        stopped = _run_day_tasks(
            older_tasks,
            store=store,
            settings=settings,
            client=client,
            clock=clock,
            window=window,
            windows=windows,
            depths=depths,
            probe_months=probe_months,
            summary=summary,
            budget=budget,
            request_cap=request_cap,
            limiter=limiter,
            jitter=jitter,
            sleep_fn=sleep_fn,
            rng=rng,
            priority_bucket=effective_bucket,
        )
    if not stopped:
        summary.stop_reason = "completed"
    # JC 历史回填殿后相位（票 67）：源T 补欠优先，剩余预算推进十年回填
    # （官方域；预算尽/熔断已停则相位自然跳过——只在源T 干净跑完时挂）
    if jc_phase and summary.stop_reason == "completed":
        from goalx_backend.data.ingest import jc_backfill  # noqa: PLC0415 防环局部导入

        try:
            jc_stats = jc_backfill.night_backfill_phase(
                store, settings, client, budget, today=run_today, sleeper=sleep_fn
            )
        except srct.NightStop as stop:  # 预算尽=相位正常停（摘要照落，进度在库）
            jc_stats = jc_backfill.JcBackfillStats(stopped=stop.reason)
        if jc_stats.stopped is not None:
            summary.stop_reason = f"jc_{jc_stats.stopped}"
        logger.info(
            "srct night {}: jc 回填殿后——{} 日尝试/{} 场采/空 {}",
            summary.night_date,
            jc_stats.days_attempted,
            jc_stats.matches_collected,
            jc_stats.empty,
        )
    # requests 权威口径 = 预算计费（含重试/失败路径/触顶未发的那一次）——
    # stats.requests 在异常中断路径会丢已发请求的计数
    summary.requests = budget.requests
    summary.pending_after = len(pending_dates(store, run_today, scoped_seasons))
    summary.failed_count = len(summary.failed)
    summary.ended_at = clock().isoformat(timespec="seconds")
    store.record_night_summary(summary.to_row())
    logger.info(
        "srct night {}: {}，dates {}/{}，req {}/{}，pending {}→{}",
        summary.night_date,
        summary.stop_reason,
        summary.dates_done,
        summary.dates_attempted,
        summary.requests,
        summary.budget_cap,
        summary.pending_before,
        summary.pending_after,
    )
    return summary
