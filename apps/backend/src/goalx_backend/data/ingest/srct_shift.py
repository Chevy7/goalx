"""
源T 当期班（票 65）：竞彩在售 + 当日完赛场次的盘前四类拍。

在售决策拍另按停售前时间桶优先刷新，按实际接收、原件回读和身份复核登记。
该阶段复用当期班预算；既有 @close 仅供归档，不能替代决策拍。

替代已停的源B 双拍与欧赔聚合的实时职能（collection-spec §二）。四类拍：

- **开售拍（open）**：sid 首次出现在在售清单 → 拉 1x2d（顺带取联赛/主客/
  开球建档；CorpusScope 资格在此判定）；
- **每日两拍（daily am/pm）**：墙钟 10/22 点窗各一拍 1x2d（中程轨迹）；
- **临场拍（close）**：开球前自适应窗（凌晨/早场 12h、晚场 2h——凌晨场
  停售提前 3-12h 的已知约束）→ 1x2d + 亚盘 + 大小三请求（喂陈盘/早锁）；
- **完场收口拍**：不在本模块——夜班 collect_day 按日页全量收口（既有
  管线，Over 页隔日稳态）。四拍组合即"当期轨迹 append-only 自建"
  （规格 v2 撤 changeDetail 的裁决）。

**范围重评（每拍入口，零网络）**：开售拍首见即定 ``in_scope``；范围标签
修正后既有 ``in_scope=0`` 行由 ``reclassify_scope`` 按现行标签重判入范围，
并从在档 ``@open`` raw 补 bronze（fetched_at=原抓取时刻）。首拍付全量，
其后每拍一条 ``WHERE in_scope=0`` 空扫。

**赛前拍相位（autoresearch 票 14，srct_prematch）**：JC 板上场在
−150/−90/−60/−30min 四档拍 detail 页快照（E-15 前向真值供给），挂主班
循环后、JC 相位前——共用预算/滑窗/客户端，相位失败只留痕不炸班。

**入口（票 65 实测票 d 结论，2026-09-26）**：live 主机
``/vbsxml/Ballpub/BaSID.js``（采集器客户端桌面 UA 直通）——
``var Ba_Soccer="sid,…"`` ≈410 场 ±2 日窗，**含未开赛在售场**。bf 主机
index.htm=857B 桩、data 主机 soccer_scheduleid.js=SPA 壳（死）、
zq ``/default/getScheduleInfo``=联赛选择状态非清单。

**开球口径**：1x2d meta MatchTime（``YYYY,MM-k,D,H,M,S`` JS Date 参数串，
第二段 "MM-1"=0-based 月编码；**UTC**——2026-09-26 与日页标签实证差 8h）。

**落库**：拍快照进既有 bronze 数据集（odds_1x2d/asian_odds/over_down），
raw 键加拍后缀（``{sid}@open`` / ``@daily-{date}{slot}`` / ``@close``）——
与夜班收口键（裸 sid）互不占位；bronze 行 sid 仍为裸 sid，silver
latest-per-sid 语义天然收敛到收口行（在售期为最新拍，收口后为终版页）。
sid 建档表 srct_shift_matches（corpus_store）；拍去重=checkpoint has()。

防封与夜班共用口径：30/min 滑窗硬顶、2.4s±0.8s 抖动、请求预算（当次运行
上限，缺省 600）；01:00-08:00 家宽夜窗让位夜班不跑。拍失败不重试本轮
（无 raw 键即下轮自动重试——拍天然幂等自愈）。
"""

from __future__ import annotations

import random
import re
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal, cast

import httpx
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import decision_supply
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_decision, team_news
from goalx_backend.data.ingest.shell import DESKTOP_UA
from goalx_backend.data.leagues import apac_early_label_of
from goalx_backend.rate_limit import (
    PRIORITY_LIVE,
    PriorityTokenBucket,
    SlidingWindowLimiter,
    default_limiter,
    srct_priority_bucket,
    throttle,
)

if TYPE_CHECKING:
    from goalx_backend.data.ingest import jc_shift

BEIJING = timezone(timedelta(hours=8))  # 拍时刻表/停售墙钟的业务时区
# 入口清单数据集（raw-only：BaSID 源页留档审计，无 bronze 消费链）
SHIFT_ENTRY_DATASET = "shift_entry"
# 当次运行请求上限：一场全周期 6-10 请求 × 日量 100-300 场分摊到 32 拍/日
SHIFT_REQUEST_CAP = 600
# 夜窗让位（01:00-08:00 与 srct-night 同家宽窗互斥；上限 08:00 收口收早场拍）
SHIFT_INACTIVE_HOURS: frozenset[int] = frozenset(range(1, 8))
# 每日两拍时刻表（墙钟小时窗 → 槽位；与源B 时代 10:40/22:40 拍习惯对齐）
DAILY_SLOTS: dict[str, tuple[int, ...]] = {"am": (10, 11), "pm": (22, 23)}
# 临场拍自适应窗（票 58/27 号矩阵约束）：北京午前开球=凌晨/早场，停售提前
CLOSING_EARLY_KICKOFF_HOUR = 12
_MATCH_TIME_MAX_MONTH = 12  # 月编码越界=坏串（如 "13-1"）
CLOSING_EARLY_LEAD = timedelta(hours=12)
CLOSING_LATE_LEAD = timedelta(hours=2)

_BA_SOCCER_RE = re.compile(r'var Ba_Soccer="([^"]*)"')
# MatchTime 形态 'YYYY,MM-k,D,H,M,S'（JS Date 参数串；第二段 0-based 月编码）
_MATCH_TIME_RE = re.compile(
    r"^(\d{4}),(\d{1,2})-(\d{1,2}),(\d{1,2}),(\d{1,2}),(\d{1,2}),(\d{1,2})$"
)


@dataclass
class ShiftStats:
    """一次当期班运行的统计（CLI/flow 摘要口径）。"""

    run_at: str = ""
    discovered: int = 0  # 在售清单 sid 总数
    known: int = 0  # 已建档 sid 数
    final_collected: int = 0  # 夜班已收口跳过数（裸 sid raw 在）
    open_beats: int = 0
    daily_beats: int = 0
    close_beats: int = 0
    out_scope: int = 0  # 非 CorpusScope 建档数（本轮新见）
    missing_kickoff: int = 0  # MatchTime 不可解建档数（无拍可调度留痕）
    # 发现面补缺（票 05）：视界内 JC 在售数（corpus 侧近似，未减已链）/
    # bfdata 编号直连补到的 sid 数（真差集口径的补侧面）
    gap_waiting: int = 0
    gap_filled: int = 0
    gap_status: str = (
        ""  # ok(...) / valid_zero_coded_matches(...) / source_payload_invalid
    )
    decisions: dict[str, int] = field(default_factory=dict)
    requests: int = 0
    raw_new: int = 0
    parsed_ok: int = 0
    # 票 03 C8：@open 夹缝崩溃窗补 bronze 计数（两窗统一；镜像夜班口径）
    bronze_repaired: int = 0
    # 范围重评（范围标签修正后既有 in_scope=0 建档行 0→1）：改写行数 /
    # 其中补 @open bronze 行数；首拍付全量，其后恒 0
    scope_reclassified: int = 0
    scope_bronze_backfilled: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None  # budget/window_closed；None=清单跑完
    # 赛前拍相位（票 14；候选/落拍/满 XI 快照计数）
    prematch_candidates: int = 0
    prematch_beats: int = 0
    prematch_full_xi: int = 0
    # JC 官方拍相位（票 71；jc: 前缀区分于源T 层）
    jc_discovered: int = 0
    jc_open_beats: int = 0
    jc_daily_beats: int = 0
    jc_close_beats: int = 0
    jc_finalized: int = 0


