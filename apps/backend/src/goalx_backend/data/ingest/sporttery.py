"""
sporttery 竞彩采集（票 19；票 35 补观测证据）：getMatchCalculatorV1.qry 产品化。

网络层只做一件薄事（带 Referer 的 GET）；解析与入库是纯函数/纯存储，
便于离线测试。

时间语义（票 35，随快照落库）：
- captured_at = source_updated_at = 各市场块自报的 updateDate/updateTime
  （源调盘时间，CST→UTC）；
- observed_at = 本机收到 HTTP 响应的时间（由调用方传入，测试用固定时钟）；
- 旧数据只有 captured_at，按本源解释为源调盘时间；当时是否已知
  observed_at 不可证明，不倒填。

销售状态（票 35，had 部分被票 38 细化，见下节）：
- 仅明确的 sellStatus=1 证明当拍在售。缺字段、未知值均记 unknown。
- 原票 35 口径：had 块 single 优先，缺失时比赛级 bettingSingle=0 →
  无单关（False），否则未知（None）。

had 单固（票 38）：市场块实测恒缺 single 字段（票 wb-04 实证），同
ttg/crs 接入 matchInfo 的 poolList 各池 single（1/0）——解析与入库机制
与进球类同构；裁决差异一处：poolList 池级与市场块字段冲突时以 poolList
为准（票 38 人裁决项，实证市场块恒缺、冲突为未观测理论分支），故 had
链为 poolList 池级 → 市场块 single（防御保留）→ 比赛级否决。had_quote
判定语义不动（票 35 口径），本模块只修正 sale_statuses 数据口径。

进球类单固（票 wb-04）：ttg/crs 市场块实测恒缺 single 字段，单固资格取
matchInfo 的 poolList 各池 single（1/0，实测为唯一可靠来源）；poolList 也
缺失时同 had 的比赛级否决规则。
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from datetime import date as d_date
from datetime import time as dtime
from pathlib import Path
from typing import Any

import httpx

from goalx_backend.config import Settings
from goalx_backend.data import (
    decision_supply,
    jc_calculator,
    mapping,
    observations,
    price_ledger,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.ingest.shell import SPORTTERY_CALC_UA
from goalx_backend.data.jc_calculator import (
    CST,
    LEAGUE_MAP,
    PARSE_VERSION,
    POOL_CODES,
    ParsedMatch,
    parse_matches,
)
from goalx_backend.db import atomic, table_sql, trigger_sqls, utc_now_iso
from goalx_backend.markets import (
    NON_HAD_POOL_MARKETS,
)
from goalx_backend.models import (
    MatchCodeInput,
    ObservationInput,
    ObservationPurpose,
    QuoteConfirmationInput,
    SaleStatusInput,
    SnapshotInput,
    Tier,
)


@dataclass
class FetchedCalculator:
    """一次计算器响应：解析后的 payload 与原始字节（证据用）。"""

    payload: dict[str, Any]
    raw: bytes


@dataclass
class IngestStats:
    """一次采集入库的统计。"""

    matches: int = 0
    snapshots: int = 0
    duplicate_snapshots: int = 0
    observation_id: int | None = None
    # 缺账（票 03，防整面静默空）：场次零玩法块 / 玩法块全场缺席
    no_market_matches: int = 0
    empty_markets: list[str] = field(default_factory=list)
    # 同拍确认关联：本次新追加的 (观测, 场) 行数（qdr3 票 03 C4）
    confirmations: int = 0


@dataclass
class ReprocessStats:
    """一次证据重解析重放的统计（票 38）。"""

    observations: int = 0  # 库中 sporttery 观测行总数
    reparsed: int = 0  # 成功重解析重放的观测数
    skipped_no_raw: int = 0  # raw_ref 为空（只记了哈希）无法重解析的观测数
    matches: int = 0
    snapshots: int = 0
    duplicate_snapshots: int = 0
    confirmations: int = 0  # 新追加的同拍确认关联行数


# 采集用例沿用的解析名字（重导出；本模块自身不再直接用到这两个）
SELL_STATUS_MAP = jc_calculator.SELL_STATUS_MAP
MarketQuote = jc_calculator.MarketQuote


def fetch_calculator(settings: Settings, client: httpx.Client) -> FetchedCalculator:
    """拉取全部 5 玩法的竞彩计算器数据（须 Referer 头，票 01 实测）。"""
    response = client.get(
        settings.sporttery_calculator_url,
        params={"poolCode": ",".join(POOL_CODES), "channel": "c"},
        headers={
            "Referer": settings.sporttery_referer,
            "User-Agent": SPORTTERY_CALC_UA,
            "Accept": "application/json",
        },
        timeout=25.0,
    )
    response.raise_for_status()
    payload: dict[str, Any] = response.json()
    if payload.get("errorCode") not in (0, "0"):
        raise ValueError(f"sporttery errorCode: {payload.get('errorCode')}")
    return FetchedCalculator(payload=payload, raw=response.content)


def fetch_calculator_payload(
    settings: Settings, client: httpx.Client
) -> dict[str, Any]:
    """兼容入口：只要 payload（测试/诊断用）。"""
    return fetch_calculator(settings, client).payload


def _resolve_fixture(
    conn: sqlite3.Connection,
    match: ParsedMatch,
    competition_id: int,
    home: int,
    away: int,
) -> int:
    """定位 fixture：source_match_id 优先，其次同对阵 ±12h 归并，否则 upsert。"""
    existing = fx_store.find_fixture_by_source_match(
        conn, "jingcai", match.source_match_id
    )
    if existing is not None:
        fixture_id = int(existing["id"])
        if str(existing["kickoff_utc"]) != match.kickoff_utc:
            fx_store.update_fixture_kickoff(conn, fixture_id, match.kickoff_utc)
        return fixture_id
    compat = fx_store.find_compatible_fixture_for_teams(
        conn, home, away, match.kickoff_utc, tolerance_hours=12.0
    )
    if compat is not None:
        fixture_id = int(compat["id"])
        if str(compat["kickoff_utc"]) != match.kickoff_utc:
            fx_store.update_fixture_kickoff(conn, fixture_id, match.kickoff_utc)
        return fixture_id
    return fx_store.upsert_fixture(conn, competition_id, match.kickoff_utc, home, away)


def _append_sale_status_once(conn: sqlite3.Connection, status: SaleStatusInput) -> bool:
    """
    幂等追加销售状态行（票 38）。

    证据身份（observation_id）相同的重复行跳过——同一证据重解析可安全
    重跑；返回是否真的追加了。
    """
    if status.observation_id is not None and fx_store.sale_status_row_exists(
        conn, status
    ):
        return False
    fx_store.append_sale_status(conn, status)
    return True


def _account_empty_faces(matches: list[ParsedMatch], stats: IngestStats) -> None:
    """
    票 03 缺账：玩法块缺席/无有效报价的静默缩面留痕。

    场级（零玩法块的场次）与面级（全 payload 缺席的玩法）都计数。
    """
    for match in matches:
        if not match.markets:
            stats.no_market_matches += 1
    if matches:
        present = {quote.market_code for m in matches for quote in m.markets}
        stats.empty_markets = [code for code in POOL_CODES if code not in present]


def _store_parlay_formulas(
    conn: sqlite3.Connection,
    observation_id: int | None,
    parlay_formulas: Mapping[str, frozenset[str]] | None,
) -> str | None:
    """落内容寻址过关公式表并返回摘要（缺证据或空表返回 None）。"""
    if observation_id is None or not parlay_formulas:
        return None
    formulas_sha = jc_calculator.parlay_formulas_digest(parlay_formulas)
    fx_store.record_parlay_formulas(conn, formulas_sha, parlay_formulas, observation_id)
    return formulas_sha


def _store_match_snapshots(
    conn: sqlite3.Connection,
    match: ParsedMatch,
    fixture: int,
    observed: str,
    observation_id: int | None,
    stats: IngestStats,
) -> None:
    """落一场次的全部玩法赔率快照并同步报价账本。"""
    for quote in match.markets:
        for selection, odds in quote.prices.items():
            meta = {"goal_line": quote.goal_line} if quote.goal_line else None
            snap = SnapshotInput(
                fixture_id=fixture,
                market_code=quote.market_code,
                selection_code=selection,
                source="sporttery",
                odds=odds,
                captured_at=quote.captured_at,
                observed_at=observed,
                source_updated_at=quote.captured_at,
                observation_id=observation_id,
                meta=meta,
            )
            snapshot_id = fx_store.insert_odds_snapshot(conn, snap)
            if snapshot_id is None:
                stats.duplicate_snapshots += 1
                continue
            stats.snapshots += 1
            # 同步报价账本（measure-07，A 线仪器）：had 新观测同刻
            # 配对参考锚；参考缺 NULL 留日终 sweep 回填
            if quote.market_code == "had":
                price_ledger.record_jc_observation(conn, snap, snapshot_id=snapshot_id)


def _store_market_statuses(
    conn: sqlite3.Connection,
    match: ParsedMatch,
    fixture: int,
    observed: str,
    observation_id: int | None,
) -> None:
    """落一场次的玩法级销售态与 had 确认关联。"""
    for quote in match.markets:
        if quote.market_code == "had":
            _append_sale_status_once(
                conn,
                SaleStatusInput(
                    fixture_id=fixture,
                    market_code="had",
                    sale_state=match.sale_state,
                    single_eligible=match.had_single_eligible(),
                    observed_at=observed,
                    observation_id=observation_id,
                ),
            )
            if observation_id is not None:
                fx_store.record_had_confirmation(
                    conn, fixture, observed, observation_id
                )
        elif quote.market_code in NON_HAD_POOL_MARKETS:
            _append_sale_status_once(
                conn,
                SaleStatusInput(
                    fixture_id=fixture,
                    market_code=quote.market_code,
                    sale_state=match.sale_state,
                    single_eligible=match.pool_single_eligible(quote.market_code),
                    observed_at=observed,
                    observation_id=observation_id,
                ),
            )


def store_matches(
    conn: sqlite3.Connection,
    matches: list[ParsedMatch],
    *,
    observed_at: str | None = None,
    observation_id: int | None = None,
    parlay_formulas: Mapping[str, frozenset[str]] | None = None,
) -> IngestStats:
    """
    把解析结果幂等入库（fixtures/match_codes/odds_snapshots/sale_statuses）。

    带证据身份（``observation_id``）时每次成功观测另落**同拍确认关联**
    （qdr3 票 03 C4）：该观测对各场看到的价块价钟、销售态与玩法级开关。
    快照表对相同源价自然键去重——同价重采的第二拍在盘上没有自己的快照行；
    确认关联让这一拍仍能由 observation_id 连出同拍完整价，不必回原文重放。
    历史存量不回填（重解析 ``reprocess_observations`` 是例外：它按旧观测行重放
    同一份入库逻辑，会补上）。
    """
    stats = IngestStats(observation_id=observation_id)
    _account_empty_faces(matches, stats)
    observed = observed_at or utc_now_iso()
    formulas_sha = _store_parlay_formulas(conn, observation_id, parlay_formulas)
    for match in matches:
        sport_key, tier = LEAGUE_MAP.get(match.league, (None, Tier.TIER2))
        competition = fx_store.upsert_competition(
            conn, match.league, tier=tier, odds_api_sport_key=sport_key
        )
        home = fx_store.upsert_team(conn, match.home_team)
        away = fx_store.upsert_team(conn, match.away_team)
        fixture = _resolve_fixture(conn, match, competition, home, away)
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fixture,
                kind="jingcai",
                business_date=match.business_date,
                code=match.code,
                source_match_id=match.source_match_id,
                is_single=match.is_single,
            ),
        )
        _append_sale_status_once(
            conn,
            SaleStatusInput(
                fixture_id=fixture,
                market_code=None,
                sale_state=match.sale_state,
                observed_at=observed,
                observation_id=observation_id,
            ),
        )
        if observation_id is not None:
            stats.confirmations += _record_confirmation(
                conn, match, fixture, observation_id, formulas_sha
            )
        _store_market_statuses(conn, match, fixture, observed, observation_id)
        stats.matches += 1
        _store_match_snapshots(conn, match, fixture, observed, observation_id, stats)
    conn.commit()
    return stats


def _record_confirmation(
    conn: sqlite3.Connection,
    match: ParsedMatch,
    fixture: int,
    observation_id: int,
    formulas_sha256: str | None,
) -> bool:
    """一次观测对一个场次的同拍确认关联（见 :func:`store_matches`）。"""
    return fx_store.record_quote_confirmation(
        conn,
        QuoteConfirmationInput(
            observation_id=observation_id,
            fixture_id=fixture,
            match_id=match.source_match_id,
            business_date=match.business_date,
            sale_state=match.sale_state,
            blocks={quote.market_code: quote.captured_at for quote in match.markets},
            switches={
                code: {"all_up": sw.all_up, "single": sw.single, "status": sw.status}
                for code, sw in match.pool_switches.items()
            }
            or None,
            formulas_sha256=formulas_sha256,
        ),
    )


def _capture_pipeline(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    raw_root: Path | None,
    now: datetime | None,
) -> tuple[IngestStats, list[ParsedMatch], int]:
    """Fetch → 原始证据 → 观测行 → 解析入库（capture_jingcai/探测共用）。"""
    fetched = fetch_calculator(settings, client)
    # observed_at = 收到响应的时间（审计批B #1）：戳取在 fetch 返回之后，
    # 预盖章会让 25s 超时窗内的网络耗时从观测时序里消失
    observed = (now or datetime.now(UTC)).astimezone(UTC).isoformat()
    matches = parse_matches(fetched.payload)
    parlay_formulas = jc_calculator.parse_parlay_formulas(fetched.payload)
    sha, raw_ref = (
        observations.save_raw(raw_root, "sporttery", fetched.raw)
        if raw_root
        else (observations.sha256_hex(fetched.raw), None)
    )
    observation_id = fx_store.record_quote_observation(
        conn,
        ObservationInput(
            source="sporttery",
            purpose=ObservationPurpose.LIVE,
            observed_at=observed,
            endpoint="getMatchCalculatorV1.qry",
            parse_version=PARSE_VERSION,
            raw_sha256=sha,
            raw_ref=raw_ref,
            summary=f"matches={len(matches)}",
        ),
    )
    stats = store_matches(
        conn,
        matches,
        observed_at=observed,
        observation_id=observation_id,
        parlay_formulas=parlay_formulas,
    )
    if raw_ref is not None:
        decision_supply.acknowledge_menu(
            conn, observation_id, matches, lambda: now or datetime.now(UTC)
        )
    return stats, matches, observation_id


def capture_jingcai(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    raw_root: Path | None = None,
    now: datetime | None = None,
) -> IngestStats:
    """
    采集入口（票 35 证据链）：fetch → 原始证据 → 观测行 → 解析入库。

    observed_at 用本机收到响应的时间（测试传固定时钟）；原始响应 gzip
    落盘（raw_root 可空=只记哈希）。
    """
    stats, _matches, _obs_id = _capture_pipeline(
        conn, settings, client, raw_root=raw_root, now=now
    )
    return stats


# 停售探测两形态（票 47 设计修正）：晚间场临场停售（开球前几十分钟）与
# 凌晨场前夜墙钟停售（北京 ~22-24 点统一停售，距开球 3-12h+）。
_PROBE_SOON_MINUTES = 180  # 开球前 3h 内恒探测
_PROBE_EVENING_HOUR = 19  # 北京 ≥19 点起，探测次日内（凌晨场）停售迁移
_PROBE_HORIZON_MINUTES = 16 * 60  # 粗筛上限（北京 19 点覆盖到次日上午开球）

# 开售锚轮询带（ingest-orchestration 票 04）：起点由属主的缺省开售界
# 推导（前移 30min 防早开），终点让位 12:30 可购窗拍（调度耦合字面量）。
# 带内零候选也拍——开售翻转即锚，精度=拍距 5 分钟，盲带收窄至拍距。
# ponytail: 唤醒风暴下积压拍并发全落带内时请求 burst 至积压拍数（锚由
# MIN(observed_at) 吸收正确性无损）；锁败率实测超阈值再加跨拍互斥。
_SALE_OPEN_POLL_START = (
    datetime.combine(d_date.min, fx_store.SALE_WINDOW_DEFAULT_OPEN)
    - timedelta(minutes=30)
).time()
_SALE_OPEN_POLL_END = dtime(12, 30)
_DAYTIME_CONFIRM_START_MIN = 11 * 60 + 30
_DAYTIME_CONFIRM_END_MIN = 22 * 60 + 5
_DAYTIME_CONFIRM_MAX_AGE_SECONDS = 240.0
_DAYTIME_CONFIRM_HORIZON_HOURS = 72


def is_official_poll_due(moment: datetime) -> bool:
    """True when ``moment`` falls in a pre/post official decision poll band."""
    return decision_supply.due_official(moment)


def _daytime_confirmation_due(
    conn: sqlite3.Connection,
    moment: datetime,
) -> bool:
    """Keep official menu receipts & HAD confirmations <300s during daytime sales."""
    cst = moment.astimezone(CST)
    hm = cst.hour * 60 + cst.minute
    if not (_DAYTIME_CONFIRM_START_MIN <= hm <= _DAYTIME_CONFIRM_END_MIN):
        return False
    now_iso = moment.isoformat(timespec="seconds")
    end_iso = (moment + timedelta(hours=_DAYTIME_CONFIRM_HORIZON_HOURS)).isoformat(
        timespec="seconds"
    )
    board_ids = [
        int(row["id"]) for row in fx_store.fixtures_in_window(conn, now_iso, end_iso)
    ]
    linked = mapping.joined_fixture_ids(conn, board_ids) if board_ids else set()
    if not linked:
        return False
    active_rows = fx_store.sale_stop_probe_candidates(
        conn, now_iso, end_iso, linked_fixture_ids=linked
    )
    if not any(str(r["latest_state"]) == "on_sale" for r in active_rows):
        return False
    latest_obs = fx_store.latest_sporttery_observation_time(conn)
    if latest_obs is None:
        return True
    try:
        last_dt = datetime.fromisoformat(latest_obs.replace("Z", "+00:00"))
    except ValueError:
        return True
    last_utc = (
        last_dt.replace(tzinfo=UTC)
        if last_dt.tzinfo is None
        else last_dt.astimezone(UTC)
    )
    return (moment - last_utc).total_seconds() >= _DAYTIME_CONFIRM_MAX_AGE_SECONDS


def _sale_open_poll_due(conn: sqlite3.Connection, moment: datetime) -> bool:
    """开售锚轮询到期：带内且当日尚无 on_sale 锚（有锚即停，幂等省请求）。"""
    wall = moment.astimezone(CST).time()
    if not (_SALE_OPEN_POLL_START <= wall < _SALE_OPEN_POLL_END):
        return False
    return (
        fx_store.sale_window_anchor(
            conn, fx_store.beijing_day(moment.isoformat(timespec="seconds"))
        )
        is None
    )


@dataclass
class SaleStopProbe:
    """一次停售探测的结果（票 47 决策锚触发器）。"""

    candidates: int = 0
    stopped: list[sqlite3.Row] = field(default_factory=list)  # 本轮检出停售的候选行
    observation_id: int | None = None
    captured: IngestStats | None = None


def probe_sale_stops(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    raw_root: Path | None = None,
    now: datetime | None = None,
) -> SaleStopProbe:
    """
    停售加密探测（票 47 双锚之决策锚）+ 开售锚轮询（票 04）。

    候选 = 广义已链（odds_api 链 ∪ 源T 链，feed-cutover 票 01 切源T
    触发面——原 odds_api 单一谓词 9-25 停采后结构性零候选，停售加密
    与迁移检测自 10-16 起死透）、未 stopped、「开球 ≤3h 或 北京 ≥19 点
    的 16h 内场次」。未链场不进候选（防误判停售）。

    无候选零请求（探测载体不空耗）；有候选走全链路采集（证据/快照/销售
    状态幂等吸收），随后判定停售迁移：**从在售列表消失**（本函数补显式
    stopped 行——端点只列在售场次，消失即停售；不补行则迁移时刻不可
    重建）。票 09 语义修正后 sellStatus=1=在售（非停售），显式值不再
    构成停售证据，消失是唯一停售信号；已落 stopped（本函数前轮写入）
    的候选行确认为已检出。返回检出停售的候选行。

    票 04 开售锚轮询：零候选但处于北京 [11:00,12:30) 开售带且当日尚无
    on_sale 锚时也拍一次——开售翻转即锚（5 分钟精度），当日盲带收窄至拍距；
    有锚即停（翻转前每 5 分钟 1 请求，正常日 ≈6-7 请求）。
    """
    moment = now or datetime.now(UTC)
    now_iso = moment.isoformat(timespec="seconds")
    horizon = (moment + timedelta(minutes=_PROBE_HORIZON_MINUTES)).isoformat(
        timespec="seconds"
    )
    window_ids = [
        int(row["id"]) for row in fx_store.fixtures_in_window(conn, now_iso, horizon)
    ]
    linked_ids = mapping.joined_fixture_ids(conn, window_ids)
    rows = fx_store.sale_stop_probe_candidates(
        conn, now_iso, horizon, linked_fixture_ids=linked_ids
    )
    soon = timedelta(minutes=_PROBE_SOON_MINUTES)
    candidates = [
        row
        for row in rows
        if str(row["latest_state"]) != "stopped"
        and (
            datetime.fromisoformat(str(row["kickoff_utc"])) - moment <= soon
            or moment.astimezone(CST).hour >= _PROBE_EVENING_HOUR
        )
    ]
    probe = SaleStopProbe(candidates=len(candidates))
    if (
        not candidates
        and not _sale_open_poll_due(conn, moment)
        and not (window_ids and decision_supply.due_official(moment))
        and not _daytime_confirmation_due(conn, moment)
    ):
        return probe
    stats, matches, observation_id = _capture_pipeline(
        conn, settings, client, raw_root=raw_root, now=now
    )
    probe.captured = stats
    probe.observation_id = observation_id
    listed = {m.source_match_id for m in matches}
    code_by_fixture = {
        int(code_row["fixture_id"]): str(code_row["source_match_id"])
        for code_row in conn.execute(
            """
            SELECT fixture_id, source_match_id FROM match_codes
            WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
            """
        ).fetchall()
    }
    for row in candidates:
        fixture_id = int(row["id"])
        latest = conn.execute(
            """
            SELECT sale_state FROM sale_statuses WHERE fixture_id = ?
            ORDER BY observed_at DESC, id DESC LIMIT 1
            """,
            (fixture_id,),
        ).fetchone()
        if latest is not None and str(latest["sale_state"]) == "stopped":
            probe.stopped.append(row)  # 前轮探测已落的显式停售行（确认检出）
            continue
        source_match_id = code_by_fixture.get(fixture_id)
        if (
            source_match_id is not None
            and source_match_id not in listed
            # 消失判停售仅对确证 on_sale 的场次：unknown（从未观测在售，
            # 如手工 join）可能只是不在当期列表，不冒充迁移时刻
            and str(row["latest_state"]) == "on_sale"
            and latest is not None
            and str(latest["sale_state"]) == "on_sale"
        ):
            # 从在售列表消失 = 停售；补显式行保迁移时刻（append-only）。
            # shortcut: 并发积压拍(唤醒风暴)可双落 stopped 行(不同 observation
            # 证据), as-of 消费端读态不受影响;需严格一次时再上 BEGIN IMMEDIATE 重检

            _append_sale_status_once(
                conn,
                SaleStatusInput(
                    fixture_id=fixture_id,
                    market_code=None,
                    sale_state="stopped",
                    observed_at=now_iso,
                    observation_id=observation_id,
                ),
            )
            conn.commit()
            probe.stopped.append(row)
    return probe


def reprocess_observations(conn: sqlite3.Connection, raw_root: Path) -> ReprocessStats:
    """
    重解析全部 sporttery 原始证据并重放入库（票 38 存量单固修正）。

    计算器端点只返回在售场次，误记历史无法靠重拉修复；票 35 的原始
    证据存档（gzip + 哈希）可离线重解析。对每个观测行：校验 sha256 →
    以当前解析版本重放 ``store_matches``（快照 INSERT OR IGNORE、销售
    状态行按证据身份判重，可重复执行）。

    时间语义：重放行的 observed_at/observation_id 沿用原观测——修正内容
    在原证据时间线上即已可知（当时误解析），不倒填也不推迟；旧行保留
    （append-only 证据设计），同 observed_at 下 as-of 判定取新行（id 大）。
    哈希不符视为证据损坏，立即失败（fail-closed，不产生部分修正）。
    """
    stats = ReprocessStats()
    rows = conn.execute(
        "SELECT * FROM quote_observations WHERE source = 'sporttery' ORDER BY id"
    ).fetchall()
    stats.observations = len(rows)
    for row in rows:
        raw_ref = row["raw_ref"]
        if raw_ref is None:
            stats.skipped_no_raw += 1
            continue
        raw = observations.read_raw(raw_root, str(raw_ref))
        if observations.sha256_hex(raw) != str(row["raw_sha256"]):
            raise ValueError(f"raw evidence hash mismatch for observation {row['id']}")
        payload = json.loads(raw)
        replayed = store_matches(
            conn,
            parse_matches(payload),
            observed_at=str(row["observed_at"]),
            observation_id=int(row["id"]),
            parlay_formulas=jc_calculator.parse_parlay_formulas(payload),
        )
        stats.reparsed += 1
        stats.matches += replayed.matches
        stats.snapshots += replayed.snapshots
        stats.duplicate_snapshots += replayed.duplicate_snapshots
        stats.confirmations += replayed.confirmations
    conn.commit()
    return stats


@dataclass
class SaleStatusRepairReport:
    """票 09 历史销售态语义修正的一次审计（dry-run 与 apply 同构）。"""

    observations: int = 0
    payloads_read: int = 0
    payloads_missing: int = 0
    sale_statuses_inspected: int = 0
    sale_statuses_fixes: int = 0
    ledger_inspected: int = 0
    ledger_fixes: int = 0
    unresolved_rows: int = 0  # 扫到但无 match_codes 链/payload 无该场的行（不动）
    sale_statuses_unlinked: int = 0  # observation_id NULL 的行（扫描不可达，F3）
    ledger_unlinked: int = 0  # 快照无 observation_id 链的账本行（同上）
    by_transition: dict[str, int] = field(default_factory=dict)
    applied: bool = False


# 修正涉及的两条 append-only 防线（apply 时摘除→改→按 sqlite_master 原文重建）
_REPAIR_TRIGGERS = ("sale_statuses_no_update", "trg_price_ledger_no_struct_update")


def _corrected_states_by_observation(payload: dict[str, Any]) -> dict[str, str]:
    """Payload → {matchId: 修正后销售态}（现行 SELL_STATUS_MAP 语义）。"""
    return {m.source_match_id: m.sale_state for m in parse_matches(payload)}


def _inspect_repair_rows(
    rows: list[sqlite3.Row],
    *,
    corrected_by_mid: dict[str, str],
    fixture2match: dict[int, str],
    out: list[tuple[int, str]],
    report: SaleStatusRepairReport,
) -> tuple[int, int]:
    """逐行对账：返回 (检视数, 修正数)；无证据行计入 unresolved 不动。"""
    inspected = changed = 0
    for row in rows:
        inspected += 1
        mid = fixture2match.get(int(row["fixture_id"]))
        corrected = corrected_by_mid.get(mid) if mid is not None else None
        if corrected is None:
            report.unresolved_rows += 1
            continue
        if corrected != str(row["sale_state"]):
            out.append((int(row["id"]), corrected))
            key = f"{row['table_name']}:{row['sale_state']}→{corrected}"
            report.by_transition[key] = report.by_transition.get(key, 0) + 1
            changed += 1
    return inspected, changed


def repair_sale_status_semantics(
    conn: sqlite3.Connection, *, raw_root: Path, apply: bool = False
) -> SaleStatusRepairReport:
    """
    历史销售态语义一次性修正（票 09；dry-run 默认，apply 才动库）。

    旧映射 {"0":on_sale,"1":stopped} 把在售记成停售、未开售记成
    unknown——本函数按 raw 证据（quote_observations → 计算器 payload，
    用修正后的 SELL_STATUS_MAP 重解析）重算每个观测关联的
    sale_statuses 行与 price_deviation_ledger 行（经 odds_snapshots.
    observation_id 链），不一致才改；探针写的"消失即停售"行天然跳过
    （该场不在 payload）。apply 前置=v32 已迁移（not_on_sale 值域）；
    改行须临时摘 UPDATE 防线触发器，改完按原文重建（防线不弱化）。
    """
    report = SaleStatusRepairReport(applied=apply)
    check_sql = table_sql(conn, "sale_statuses")
    if apply and (check_sql is None or "not_on_sale" not in check_sql):
        raise RuntimeError("apply 须先迁移 v32（sale_statuses 值域含 not_on_sale）")
    fixture2match = {
        int(r["fixture_id"]): str(r["source_match_id"])
        for r in conn.execute(
            """
            SELECT fixture_id, source_match_id FROM match_codes
            WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
            """
        ).fetchall()
    }
    sale_fixes: list[tuple[int, str]] = []
    ledger_fixes: list[tuple[int, str]] = []
    for obs in conn.execute(
        """
        SELECT id, raw_sha256, raw_ref FROM quote_observations
        WHERE source = 'sporttery' AND raw_ref IS NOT NULL
          AND endpoint = 'getMatchCalculatorV1.qry'
        ORDER BY id
        """
    ).fetchall():
        report.observations += 1
        try:
            raw = observations.read_raw(raw_root, str(obs["raw_ref"]))
        except (OSError, EOFError, zlib.error):
            # 截断 gzip 抛 EOFError（非 OSError 子类，correctness F2）
            report.payloads_missing += 1
            continue
        if observations.sha256_hex(raw) != str(obs["raw_sha256"]):
            # 证据损坏=fail-closed（reprocess_observations 同纪律），修正
            # 脚本有权改史，更不得吃下对不上的证据静默重写
            raise ValueError(f"raw evidence hash mismatch: observation {obs['id']}")
        payload = json.loads(raw)
        report.payloads_read += 1
        corrected_by_mid = _corrected_states_by_observation(payload)
        sale_rows = conn.execute(
            """
            SELECT id, fixture_id, sale_state,
                   'sale_statuses' AS table_name FROM sale_statuses
            WHERE observation_id = ?
            """,
            (obs["id"],),
        ).fetchall()
        ledger_rows = conn.execute(
            """
            SELECT l.id AS id, l.fixture_id AS fixture_id, l.sale_state AS sale_state,
                   'price_deviation_ledger' AS table_name
            FROM price_deviation_ledger l
            JOIN odds_snapshots o ON o.id = l.snapshot_id
            WHERE o.observation_id = ? AND l.sale_state IS NOT NULL
            """,
            (obs["id"],),
        ).fetchall()
        inspected, changed = _inspect_repair_rows(
            sale_rows,
            corrected_by_mid=corrected_by_mid,
            fixture2match=fixture2match,
            out=sale_fixes,
            report=report,
        )
        report.sale_statuses_inspected += inspected
        report.sale_statuses_fixes += changed
        inspected, changed = _inspect_repair_rows(
            ledger_rows,
            corrected_by_mid=corrected_by_mid,
            fixture2match=fixture2match,
            out=ledger_fixes,
            report=report,
        )
        report.ledger_inspected += inspected
        report.ledger_fixes += changed
    report.sale_statuses_unlinked = int(
        conn.execute(
            "SELECT COUNT(*) FROM sale_statuses WHERE observation_id IS NULL"
        ).fetchone()[0]
    )
    report.ledger_unlinked = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM price_deviation_ledger l
            JOIN odds_snapshots o ON o.id = l.snapshot_id
            WHERE o.observation_id IS NULL AND l.sale_state IS NOT NULL
            """
        ).fetchone()[0]
    )
    if apply and (sale_fixes or ledger_fixes):
        originals = trigger_sqls(conn, _REPAIR_TRIGGERS)
        # 原子壳（Spec 轴审查）：legacy 模式下裸 DROP TRIGGER 即时落盘，
        # UPDATE 中途崩会永久丢防线——显式 BEGIN 下 DDL 同事务，失败全回滚
        with atomic(conn):
            for name in originals:
                conn.execute(f"DROP TRIGGER {name}")
            conn.executemany(
                "UPDATE sale_statuses SET sale_state = ? WHERE id = ?",
                [(state, row_id) for row_id, state in sale_fixes],
            )
            conn.executemany(
                "UPDATE price_deviation_ledger SET sale_state = ? WHERE id = ?",
                [(state, row_id) for row_id, state in ledger_fixes],
            )
            for sql in originals.values():
                conn.execute(sql)
    return report
