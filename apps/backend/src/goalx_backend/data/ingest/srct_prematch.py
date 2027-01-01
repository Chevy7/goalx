"""
源T 赛前拍点（autoresearch 票 14）——JC 在售场 detail 页赛前快照。

−150/−90/−60/−30min 四档（E-15 阵容线前向真值供给）。

E-15 阵容线冻结的重开条件=名单首次公开时刻的**前向真值**——库内 detail
捕获 100% 赛后（2026-09 以来 420 条赛前=0，2026-11-10 只读实测），本模块
从今晚起供给该真值：starters 从空→11 人齐的最早 observed_at 即首次公开
时刻。冻结词不动（禁事后子集挖掘、无真值不翻案）——本票只供前向读数，
判决词按账本如实落。

**候选面**：JC 业务日板上场（今日页在售足球场）已链源T sid 的场
（jc_prematch_candidates，主库 fixtures/match_codes/mapping 归属函数拼装）。

**拍窗**：四档各占 (n−30, n] 分钟窗（档间 30min 空档是离散拍点设计，
非连续采样）；当期班 */30 cadence 下每档恰一拍。01:00-08:00 家宽夜窗随
当期班让位（凌晨场的 −90/−60/−30 可能结构性缺席——读数按可观测面如实，
晚间场公布窗 −75±30min 全程在拍）。

**落库（独立数据集 match_detail_prematch，票面「分表」裁量）**：复用
detail 抓取/解析器（fetch_detail_page + parse_detail_dispatch，WAF 白名单
客户端与 30/min 滑窗共用当期班同一进程实例），但 raw+bronze 落**专表**
而非 match_detail——独立复核 W1：拍行 sid=裸 sid 若混入 match_detail，
会进 bronze_sids 的 sid 索引掩蔽 collect_day 裸键断窗自愈（夹缝崩溃后
终版 11 人行永不回补，恰伤 E-15 目标人群）；分表后 match_detail 的
bronze_sids 只含夜班裸键行，latest-per-sid silver 语义零扰动，赛前拍
语料按 observed_at 自成读数面。bronze 行 fetched_at=抓取时刻
（observed_at PIT 语义，晚到不回灌、不倒填名义档时刻）。拍失败不占键
（下轮自愈）；夜班已收口（match_detail 裸键在）或已开球的候选跳过。
失败不阻塞当期班其余相位（隔离见 srct_shift.run_shift）。并发积压拍可
对同拍键双落 bronze 行（不同 observed_at，读数侧天然去重——sale probe
先例，接受）。

**拍键带开球纪元**（独立复核 W2）：`{sid}@pre-{n}-{kickoff:%Y%m%d%H%M}`
（UTC）——改期路径保 fixture+link+sid 只改 kickoff（sporttery
update_fixture_kickoff），键不带纪元会让旧日程四键耗尽、新日程真实
比赛日零快照且晨检不可见；带纪元后改期场在新日程重新落拍，废弃日程
的键原样存档（其观测仍是 PIT 诚实的观测）。

预算：≈5–8 场/日 × 4 档 ≈ 32 请求/日，与当期班共用 NightBudget 与滑窗
（同一 run_shift 调用内顺序执行，无跨进程叠加）。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import mapping
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_deep
from goalx_backend.rate_limit import (
    PRIORITY_LIVE,
    PriorityTokenBucket,
    SlidingWindowLimiter,
    throttle,
)

# Ticket 13 (Rule R3): 24/7 临场三拍（-75 / -45 / -20m，不重叠全覆盖 (0, 85]）
PREMATCH_LEADS: tuple[int, ...] = (75, 45, 20)
PREMATCH_WINDOWS: dict[int, tuple[int, int]] = {
    75: (55, 85),
    45: (30, 55),
    20: (0, 30),
}
# 每档参考窗宽（兼容旧常量导出）
PREMATCH_WINDOW_MINUTES = 30
# 停售前首发可达判定：开球距 SaleStop 不超过 90 分钟（如亚太早场 60m、英超早场 60m）
PRE_SALESTOP_MAX_GAP_MINUTES = 90
# 停售前拍点安全缓冲：所有停售前首发拍点严格早于 SaleStop 5 分钟
PRE_SALESTOP_BUFFER_MINUTES = 5
# 拍键中缀（corpus_store.prematch_snapshot_face 的 LIKE 模式与此同源钉死）
PREMATCH_KEY_INFIX = "@pre-"
# 赛前拍独立数据集（W1：不进 match_detail——防 sid 索引掩蔽夜班裸键
# 断窗自愈；票面「与既有同表或按拍点档分表由实现裁」的分表裁量）
PREMATCH_DATASET = "match_detail_prematch"
# 赛前拍 bronze 版本（v2=结构化 match_stats JSON；legacy=v1 detail HTML）
PREMATCH_BRONZE_VERSION = "srct_detail_prematch_v2"
LEGACY_PREMATCH_BRONZE_VERSION = "srct_detail_prematch_v1"
# 首发齐判（足球队首发 11 人；两侧同齐才算「名单已公开」的保守读数）
_STARTERS_COMPLETE = 11


def prematch_key(sid: str, lead_minutes: int, kickoff: datetime) -> str:
    """赛前拍 raw 键（一档一日程一键；kickoff 纪元防改期场键耗尽——W2）。"""
    if kickoff.tzinfo is None:
        kickoff = kickoff.replace(tzinfo=UTC)
    stamp = kickoff.astimezone(UTC).strftime("%Y%m%d%H%M")
    return f"{sid}{PREMATCH_KEY_INFIX}{lead_minutes}-{stamp}"


def _require_aware_utc(moment: datetime, field: str) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"{field} 必须为带时区 datetime")
    return moment.astimezone(UTC)


def pre_salestop_lineup_feasible(kickoff_utc: datetime, salestop_utc: datetime) -> bool:
    """
    判定开球与 ``SaleStop`` 之间是否具备物理停售前首发确认窗口。

    仅当 ``0 < kickoff - salestop <= 90m``（如 13:00 CST 日职联 w/ 12:00 CST 停售、
    20:30 CST 英超早场）返回 True；凌晨 03:00 CST 夜场（停售在昨夜 22:00 CST）
    严禁伪造停售前首发可用性。
    """
    gap = _require_aware_utc(kickoff_utc, "kickoff_utc") - _require_aware_utc(
        salestop_utc, "salestop_utc"
    )
    return timedelta(0) < gap <= timedelta(minutes=PRE_SALESTOP_MAX_GAP_MINUTES)


def pre_salestop_prematch_schedule(
    kickoff_utc: datetime, salestop_utc: datetime
) -> tuple[tuple[int, datetime], ...]:
    """
    返回停售前多拍首发探针时刻表 ``((lead_min, target_utc), ...)``。

    拍点取 ``min(kickoff - lead, salestop - 5m)``（``lead`` ∈ ``(75, 45, 20)``），
    确保全部拍点严格早于 ``salestop_utc``；不可达场次返回空元组。
    """
    kickoff = _require_aware_utc(kickoff_utc, "kickoff_utc")
    salestop = _require_aware_utc(salestop_utc, "salestop_utc")
    if not pre_salestop_lineup_feasible(kickoff, salestop):
        return ()
    cap = salestop - timedelta(minutes=PRE_SALESTOP_BUFFER_MINUTES)
    return tuple(
        (lead, min(kickoff - timedelta(minutes=lead), cap)) for lead in PREMATCH_LEADS
    )


def due_pre_salestop_prematch_lead(
    kickoff_utc: datetime, salestop_utc: datetime, now_utc: datetime
) -> int | None:
    """
    判定当前时刻命中的停售前首发拍档（分钟）；不可达或已停售返回 None。

    已到达拍点时取最晚档位（最小 ``lead``，避免同分钟钳制拍重复触发）；
    尚未到达首档但已落入标准拍窗且严格早于 ``salestop_utc`` 时回退
    ``due_prematch_lead``。
    """
    kickoff = _require_aware_utc(kickoff_utc, "kickoff_utc")
    salestop = _require_aware_utc(salestop_utc, "salestop_utc")
    now = _require_aware_utc(now_utc, "now_utc")
    schedule = pre_salestop_prematch_schedule(kickoff, salestop)
    if not schedule:
        return None
    if now >= salestop:
        return None
    reached = [lead for lead, target in schedule if target <= now]
    if reached:
        return min(reached)
    return due_prematch_lead(kickoff, now)


def due_prematch_lead(kickoff: datetime, now: datetime) -> int | None:
    """
    当前时刻命中的拍档（分钟）；无命中 None。

    互斥拍窗覆盖 ``(0, 85]``：``75 -> (55, 85]``、``45 -> (30, 55]``、
    ``20 -> (0, 30]``，确保边界零双中且无盲区。
    """
    if kickoff.tzinfo is None:
        kickoff = kickoff.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    lead = (kickoff - now).total_seconds() / 60
    if lead <= 0:
        return None
    for n in PREMATCH_LEADS:
        low, high = PREMATCH_WINDOWS[n]
        if low < lead <= high:
            return n
    return None


def lineup_complete(payload: Mapping[str, object]) -> bool:
    """两侧首发各满 11（兼容结构化 ``srct_deep.lineups`` 与旧 ``detail.lineup``）。"""
    structured = payload.get("lineups")
    if isinstance(structured, list):
        home_cnt = sum(
            1
            for r in structured
            if isinstance(r, dict) and r.get("is_starter") and r.get("side") == "home"
        )
        away_cnt = sum(
            1
            for r in structured
            if isinstance(r, dict) and r.get("is_starter") and r.get("side") == "away"
        )
        if home_cnt or away_cnt:
            return home_cnt >= _STARTERS_COMPLETE and away_cnt >= _STARTERS_COMPLETE
    lineup = cast("dict[str, list[object]]", payload.get("lineup") or {})
    return (
        len(lineup.get("home_starters") or []) >= _STARTERS_COMPLETE
        and len(lineup.get("away_starters") or []) >= _STARTERS_COMPLETE
    )


@dataclass
class PrematchStats:
    """一次赛前拍运行的统计（并入当期班摘要口径）。"""

    candidates: int = 0  # 候选场数（JC 已链、未开球）
    due: int = 0  # 落在拍窗内的候选场数
    beats: int = 0  # 本轮落库快照数
    full_xi: int = 0  # 快照中两侧首发已齐数（首次公开时刻读数的日频面）
    sharp_refreshes: int = 0  # 赛前拍触发的联动尖锐盘刷新成功数
    skipped_final: int = 0  # 夜班已收口（裸键在）跳过数
    requests: int = 0
    raw_new: int = 0
    parsed_ok: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None  # budget（NightStop 不上抛——collect_day 先例）


def _fetch_prematch_page(
    client: httpx.Client, settings: Settings, sid: str
) -> tuple[bytes, str, dict[str, object], str]:
    """Fetch & parse one prematch snapshot (structured stats by default)."""
    if settings.srct_fetch_legacy_detail:
        page = srct.fetch_detail_page(client, settings, sid)
        observed_at = srct.utc_now_iso()
        return (
            page,
            observed_at,
            srct.parse_detail_dispatch(page),
            LEGACY_PREMATCH_BRONZE_VERSION,
        )
    if not settings.srct_stats_url:
        msg = "GOALX_SRCT_STATS_URL 未配置"
        raise httpx.InvalidURL(msg)
    page = srct.fetch_stats_page(client, settings, sid)
    observed_at = srct.utc_now_iso()
    return (
        page,
        observed_at,
        srct_deep.parse_stats_deep(page, sid=sid, fetched_at=observed_at),
        PREMATCH_BRONZE_VERSION,
    )


def _invoke_sharp_refresh_hook(
    hook: Callable[[str, datetime, int, bool], object] | None,
    *,
    sid: str,
    kickoff: datetime,
    lead: int,
    is_full_xi: bool,
    key: str,
    stats: PrematchStats,
) -> None:
    """Trigger optional sharp-odds refresh hook without losing the saved lineup beat."""
    if hook is None:
        return
    try:
        hook(sid, kickoff, lead, is_full_xi)
        stats.sharp_refreshes += 1
    except srct.NightStop:
        raise
    except Exception as exc:
        stats.failed[f"{key}:sharp_refresh"] = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("srct prematch sharp refresh {} failed ({})", key, exc)


def run_prematch_beats(  # noqa: PLR0913 接缝集与当期班拍同构（防封/预算/统计一路传参）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    candidates: Sequence[tuple[str, datetime]],
    *,
    now: datetime,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget | None = None,
    priority_bucket: PriorityTokenBucket | None = None,
    on_beat_sharp_refresh: Callable[[str, datetime, int, bool], object] | None = None,
) -> PrematchStats:
    """
    推进一轮赛前拍：逐候选判档 → 未拍即抓 → raw+bronze append。

    幂等：每档以 raw 键查 checkpoint，已拍零重抓；失败拍无键下轮自愈
    （拍窗未过即可补）。budget 触顶不上抛——记 stats.stopped 正常返回
    （collect_day 先例：中断点前的进度已落库且计数入摘要，调方按
    stopped 收手）。observed_at=抓取时刻（PIT），不倒填名义档时刻。

    ponytail: ingest_raw→append_bronze 两段非原子的夹缝崩溃窗会留
    「raw 键在而 bronze 行缺」的单拍缺失（@open 的 C8 同族）——本相
    不修：bronze_sids 索引按 sid 不按拍键，逐拍补判需全量扫描 bronze
    （78k 行/30min 不划算）；升级路径=读数侧发现缺拍时加拍键级 bronze
    索引（bronze_sid_backfill 同构）。独立复核 W1 后本相位已分表
    （PREMATCH_DATASET），该缺失不再波及 match_detail 的裸键自愈面。
    """
    stats = PrematchStats(candidates=len(candidates))
    try:
        for sid, kickoff in candidates:
            if store.has(srct.SRCT_PROVIDER, srct.DETAIL_DATASET, sid):
                stats.skipped_final += 1  # 夜班已收口终版页：赛前拍无增量
                continue
            lead = due_prematch_lead(kickoff, now)
            if lead is None:
                continue
            stats.due += 1
            key = prematch_key(sid, lead, kickoff)  # 开球纪元（W2 改期重拍）
            if store.has(srct.SRCT_PROVIDER, PREMATCH_DATASET, key):
                continue
            throttle(
                limiter,
                srct.REQUEST_WINDOW,
                sleeper,
                priority_bucket=priority_bucket,
                priority=PRIORITY_LIVE,
            )
            if budget is not None:
                budget.charge(1)  # 触顶时本次请求不发出（requests 不计）
            stats.requests += 1
            try:
                page, observed_at, payload, parser_version = _fetch_prematch_page(
                    client, settings, sid
                )
            except (httpx.HTTPError, httpx.InvalidURL, srct.SrctContentError) as exc:
                stats.failed[key] = f"{type(exc).__name__}: {exc}"[:120]
                logger.warning("srct prematch {} failed ({})", key, exc)
                continue
            store.ingest_raw(
                srct.SRCT_PROVIDER, PREMATCH_DATASET, key, page, ext=".html"
            )
            stats.raw_new += 1
            store.append_bronze(
                srct.SRCT_PROVIDER,
                PREMATCH_DATASET,
                [
                    {
                        "provider": srct.SRCT_PROVIDER,
                        "dataset": PREMATCH_DATASET,
                        "sid": sid,
                        "fetched_at": observed_at,
                        "parser_version": parser_version,
                        "raw_sha": store.raw_sha(
                            srct.SRCT_PROVIDER, PREMATCH_DATASET, key
                        ),
                        "payload": payload,
                    }
                ],
                shard_monthly=True,
            )
            stats.parsed_ok += 1
            stats.beats += 1
            is_full_xi = lineup_complete(payload)
            if is_full_xi:
                stats.full_xi += 1
            _invoke_sharp_refresh_hook(
                on_beat_sharp_refresh,
                sid=sid,
                kickoff=kickoff,
                lead=lead,
                is_full_xi=is_full_xi,
                key=key,
                stats=stats,
            )
    except srct.NightStop as stop:
        stats.stopped = stop.reason  # 已落拍计数保留在摘要（correctness F1）
    return stats


def _jc_linked_candidates(
    conn: sqlite3.Connection,
    now: datetime,
    *,
    horizon_minutes: int,
    day_offsets: tuple[int, ...],
) -> list[tuple[str, datetime]]:
    """Resolve linked Source T ``(sid, kickoff)`` rows across a JC board horizon."""
    horizon_from = now.isoformat(timespec="seconds")
    horizon_to = (now + timedelta(minutes=horizon_minutes)).isoformat(
        timespec="seconds"
    )
    business_dates = tuple(
        fx_store.beijing_business_date(now + timedelta(days=offset))
        for offset in day_offsets
    )
    rows = fx_store.jc_board_rows_in_horizon(
        conn,
        business_dates=business_dates,
        kickoff_from_iso=horizon_from,
        kickoff_to_iso=horizon_to,
    )
    sids = mapping.srct_sids_for_fixtures(conn, [int(row["fid"]) for row in rows])
    out: list[tuple[str, datetime]] = []
    for row in rows:
        sid = sids.get(int(row["fid"]))
        if sid is None:
            continue
        kickoff = datetime.fromisoformat(str(row["kickoff"]))
        if kickoff.tzinfo is None:
            kickoff = kickoff.replace(tzinfo=UTC)
        out.append((sid, kickoff))
    return out


def jc_prematch_candidates(
    conn: sqlite3.Connection, now: datetime
) -> list[tuple[str, datetime]]:
    """
    JC 板上场次的已链源T临场拍候选：``[now, now+85min]`` 开球场。

    主库归属函数拼装（fixtures/match_codes/mapping，ADR-0008——无内联 SQL）。
    """
    return _jc_linked_candidates(
        conn,
        now,
        horizon_minutes=max(high for _, high in PREMATCH_WINDOWS.values()),
        day_offsets=(-1, 0, 1),
    )


def jc_listed_sporttery_sids(
    conn: sqlite3.Connection, now: datetime, *, horizon_hours: int = 72
) -> frozenset[str]:
    """Full in-sale Sporttery SID set (independent of the 85m prematch beat window)."""
    candidates = _jc_linked_candidates(
        conn,
        now,
        horizon_minutes=horizon_hours * 60,
        day_offsets=(-1, 0, 1, 2, 3),
    )
    return frozenset(sid for sid, _ in candidates)