def parse_basid(body: bytes) -> list[str]:
    """BaSID.js → 足球在售 sid 清单（保序去重；缺 var 空）。"""
    found = _BA_SOCCER_RE.search(body.decode("utf-8", errors="replace"))
    if found is None:
        return []
    seen: dict[str, None] = {}
    for raw in found.group(1).split(","):
        if raw.strip():
            seen.setdefault(raw.strip(), None)
    return list(seen)


# —— 发现面补缺（票 05）——————————————————————————————————————
# bfdata_ut.js（live 页核心数据文件）：当日全量场次（~750 行），行内嵌
# 竞彩编号（如"周日015"）→ 编号直连 JC 在售行，无需名字模糊匹配。
# 行字段位随行漂移（实测 A[1] 与其余行布局不同）→ 编号/开球 JS 参数串
# 一律正则非位提取，不做位置假设。
_JC_CODE_RE = re.compile(r"^周[一二三四五六日]\d{3}$")
_BF_MIN_FIELDS = 8  # 行最小字段数（sid/色彩/联赛/队名/时间骨架）
_JS_DATE_RE = re.compile(r"^(\d{4}),(\d{1,2}),(\d{1,2}),(\d{1,2}),(\d{1,2}),(\d{1,2})$")
# 等源T 视界：只对临开球 ≤36h 的 JC 在售场做补缺——当日 bfdata 覆盖
# 当晚+次日凌晨场，更远的场等它的"当日"到了自然可见（文件只出当日）
GAP_HORIZON = timedelta(hours=36)
# live 主机同站防爬的缓存参数（缺则 200 空体/伪 404，票 65 实测）
_CACHE_BUSTER = "007"


@dataclass(frozen=True)
class JcWaitingRow:
    """JC 当期拍行的等源T 投影（编号/开球/队名）。"""

    code: str
    kickoff: datetime
    home: str
    away: str


@dataclass(frozen=True)
class BfGapRow:
    """
    bfdata 行的补缺投影：竞彩编号 → (sid, 候选开球北京时刻集)。

    行内同形 JS 参数串不止开球一种（已完赛行混更新时刻，correctness
    F3 实测）——收集全部同形字段，完整日期门任一相等即过，防钟面撞车
    与更新时刻先中。
    """

    sid: str
    kickoffs: tuple[datetime, ...]


@dataclass(frozen=True)
class BfdataInspection:
    """bfdata_ut.js 响应结构检查（W0-2 规则 R1 相邻边界 A）。"""

    valid_structure: bool
    total_matches: int
    coded: dict[str, list[BfGapRow]]


def inspect_bfdata_payload(body: bytes) -> BfdataInspection:
    """
    区分「响应结构损坏/总场次异常为零」与「合法零竞彩编码日」。

    合法节假日早晨常见 159 场非竞彩赛事、0 条带官方 MatchCode 行；只有结构
    缺失或总场次为 0 才判定为 ``source_payload_invalid``。
    """
    text = body.decode("utf-8", "replace")
    has_marker = bool(
        re.search(r"(?:var\s+A\s*=|matchcount|matchdate)", text, re.IGNORECASE)
    )
    truncated_tail = bool(re.search(r'[ABC]\[\d+\]="[^"]*$', text))
    declared_match = re.search(r"matchcount\s*=\s*(\d+)", text, re.IGNORECASE)
    declared_count = int(declared_match.group(1)) if declared_match else 0
    total_matches = 0
    coded: dict[str, list[BfGapRow]] = {}
    for match in re.finditer(r'[ABC]\[\d+\]="([^"]*)"', text):
        parts = match.group(1).split("^")
        if len(parts) < _BF_MIN_FIELDS or not parts[0].isdigit():
            continue
        total_matches += 1
        code = next((f for f in parts if _JC_CODE_RE.match(f)), None)
        if code is None:
            continue
        # JS Date 参数串月 0-based（parse_match_time 同规）；全收防更新时刻先中
        kickoffs = tuple(
            datetime(
                int(g.group(1)),
                int(g.group(2)) + 1,
                int(g.group(3)),
                int(g.group(4)),
                int(g.group(5)),
                tzinfo=BEIJING,
            )
            for g in (_JS_DATE_RE.match(f) for f in parts)
            if g is not None
        )
        if kickoffs:
            coded.setdefault(code, []).append(BfGapRow(sid=parts[0], kickoffs=kickoffs))
    valid_structure = (
        has_marker
        and total_matches > 0
        and not truncated_tail
        and (declared_count <= 0 or total_matches >= declared_count)
    )
    return BfdataInspection(
        valid_structure=valid_structure,
        total_matches=total_matches,
        coded=coded,
    )


def parse_bfdata(body: bytes) -> dict[str, list[BfGapRow]]:
    """bfdata_ut.js → 竞彩编号 → 候选行集（纯函数；无编号行跳过，同码全收）。"""
    return inspect_bfdata_payload(body).coded


def _jc_waiting_rows(store: CorpusStore, now: datetime) -> list[JcWaitingRow]:
    """JC 当期拍行 → 视界内等源T 列表。"""
    waiting: list[JcWaitingRow] = []
    for row in store.jc_shift_matches().values():
        if row.get("finalized"):
            continue
        code = row.get("code")
        kickoff = row.get("kickoff_utc")
        if not code or not isinstance(kickoff, str) or not kickoff:
            continue
        try:
            moment = datetime.fromisoformat(kickoff)
        except ValueError:
            continue
        if now < moment <= now + GAP_HORIZON:
            waiting.append(
                JcWaitingRow(
                    code=str(code),
                    kickoff=moment,
                    home=str(row.get("home")),
                    away=str(row.get("away")),
                )
            )
    return waiting


def _live_root(settings: Settings) -> str | None:
    """Derive Source T live-host Referer origin even when legacy detail URL is empty."""
    for candidate in (
        settings.srct_detail_url,
        settings.srct_stats_url,
        settings.srct_odds_url,
        settings.srct_day_url,
    ):
        found = re.match(r"https?://[^/]+", candidate or "")
        if found is not None:
            return found.group(0)
    return None


def _fill_gap_sids(  # noqa: C901, PLR0913 同 run_shift 接缝集（闸门/预算/统计一路传参）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    sids: list[str],
    known: dict[str, dict[str, object]],
    now: datetime,
    stats: ShiftStats,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget,
    priority_bucket: PriorityTokenBucket | None = None,
) -> list[str]:
    """
    JC 在售等源T 差集 → bfdata 编号直连补 sid（票 05）。

    等源T 判据（corpus 侧近似）：jc_shift_matches 临开球 ≤36h 带编号的行，
    其编号连到的 sid 不在 Ba_Soccer 当班清单也不在已建档集。补到的 sid
    并入主循环走 _advance_sid（建档/四类拍/mapping live 兜底全复用）；
    差集可见性由 stats.gap_waiting/gap_filled + 晨检项留痕。
    """
    waiting = _jc_waiting_rows(store, now)
    stats.gap_waiting = len(waiting)
    if not waiting:
        return []
    if not settings.srct_bfdata_url:
        logger.info(
            "srct shift 补缺待命：{} 场等源T（bfdata_url 未配置）", len(waiting)
        )
        return []
    live_root = _live_root(settings)
    throttle(
        limiter,
        srct.REQUEST_WINDOW,
        sleeper,
        priority_bucket=priority_bucket,
        priority=PRIORITY_LIVE,
    )
    budget.charge(1)  # 与 _entry 同口径：1 请求入闸入账
    stats.requests += 1
    response = client.get(
        settings.srct_bfdata_url,
        params={"r": _CACHE_BUSTER},
        headers={
            "User-Agent": DESKTOP_UA,
            **({"Referer": f"{live_root}/"} if live_root else {}),
        },
        timeout=25.0,
    )
    response.raise_for_status()
    # 取证面（票 05 运行核验 2026-11-02 补）：raw 每日一槽存最新体——
    # 缺账/零编码行排查有据（此前 parse-only 无痕迹，核验只能反推）；
    # 日期取北京钟面（与 entry/daily 拍键同规，correctness F2）
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        "bfdata",
        f"@gap-{now.astimezone(BEIJING):%Y%m%d}",
        response.content,
        ext=".js",
    )
    inspection = inspect_bfdata_payload(response.content)
    if not inspection.valid_structure:
        # 响应结构损坏或总场次异常为 0 → 源端异常（规则 R1 相邻边界 A）
        stats.gap_status = "source_payload_invalid"
        stats.failed["gap_fill"] = (
            "source_payload_invalid: bfdata 响应结构损坏或总场次异常为 0（零编码行）"
        )
        logger.warning(
            "srct shift 补缺 bfdata 响应异常（{} 字节, total={}）",
            len(response.content),
            inspection.total_matches,
        )
        return []
    coded = inspection.coded
    if not coded:
        # 合法响应含非竞彩赛事但零竞彩 MatchCode 行（如平安夜淡季早晨）
        stats.gap_status = (
            f"valid_zero_coded_matches(total={inspection.total_matches}, coded=0)"
        )
        logger.info("srct shift 补缺 bfdata {}", stats.gap_status)
        return []
    stats.gap_status = f"ok(total={inspection.total_matches}, coded={len(coded)})"
    out: list[str] = []
    for wait in waiting:
        candidates = coded.get(wait.code) or []
        # 完整日期门（correctness F3）：候选行任一开球时刻与 JC 开球相等
        # 才补——同码残行/更新时刻串/钟面撞车全被此门挡下（宁缺勿错）
        matched = next(
            (
                row
                for row in candidates
                if wait.kickoff.astimezone(BEIJING) in row.kickoffs
            ),
            None,
        )
        if matched is None:
            if candidates:
                logger.warning(
                    "srct shift 补缺 {} 开球不齐（JC={}），跳过",
                    wait.code,
                    wait.kickoff.astimezone(BEIJING).isoformat(timespec="minutes"),
                )
            continue  # 无候选=明日场等它的"当日"到（视界内自愈）
        if matched.sid in sids:
            continue  # Ba_Soccer 已有
        existing = known.get(matched.sid)
        if existing is not None:
            if not existing.get("in_scope"):
                _repair_open_bronze(store, matched.sid, stats)
                store.set_shift_scope(
                    matched.sid, 1, capture_reason=CAPTURE_REASON_SPORTTERY
                )
                refreshed = store.shift_match(matched.sid)
                if refreshed is not None:
                    known[matched.sid] = refreshed
                out.append(matched.sid)
            continue
        out.append(matched.sid)
        logger.info(
            "srct shift 补缺：{} {} vs {} → sid {}（Ba_Soccer 缺）",
            wait.code,
            wait.home,
            wait.away,
            matched.sid,
        )
    stats.gap_filled = len(out)
    return out


def parse_match_time(raw: object) -> datetime | None:
    """
    1x2d meta MatchTime（JS Date 参数串）→ 开球 UTC 时刻；不可解 None。

    '2026,09-1,26,03,00,00' = new Date(2026, 9-1, 26, 3, 0, 0) =
    2026-09-26 03:00 UTC（0-based 月：第二段右数=减项；UTC 与日页标签
    差 8h 实证，见模块 docstring）。
    """
    found = _MATCH_TIME_RE.match(str(raw or "").strip())
    if found is None:
        return None
    year, month, month_sub, day, hour, minute, second = (int(g) for g in found.groups())
    # JS 0-based 月编码："09-1" 求值=索引 8 → 日历 9 月（与日页标签实证）
    month = month - month_sub + 1
    if not 1 <= month <= _MATCH_TIME_MAX_MONTH:
        return None
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except ValueError:
        return None


def open_key(sid: str) -> str:
    """开售拍 raw 键。"""
    return f"{sid}@open"


def daily_key(sid: str, day: str, slot: str) -> str:
    """每日拍 raw 键（一日一槽一键）。"""
    return f"{sid}@daily-{day}{slot}"


def close_key(sid: str, dataset: str) -> str:
    """临场拍 raw 键（数据集后缀防跨端点撞键）。"""
    return f"{sid}@close-{dataset}"


def slot_for_hour(hour: int) -> str | None:
    """墙钟小时 → 当日槽位（10/11=am，22/23=pm；其余 None 不拍 daily）。"""
    for slot, hours in DAILY_SLOTS.items():
        if hour in hours:
            return slot
    return None


def closing_lead(kickoff_utc: datetime) -> timedelta:
    """临场拍提前量：北京午前开球（凌晨/早场）12h，其余 2h。"""
    beijing_hour = kickoff_utc.astimezone(BEIJING).hour
    if beijing_hour < CLOSING_EARLY_KICKOFF_HOUR:
        return CLOSING_EARLY_LEAD
    return CLOSING_LATE_LEAD


def _beat_fetchers(
    client: httpx.Client, settings: Settings
) -> dict[str, Callable[[str], bytes]]:
    """拍端点集：数据集 → 抓取函数（收口口径与夜班同端点同头）。"""
    return {
        srct.STATS_DATASET: lambda sid: srct.fetch_stats_page(client, settings, sid),
        srct.ODDS_DATASET: lambda sid: srct.fetch_odds_js(client, settings, sid),
        srct.ASIANODDS_DATASET: lambda sid: srct.fetch_asianodds_page(
            client, settings, sid
        ),
        srct.OVERDOWN_DATASET: lambda sid: srct.fetch_overdown_page(
            client, settings, sid
        ),
    }


def _beat_ext(dataset: str) -> str:
    """拍的 raw 扩展名（与注册表口径一致）。"""
    return next(spec.ext for spec in srct.SPEC_ENDPOINTS if spec.dataset == dataset)


def _parse_fn(dataset: str) -> Callable[[bytes], dict[str, object]]:
    """拍的解析函数（与夜班同解析器——bronze 版本同轨）。"""
    return srct.endpoint_wiring(dataset)[1]


def _run_beat(  # noqa: PLR0913 同 collect_day 接缝集（防封/预算/统计）
    store: CorpusStore,
    sid: str,
    dataset: str,
    key: str,
    fetch: Callable[[str], bytes],
    stats: ShiftStats,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget | None,
    priority_bucket: PriorityTokenBucket | None = None,
) -> dict[str, object] | None:
    """
    一拍：闸门 → 预算 → 拉取 → raw+bronze（键=拍键，行 sid=裸 sid）。

    解析失败不落 raw（坏页不占拍键——下轮自动重试，幂等自愈）；传输/
    内容失败只计数。返回解析 payload（开售拍建档用），失败 None。
    """
    throttle(
        limiter,
        srct.REQUEST_WINDOW,
        sleeper,
        priority_bucket=priority_bucket,
        priority=PRIORITY_LIVE,
    )
    if budget is not None:
        budget.charge(1)
    stats.requests += 1
    try:
        page = fetch(sid)
        payload = _parse_fn(dataset)(page)
    except (httpx.HTTPError, srct.SrctContentError) as exc:
        stats.failed[f"{key}"] = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("srct shift {} failed ({})", key, exc)
        return None
    store.ingest_raw(srct.SRCT_PROVIDER, dataset, key, page, ext=_beat_ext(dataset))
    stats.raw_new += 1
    # 新抓：抓取时刻=现在（ingest_raw 刚落的台账行同戳）
    _append_beat_bronze(
        store,
        sid,
        dataset,
        key,
        payload,
        stats,
        fetched_at=srct.utc_now_iso(),
    )
    return payload


def _append_beat_bronze(  # noqa: PLR0913
    store: CorpusStore,
    sid: str,
    dataset: str,
    key: str,
    payload: dict[str, object],
    stats: ShiftStats,
    *,
    fetched_at: str,
    attested_repair_key: str | None = None,
) -> None:
    """
    拍快照进 bronze（行 sid=裸 sid；raw_sha 回指拍键工件）。

    fetched_at=该拍键 raw 工件的抓取时刻：新抓传当前时刻；raw 早已在档的
    补写（_repair_open_bronze）传台账原抓取时刻——silver 观测时刻与 as-of
    重放都按 fetched_at 取可见信封，盖补写时刻会把页错档成补写拍才看到。
    """
    store.append_bronze(
        srct.SRCT_PROVIDER,
        dataset,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": dataset,
                "sid": sid,
                "fetched_at": fetched_at,
                "parser_version": srct.BRONZE_VERSIONS[dataset],
                "raw_sha": store.raw_sha(srct.SRCT_PROVIDER, dataset, key),
                "payload": payload,
            }
        ],
        attested_repair_key=attested_repair_key,
        shard_monthly=True,
    )
    stats.parsed_ok += 1


#: @open 补判结果：appended=补追加；skipped=无需/无法补（bronze 已在、raw
#: 不在台账、解析器不兼容）；deferred=读档故障留待下轮
_OpenRepair = Literal["appended", "skipped", "deferred"]


def _repair_open_bronze(store: CorpusStore, sid: str, stats: ShiftStats) -> _OpenRepair:
    """
    @open 拍键在而 bronze 无该 sid 行 → 本地重解析补追加。

    票 03 C8：ingest_raw→append_bronze 两段非原子的两个夹缝崩溃窗（建档
    行有无各一）在此统一补——镜像夜班 _handle_cached 的 membership 口径，
    latest-per-sid 语义下多余行自动收敛。越线/被推迟场再无后续拍可救，
    补判须在开球线检查之前。撕裂 member（EOFError/OSError）推迟到下轮，
    不炸拍班（C5 同族裁决：读者无锁、降级不中断）。

    补写行 fetched_at 取 raw 台账的原抓取时刻（页是开售拍当时看到的），
    台账行缺席才回退当前时刻。
    """
    key = open_key(sid)
    if not store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, key):
        return "skipped"
    try:
        if sid in store.bronze_sids(
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        ):
            return "skipped"
        payload = _parse_fn(srct.ODDS_DATASET)(
            store.read_raw(
                srct.SRCT_PROVIDER,
                srct.ODDS_DATASET,
                key,
                ext=_beat_ext(srct.ODDS_DATASET),
            )
        )
    except (OSError, EOFError) as exc:
        logger.warning("srct shift @open bronze 补判推迟（{}）：{}", sid, exc)
        return "deferred"
    except srct.SrctContentError:
        return "skipped"  # 解析器升版不兼容：留待下轮重拍（键在但行废）
    fetched_at = store.raw_fetched_at(srct.SRCT_PROVIDER, srct.ODDS_DATASET, key)
    _append_beat_bronze(
        store,
        sid,
        srct.ODDS_DATASET,
        key,
        payload,
        stats,
        fetched_at=fetched_at or srct.utc_now_iso(),
        attested_repair_key=key,
    )
    stats.bronze_repaired += 1
    return "appended"


# Ticket 13 (Rule R3): 动态在售范围标签（绝不污染静态 15 项历史回测分母）
CAPTURE_REASON_CORPUS = "corpus_scope"
CAPTURE_REASON_APAC_EARLY = "apac_early_window"
CAPTURE_REASON_SPORTTERY = "listed_sporttery"
CAPTURE_REASON_POOL = "listed_pool"
CAPTURE_REASON_POLYMARKET = "listed_polymarket"


def classify_capture_reason(
    league: str,
    *,
    is_listed_sporttery: bool = False,
    is_listed_pool: bool = False,
    is_listed_polymarket: bool = False,
) -> str | None:
    """Classify capture scope without polluting the static 15-league denominator."""
    league_text = str(league)
    if srct.scope_label(league_text) is not None:
        return CAPTURE_REASON_CORPUS
    if apac_early_label_of(league_text) is not None:
        return CAPTURE_REASON_APAC_EARLY
    if is_listed_sporttery:
        return CAPTURE_REASON_SPORTTERY
    if is_listed_pool:
        return CAPTURE_REASON_POOL
    if is_listed_polymarket:
        return CAPTURE_REASON_POLYMARKET
    return None


def _upsert_match(
    store: CorpusStore,
    sid: str,
    payload: dict[str, object],
    *,
    kickoff: datetime | None,
    beat: bool = True,
    capture_reason: str | None = None,
) -> None:
    """开售拍建档/拍后刷新（联赛/主客/开球/scope 资格与 capture_reason）。"""
    meta = cast("dict[str, object]", payload.get("meta") or {})
    league = str(meta.get("league") or "")
    reason = (
        capture_reason
        if capture_reason is not None
        else classify_capture_reason(league)
    )
    store.upsert_shift_match(
        {
            "sid": sid,
            "league": league,
            "home": str(meta.get("home") or ""),
            "away": str(meta.get("away") or ""),
            "kickoff_utc": kickoff.isoformat() if kickoff else None,
            "in_scope": int(reason is not None),
            "capture_reason": reason or "",
            "beats": 1 if beat else 0,
            "last_beat_at": srct.utc_now_iso() if beat else None,
        }
    )


def _bump_beats(
    store: CorpusStore, row: dict[str, object], count: int
) -> dict[str, object]:
    """拍后计数刷新（beats/last_beat_at）；返回刷新行供同轮续拍累计。"""
    row = dict(row)
    row["beats"] = int(cast("int", row.get("beats") or 0)) + count
    row["last_beat_at"] = srct.utc_now_iso()
    store.upsert_shift_match(row)
    return row


@dataclass(frozen=True)
class ScopeReclass:
    """
    范围重评结果。

    reclassified=入范围（in_scope 0→1）行数；bronze_backfilled=其中补
    ``@open`` bronze 行数；raw_missing=其中无 ``@open`` raw 可补行数。
    """

    reclassified: int
    bronze_backfilled: int
    raw_missing: int


def collect_sharp_ah_detail(  # noqa: PLR0913
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    sid: str,
    *,
    open_cids: frozenset[str] | None,
    stats: ShiftStats,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget,
    cid: str = "47",
    priority_bucket: PriorityTokenBucket | None = None,
) -> bool:
    """
    Fetch sharp AH detail trajectory & half-time quotes (default ``cid=47``).

    Skips with zero requests when URL template is unset, when ``open_cids`` is
    known and excludes ``cid``, or when already cached in ``store``.
    """
    if not settings.srct_sharp_ah_detail_url:
        return False
    if open_cids is not None and cid not in open_cids:
        return False
    key = f"{sid}@cid{cid}"
    if store.has(srct.SRCT_PROVIDER, srct.SHARP_AH_DETAIL_DATASET, key):
        return False
    throttle(
        limiter,
        srct.REQUEST_WINDOW,
        sleeper,
        priority_bucket=priority_bucket,
        priority=PRIORITY_LIVE,
    )
    budget.charge(1)
    stats.requests += 1
    try:
        body = srct.fetch_sharp_ah_detail(client, settings, sid, cid=cid)
        half_quotes = srct.parse_half_ah_quotes(body)
    except (httpx.HTTPError, httpx.InvalidURL, srct.SrctContentError) as exc:
        stats.failed[f"{key}:{srct.SHARP_AH_DETAIL_DATASET}"] = (
            f"{type(exc).__name__}: {exc}"[:120]
        )
        logger.warning("srct sharp_ah_detail {} failed ({})", key, exc)
        return False
    observed_at = srct.utc_now_iso()
    store.ingest_raw(
        srct.SRCT_PROVIDER, srct.SHARP_AH_DETAIL_DATASET, key, body, ext=".html"
    )
    stats.raw_new += 1
    store.append_bronze(
        srct.SRCT_PROVIDER,
        srct.SHARP_AH_DETAIL_DATASET,
        [
            {
                "provider": srct.SRCT_PROVIDER,
                "dataset": srct.SHARP_AH_DETAIL_DATASET,
                "sid": sid,
                "fetched_at": observed_at,
                "parser_version": srct.SHARP_AH_DETAIL_BRONZE_VERSION,
                "raw_sha": store.raw_sha(
                    srct.SRCT_PROVIDER, srct.SHARP_AH_DETAIL_DATASET, key
                ),
                "payload": {"cid": cid, "half_quotes": half_quotes},
            }
        ],
        shard_monthly=True,
    )
    stats.parsed_ok += 1
    return True


def _extract_open_cids(payload: Mapping[str, object] | None) -> frozenset[str] | None:
    if not isinstance(payload, Mapping):
        return None
    books = payload.get("books")
    if not isinstance(books, list):
        return None
    return frozenset(
        str(b["cid"]) for b in books if isinstance(b, Mapping) and b.get("cid")
    )


def reclassify_scope(
    store: CorpusStore,
    stats: ShiftStats,
    *,
    listed_sporttery_sids: frozenset[str] = frozenset(),
    listed_pool_sids: frozenset[str] = frozenset(),
    listed_polymarket_sids: frozenset[str] = frozenset(),
) -> ScopeReclass:
    """
    范围重评（零网络、幂等）：``in_scope=0`` 建档行按现行范围标签重判。

    开售拍首见即定 in_scope（``_upsert_match``），此后范围标签修正（瑞超
    「瑞典超」收编，leagues.SCOPE_RAW_LABELS）不回刷既有行——这些行卡在
    ``_advance_sid`` 的非 scope 早退处，完场后不再出现在当期班页，逐拍路径
    救不回。每拍扫 ``in_scope=0`` 行：league 现可解析 → 先补 ``{sid}@open``
    bronze（走 ``_repair_open_bronze`` 同一路径——raw 台账行在且 bronze 缺
    才追加，fetched_at=原抓取时刻），再只把该行的 ``in_scope`` 改成 1
    （定点 UPDATE：不整行写回，免得盖掉并发拍对 beats/last_beat_at 的推进）。

    次序=先补 bronze 后改行：两步间崩溃的行仍是 ``in_scope=0``，下拍重评
    自愈（bronze 已在只改行）；读档故障（deferred）同理留到下拍。范围资格
    与 ``@open`` 页能否补上无关——无 raw/解析器不兼容的行照常入范围。

    首拍付全量后收敛：其后每拍=一条 ``WHERE in_scope=0`` 查询 + 标签判定，
    不可解析的行（罗丙/友谊赛类）原地不动。
    """
    reclassified = bronze_backfilled = raw_missing = 0
    for row in store.shift_matches_out_of_scope():
        league = str(row.get("league") or "")
        sid = str(row["sid"])
        reason = classify_capture_reason(
            league,
            is_listed_sporttery=sid in listed_sporttery_sids,
            is_listed_pool=sid in listed_pool_sids,
            is_listed_polymarket=sid in listed_polymarket_sids,
        )
        if reason is None:
            continue
        repair = _repair_open_bronze(store, sid, stats)
        if repair == "deferred":
            continue
        if repair == "appended":
            bronze_backfilled += 1
        elif not store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, open_key(sid)):
            raw_missing += 1
        store.set_shift_scope(sid, 1, capture_reason=reason)
        reclassified += 1
    for row in store.shift_matches_missing_capture_reason():
        league = str(row.get("league") or "")
        sid = str(row["sid"])
        reason = classify_capture_reason(
            league,
            is_listed_sporttery=sid in listed_sporttery_sids,
            is_listed_pool=sid in listed_pool_sids,
            is_listed_polymarket=sid in listed_polymarket_sids,
        )
        if reason is not None:
            store.set_shift_scope(sid, 1, capture_reason=reason)
    if reclassified:
        logger.info(
            "srct shift 范围重评：{} 行入范围，补 @open bronze {} 行（无 raw {} 行）",
            reclassified,
            bronze_backfilled,
            raw_missing,
        )
    return ScopeReclass(reclassified, bronze_backfilled, raw_missing)


def run_shift(  # noqa: PLR0911, PLR0912, PLR0913, PLR0915, C901 拍决策接缝集随四类拍/赛前拍/缺账面累加（同 collect_day 先例）
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    now_fn: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    jitter: tuple[float, float] | None = srct.JITTER_RANGE,
    request_cap: int = SHIFT_REQUEST_CAP,
    rate_limiter: SlidingWindowLimiter | None = None,
    budget: srct.NightBudget | None = None,
    enforce_window: bool = False,
    prematch_candidates: Sequence[tuple[str, datetime]] | None = None,
    decision_conn: sqlite3.Connection | None = None,
    receipt_clock: Callable[[], datetime] | None = None,
    resolve_players: team_news.Resolve | None = None,
    listed_sporttery_sids: frozenset[str] = frozenset(),
    listed_pool_sids: frozenset[str] = frozenset(),
    listed_polymarket_sids: frozenset[str] = frozenset(),
) -> ShiftStats:
    """
    推进一次当期班：在售清单 → 逐 sid 四类拍决策 → raw+bronze append。

    Ticket 13 (Rule R3) 起默认 24/7 运行（取消 01:00-08:00 静默窗）；
    仅显式传 ``enforce_window=True`` 时才启用旧静默窗拦截。
    """
    now = now_fn() if now_fn is not None else datetime.now(UTC)
    stats = ShiftStats(run_at=now.isoformat(timespec="seconds"))
    if enforce_window and now.astimezone(BEIJING).hour in SHIFT_INACTIVE_HOURS:
        stats.stopped = "window_closed"
        return stats
    if not settings.srct_basid_url:
        msg = "srct_basid_url 未配置（当期班入口，票 65 实测真值见 .env）"
        raise RuntimeError(msg)
    if decision_conn is not None and budget is None:
        # 15 分钟一班；减去下一班切换和读面发布裕量。网络耗时另受逐请求超时约束。
        left = (
            (15 - now.minute % 15) * 60
            - now.second
            - decision_supply.RESERVE.total_seconds()
        )
        request_cap = min(
            request_cap, max(1, int(left * srct.RATE_LIMIT_PER_MINUTE / 60))
        )
    budget = budget if budget is not None else srct.NightBudget(request_cap=request_cap)
    limiter = rate_limiter if rate_limiter is not None else default_limiter()
    bucket = (
        srct_priority_bucket()
        if rate_limiter is None and sleeper is time.sleep
        else None
    )
    jitter_rng = random.Random() if rng is None else rng  # noqa: S311 抖动非加密用途
    fetchers = _beat_fetchers(client, settings)
    # JC 先于宽域入口与冷历史；用同一个额度和限流器，@close 只留后验用途。
    if decision_conn is not None:
        collector = srct_decision.Collector(
            decision_conn,
            store,
            fetchers,
            limiter,
            bucket,
            budget,
            sleeper,
            receipt_clock or (lambda: datetime.now(UTC)),
            parse_match_time,
        )
        try:
            stats.decisions = collector.run(
                decision_supply.calendar(decision_conn, now)
            )
            if budget.failure_streak < budget.failure_streak_cap:
                auxiliary = decision_supply.calendar(decision_conn, now, auxiliary=True)
                stats.decisions.update(collector.run_news(auxiliary, resolve_players))
                if budget.failure_streak < budget.failure_streak_cap and auxiliary:
                    stats.decisions["fotmob_news"] = collector.supplement(
                        auxiliary, client, settings
                    )
        except (sqlite3.Error, OSError, ValueError) as exc:
            stats.failed["decision_supply"] = str(exc)[:120]
        stats.requests += collector.attempts
        stats.raw_new += collector.raw_new
        stats.parsed_ok += collector.raw_new
        if budget.failure_streak >= budget.failure_streak_cap:
            stats.stopped = "circuit"
            return stats
    # 范围重评（零网络）先于建档快照：改写后的 in_scope 当拍即生效；放在
    # 入口清单拉取之前——完场行救回不依赖当期班页可达
    reclass = reclassify_scope(
        store,
        stats,
        listed_sporttery_sids=listed_sporttery_sids,
        listed_pool_sids=listed_pool_sids,
        listed_polymarket_sids=listed_polymarket_sids,
    )
    stats.scope_reclassified = reclass.reclassified
    stats.scope_bronze_backfilled = reclass.bronze_backfilled
    known = store.shift_matches()
    # 入口清单（1 请求，闸门+预算内；raw 留档审计）。live 主机同站防爬：
    # 须带 r 缓存参数与 live 根 Referer（2026-09-26 实测缺则 200 空体）
    entry_key = f"{now.astimezone(BEIJING):%Y%m%d%H%M}"
    live_root = _live_root(settings)
    try:
        throttle(
            limiter,
            srct.REQUEST_WINDOW,
            sleeper,
            priority_bucket=bucket,
            priority=PRIORITY_LIVE,
        )
        budget.charge(1)
        stats.requests += 1
        response = client.get(
            settings.srct_basid_url,
            params={"r": _CACHE_BUSTER},
            headers={
                "User-Agent": DESKTOP_UA,
                **({"Referer": f"{live_root}/"} if live_root else {}),
            },
            timeout=20.0,
        )
        response.raise_for_status()
        body = response.content
        if not body:
            msg = "_entry: BaSID 响应空体（缺 Referer/r 参数或源端异常）"
            stats.failed["_entry"] = msg
            logger.warning("srct shift {}", msg)
            return stats
    except srct.NightStop as stop:
        stats.stopped = stop.reason
        return stats
    except httpx.HTTPError as exc:
        stats.failed["_entry"] = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("srct shift 入口清单拉取失败（{}）", exc)
        return stats
    store.ingest_raw(
        srct.SRCT_PROVIDER, SHIFT_ENTRY_DATASET, entry_key, body, ext=".js"
    )
    sids = parse_basid(body)
    if not sids and b"Ba_Soccer" not in body:
        # 面级缺账（票 03）：200 有体但清单变量消失（反爬变形候选）。
        # 合法零在售（var Ba_Soccer=""）不算缺账——correctness F2 判据=
        # 变量名在场与否；ponytail: 改版只搅内容不删变量名时本探针失明，
        # 升级路径=discovered 长期 0 与日历先验交叉。
        stats.failed["_entry"] = "BaSID 有响应但无清单变量（0 sid）"
        logger.warning("srct shift BaSID 无清单变量（响应 {} 字节）", len(body))
    stats.discovered = len(sids)
    stats.known = sum(1 for sid in sids if sid in known)
    # 发现面补缺（票 05）：JC 在售等源T 场走 bfdata 编号直连——挂出即自愈
    # 的差集在这里提前到"当日可见"。降级不拖垮主班（补缺失败下轮重试）。
    try:
        gap_sids = _fill_gap_sids(
            store,
            settings,
            client,
            sids,
            known,
            now,
            stats,
            limiter,
            sleeper,
            budget,
            priority_bucket=bucket,
        )
    except srct.NightStop as stop:
        stats.stopped = stop.reason
        return stats
    except (httpx.HTTPError, sqlite3.Error, OSError) as exc:
        stats.failed["gap_fill"] = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("srct shift 发现面补缺降级（{}）", exc)
        gap_sids = []
    seen_sids = set(sids) | set(gap_sids)
    # Ticket 11 Fix D: re-advance unfinished in-scope known SIDs absent from BaSID.js
    # (e.g. bfdata_ut.js gap-filled rows) so they reach @daily/@close/@cid47.
    pending_known_sids: list[str] = []
    for sid, krow in known.items():
        if sid in seen_sids or not krow.get("in_scope"):
            continue
        ko_raw = krow.get("kickoff_utc")
        if not isinstance(ko_raw, str) or not ko_raw:
            continue
        try:
            ko_dt = datetime.fromisoformat(ko_raw)
        except ValueError:
            continue
        if ko_dt.tzinfo is None:
            ko_dt = ko_dt.replace(tzinfo=UTC)
        if ko_dt > now and not store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, sid):
            pending_known_sids.append(sid)
    for sid in [*sids, *gap_sids, *sorted(pending_known_sids)]:
        row = known.get(sid)
        try:
            row = _advance_sid(
                store,
                settings,
                sid,
                row,
                now,
                fetchers,
                stats,
                limiter,
                sleeper,
                budget,
                jitter_rng,
                jitter,
                client=client,
                priority_bucket=bucket,
                listed_sporttery_sids=listed_sporttery_sids,
                listed_pool_sids=listed_pool_sids,
                listed_polymarket_sids=listed_polymarket_sids,
            )
        except srct.NightStop as stop:
            stats.stopped = stop.reason  # 进度已落库，下轮拍键续
            return stats
        if row is not None:
            known[sid] = row
    # 赛前拍相位（票 14）：主班循环后、JC 相位前——拍窗随开球关闭，时间
    # 敏感先于 JC 收口。与主班共用预算/滑窗（同一 limiter 实例，无跨进程
    # 叠加）；预算触顶整班收手留痕；相位级异常只留痕不炸班（红线：拍点
    # 失败不阻塞主链与 JC 相位，拍键幂等下轮自愈）。
    if prematch_candidates:
        # 局部导入（同 jc_shift 惯例）：srct_prematch 带主库依赖
        # （fixtures/mapping），srct_shift 本体保持 corpus-only 可导入
        from goalx_backend.data.ingest import (  # noqa: PLC0415 局部导入=重依赖惰性
            srct_prematch,
        )

        try:
            pre_stats = srct_prematch.run_prematch_beats(
                store,
                settings,
                client,
                prematch_candidates,
                now=now,
                limiter=limiter,
                sleeper=sleeper,
                budget=budget,
                priority_bucket=bucket,
            )
        except (httpx.HTTPError, sqlite3.Error, OSError, EOFError) as exc:
            stats.failed["prematch"] = f"{type(exc).__name__}: {exc}"[:120]
            logger.warning("srct shift 赛前拍相位降级（{}）", exc)
        else:
            # 吸收恒做（触顶路径部分进度也入摘要——correctness F1）；
            # NightStop 不上抛（collect_day 先例），stopped 在此收手整班
            stats.prematch_candidates = pre_stats.candidates
            stats.prematch_beats = pre_stats.beats
            stats.prematch_full_xi = pre_stats.full_xi
            stats.requests += pre_stats.requests
            stats.raw_new += pre_stats.raw_new
            stats.parsed_ok += pre_stats.parsed_ok
            stats.failed.update(pre_stats.failed)
            if pre_stats.stopped is not None:
                stats.stopped = pre_stats.stopped
                return stats
    # JC 官方拍（票 71）：同窗同预算殿后（源T 优先；发现失败只留痕）。
    # 局部导入防环（jc_shift 复用本模块的 BEIJING/slot/lead 决策件）
    from goalx_backend.data.ingest import jc_shift  # noqa: PLC0415 防环局部导入

    try:
        jc_stats = jc_shift.run_jc_beats(
            store,
            settings,
            client,
            now=now,
            sleeper=sleeper,
            budget=budget,
        )
    except srct.NightStop as stop:
        stats.stopped = stop.reason
        return stats
    _absorb_jc(stats, jc_stats)
    return stats


def _absorb_jc(stats: ShiftStats, jc_stats: jc_shift.JcShiftStats) -> None:
    """JC 拍统计并进当期班摘要（键前缀 jc: 区分两层）。"""
    stats.jc_discovered = jc_stats.discovered
    stats.jc_open_beats = jc_stats.open_beats
    stats.jc_daily_beats = jc_stats.daily_beats
    stats.jc_close_beats = jc_stats.close_beats
    stats.jc_finalized = jc_stats.finalized
    stats.requests += jc_stats.requests
    stats.raw_new += jc_stats.raw_new
    stats.failed.update({f"jc:{k}": v for k, v in jc_stats.failed.items()})


def _open_beat(  # noqa: PLR0913 同 _run_beat 接缝集（防封/预算/统计）
    store: CorpusStore,
    sid: str,
    fetch: Callable[[str], bytes],
    stats: ShiftStats,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget,
    priority_bucket: PriorityTokenBucket | None = None,
) -> dict[str, object] | None:
    """开售拍抓取：raw 落 @open 键；解析 payload 返回（bronze 归调方裁）。"""
    throttle(
        limiter,
        srct.REQUEST_WINDOW,
        sleeper,
        priority_bucket=priority_bucket,
        priority=PRIORITY_LIVE,
    )
    budget.charge(1)
    stats.requests += 1
    try:
        page = fetch(sid)
        payload = _parse_fn(srct.ODDS_DATASET)(page)
    except (httpx.HTTPError, srct.SrctContentError) as exc:
        stats.failed[open_key(sid)] = f"{type(exc).__name__}: {exc}"[:120]
        logger.warning("srct shift {} failed ({})", open_key(sid), exc)
        return None
    store.ingest_raw(
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        open_key(sid),
        page,
        ext=_beat_ext(srct.ODDS_DATASET),
    )
    return payload


def _advance_sid(  # noqa: PLR0911, PLR0912, PLR0913, PLR0915, C901 拍决策接缝集随四类拍累加
    store: CorpusStore,
    settings: Settings,
    sid: str,
    row: dict[str, object] | None,
    now: datetime,
    fetchers: dict[str, Callable[[str], bytes]],
    stats: ShiftStats,
    limiter: SlidingWindowLimiter,
    sleeper: Callable[[float], None],
    budget: srct.NightBudget,
    jitter_rng: random.Random,
    jitter: tuple[float, float] | None,
    client: httpx.Client | None = None,
    priority_bucket: PriorityTokenBucket | None = None,
    listed_sporttery_sids: frozenset[str] = frozenset(),
    listed_pool_sids: frozenset[str] = frozenset(),
    listed_polymarket_sids: frozenset[str] = frozenset(),
) -> dict[str, object] | None:
    """一个 sid 的拍决策（开售/每日/临场；返回刷新后的建档行）。"""
    # 夜班已收口（裸 sid raw 在）→ 全生命周期完结，无需任何拍
    if store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, sid):
        stats.final_collected += 1
        return row
    if row is not None and row.get("kickoff_utc") is None:
        return row  # 已建档但 MatchTime 不可解：无拍可调度（missing_kickoff 已留痕）
    if row is None:
        # 开售拍：建档（联赛/开球/scope 首见即定）；@open 已拍但建档缺 → 本地回补。
        # raw 一律落（拍键去重+审计），**bronze 只进 CorpusScope 场**——非 scope
        # 场轨迹不进语料 silver 面（罗丙/友谊赛等非 JC 联赛混在在售清单里）
        if store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, open_key(sid)):
            page = store.read_raw(
                srct.SRCT_PROVIDER,
                srct.ODDS_DATASET,
                open_key(sid),
                ext=_beat_ext(srct.ODDS_DATASET),
            )
            try:
                payload = _parse_fn(srct.ODDS_DATASET)(page)
            except srct.SrctContentError:
                return row  # 解析器升版不兼容：留待下轮重拍（键在但行废）
            new_raw = False
        else:
            payload = _open_beat(
                store,
                sid,
                fetchers[srct.ODDS_DATASET],
                stats,
                limiter,
                sleeper,
                budget,
                priority_bucket=priority_bucket,
            )
            if jitter is not None:
                sleeper(jitter_rng.uniform(*jitter))
            new_raw = payload is not None
        if payload is None:
            return row
        kickoff = parse_match_time(
            cast("dict[str, object]", payload.get("meta") or {}).get("match_time")
        )
        if kickoff is None:
            stats.missing_kickoff += 1
        meta_league = str(
            cast("dict[str, object]", payload.get("meta") or {}).get("league") or ""
        )
        capture_reason = classify_capture_reason(
            meta_league,
            is_listed_sporttery=sid in listed_sporttery_sids,
            is_listed_pool=sid in listed_pool_sids,
            is_listed_polymarket=sid in listed_polymarket_sids,
        )
        _upsert_match(
            store, sid, payload, kickoff=kickoff, capture_reason=capture_reason
        )
        stats.open_beats += 1
        # 点读（留案票 01④）：每新 sid 全表重读 3k+ 行随班线性涨
        row = store.shift_match(sid) or {"sid": sid}
        if kickoff is None or not row.get("in_scope"):
            if row.get("league"):
                stats.out_scope += 1
            if new_raw:
                # 非 scope 场 @open raw 已作拍键落盘（去重+审计），bronze 不进
                stats.raw_new += 1
            return row
        if new_raw:
            stats.raw_new += 1
            _append_beat_bronze(  # 新抓：抓取时刻=现在
                store,
                sid,
                srct.ODDS_DATASET,
                open_key(sid),
                payload,
                stats,
                fetched_at=srct.utc_now_iso(),
            )
    if not row.get("in_scope"):
        return row  # 非 CorpusScope：开售拍后不再拍（语料面范围裁定）
    # 票 03 C8：@open 夹缝崩溃窗补判（建档行有无统一在此）——先于开球线，
    # 越线/被推迟场再无后续拍可救
    _repair_open_bronze(store, sid, stats)
    kickoff = datetime.fromisoformat(str(row["kickoff_utc"]))
    if kickoff <= now:
        return row  # 已开球：收口归夜班，当期班生命周期完
    lead = closing_lead(kickoff)
    if kickoff - now <= lead:
        # 临场拍：三端点全拍（陈盘/早锁信号源）；一键一数据集
        asian_payload: Mapping[str, object] | None = None
        for dataset in (
            srct.ODDS_DATASET,
            srct.ASIANODDS_DATASET,
            srct.OVERDOWN_DATASET,
        ):
            key = close_key(sid, dataset)
            if store.has(srct.SRCT_PROVIDER, dataset, key):
                continue
            beat_payload = _run_beat(
                store,
                sid,
                dataset,
                key,
                fetchers[dataset],
                stats,
                limiter,
                sleeper,
                budget,
                priority_bucket=priority_bucket,
            )
            if beat_payload is not None:
                stats.close_beats += 1
                row = _bump_beats(store, row, 1)
                if dataset == srct.ASIANODDS_DATASET:
                    asian_payload = beat_payload
            if jitter is not None:
                sleeper(jitter_rng.uniform(*jitter))
        if client is not None and settings.srct_sharp_ah_detail_url:
            if asian_payload is None:
                ah_close_key = close_key(sid, srct.ASIANODDS_DATASET)
                if store.has(srct.SRCT_PROVIDER, srct.ASIANODDS_DATASET, ah_close_key):
                    try:
                        cached_ah = store.read_raw(
                            srct.SRCT_PROVIDER,
                            srct.ASIANODDS_DATASET,
                            ah_close_key,
                            ext=_beat_ext(srct.ASIANODDS_DATASET),
                        )
                        asian_payload = _parse_fn(srct.ASIANODDS_DATASET)(cached_ah)
                    except (OSError, EOFError, srct.SrctContentError):
                        asian_payload = None
            open_cids = _extract_open_cids(asian_payload)
            if open_cids is not None:
                collect_sharp_ah_detail(
                    store,
                    settings,
                    client,
                    sid,
                    open_cids=open_cids,
                    stats=stats,
                    limiter=limiter,
                    sleeper=sleeper,
                    budget=budget,
                    priority_bucket=priority_bucket,
                )
        return row
    # 每日两拍：当日槽位内一拍 1x2d（中程轨迹；临场窗内不重复）
    slot = slot_for_hour(now.astimezone(BEIJING).hour)
    if slot is not None:
        key = daily_key(sid, now.astimezone(BEIJING).date().isoformat(), slot)
        if not store.has(srct.SRCT_PROVIDER, srct.ODDS_DATASET, key):
            if (
                _run_beat(
                    store,
                    sid,
                    srct.ODDS_DATASET,
                    key,
                    fetchers[srct.ODDS_DATASET],
                    stats,
                    limiter,
                    sleeper,
                    budget,
                    priority_bucket=priority_bucket,
                )
                is not None
            ):
                stats.daily_beats += 1
                row = _bump_beats(store, row, 1)
            if jitter is not None:
                sleeper(jitter_rng.uniform(*jitter))
    return row


def stats_dict(stats: ShiftStats) -> dict[str, object]:
    """统计 → 可 JSON 化 dict（flow 返回值/日志口径）。"""
    return asdict(stats)


FASTLANE_REQUEST_CAP = 90


def run_pre_salestop_fastlane(  # noqa: PLR0913 接缝参数与 run_shift 同形
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client | None,
    decision_conn: sqlite3.Connection,
    *,
    request_cap: int = FASTLANE_REQUEST_CAP,
    now_fn: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    jitter: tuple[float, float] | None = srct.JITTER_RANGE,
    rng: random.Random | None = None,
    rate_limiter: SlidingWindowLimiter | None = None,
    priority_bucket: PriorityTokenBucket | None = None,
    client_factory: Callable[[], httpx.Client] | None = None,
    budget: srct.NightBudget | None = None,
    receipt_clock: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """
    Pre-SaleStop 60-minute fast-lane micro-batch refresh (``*/5`` cron).

    Filters strictly inside SQLite first; returns immediately with 0 HTTP
    requests when no confirmed ``on_sale`` fixture is within 60 minutes of
    effective ``SaleStop`` and stale by ``>= 4`` minutes. When non-empty,
    pulls sharp ``1X2`` and ``AH/OU`` decision pages append-only through the
    shared process-wide ``srct_priority_bucket()`` at ``PRIORITY_LIVE``.
    """
    now = (now_fn() if now_fn is not None else datetime.now(UTC)).astimezone(UTC)
    plans = decision_supply.fastlane_candidates(decision_conn, now)
    if not plans:
        return {
            "run_at": now.isoformat(timespec="seconds"),
            "candidates": 0,
            "requests": 0,
            "raw_new": 0,
            "decisions": {},
            "stopped": None,
        }
    if client is None and client_factory is None:
        raise ValueError("HTTP client required when fast-lane has candidates")
    effective_budget = (
        budget if budget is not None else srct.NightBudget(request_cap=request_cap)
    )
    limiter = rate_limiter if rate_limiter is not None else default_limiter()
    bucket = priority_bucket if priority_bucket is not None else srct_priority_bucket()
    clock = (
        receipt_clock
        if receipt_clock is not None
        else (now_fn or (lambda: datetime.now(UTC)))
    )
    owned_client = client_factory() if client is None and client_factory else None
    run_client = client if client is not None else owned_client
    if run_client is None:
        raise ValueError("HTTP client required when fast-lane has candidates")
    try:
        fetchers = _beat_fetchers(run_client, settings)
        collector = srct_decision.Collector(
            decision_conn,
            store,
            fetchers,
            limiter,
            bucket,
            effective_budget,
            sleeper,
            clock,
            parse_match_time,
            jitter=jitter,
            rng=rng,
        )
        decisions = collector.run(plans, ignore_published=True)
    finally:
        if owned_client is not None:
            owned_client.close()
    stopped = (
        "circuit"
        if effective_budget.failure_streak >= effective_budget.failure_streak_cap
        else None
    )
    return {
        "run_at": now.isoformat(timespec="seconds"),
        "candidates": len(plans),
        "requests": collector.attempts,
        "raw_new": collector.raw_new,
        "decisions": decisions,
        "stopped": stopped,
    }
