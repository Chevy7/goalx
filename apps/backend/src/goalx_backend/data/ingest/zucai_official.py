"""
传统足彩官方采集（票 68）：lottery 族端点 → pool 域表（任9/14场/4场进球+彩果）。

替代判死的源B zucai（2026-09-25 深夜用户裁决：全转官方含彩果；源B 判死
弃用留档）。端点实测（2026-09-26 凌晨，票 68 落地前复查）：

- **当期** ``getFootBallMatchV1.qry``（``param={game},0&sellStatus=0&termLimits=10``；
  Referer=传足计算器页）——按玩法各一请求：90,0 独供 sfc 在售对阵 + 上期彩果
  ``lastPoolDraw``/``lastPoolDrawRj``（任9）；94,0 独供 jqc（4场进球）当期
  （2026-07 起官方改按 game 下发，90,0 的 jqcFace 恒空——2026-11-01 断供
  修复，曾致 goals4 静默断供 4 个月）。
  **lotteryDrawNum 参数实测被端点忽略**（三种组合同响应）——
  历史回填不在此端点。
- **历史** ``getFootBallDrawInfoByDrawNumV2.qry``（``isVerify=1&lotteryGameNum={g}``
  ``&lotteryDrawNum={n}``；Referer=开奖公告页 + **Origin 头必须**——CORS 闸）
  ——逐期完整彩果：
  14 场对阵（含比分/开奖码 ``lotteryDrawResult``）+ 奖级注数/奖金 +
  销量/奖池（14场与任9 双份）。**存档深至 2007（07001 实测有数据）**。
- 游戏号族谱：90=胜负游戏（14场，任9 同期同场次沿 zucai 先例 ttt14 一份
  对阵）；94=4场进球（goals4 首采）；98=6场半全场（htft6，票 11 B 线起
  回填消费——V1 ``param=98,0`` 实测独供 ``bqcMatch`` 当期面，夜间当期同步
  仍 90/94 不变；历史走 V2 显式 start 年段驱动，动态起点发现不支持 98）。

口径：

- ``infohubMatchId`` 与 uniform 赛果 ``match_id`` 同族（204xxxx 实测同段）——
  入 ``pool_matches.source_match_id``，官方层身份可精确 join（spec 69
  story 18）。
- ``startTime`` 官方只供日期（源B 时代有完整时刻）——kickoff 落 CST 当日
  00:00 的 UTC ISO（日期精度，消费端 fixture 名+时间匹配降级为可容忍）。
- Q8 published 注数落点：``prize_tiers`` json = ``{"sfc": {...}, "rj": {...}}``
  （奖级 stakeCount/stakeAmount/prizeAmount + 销量/奖池），替代 AI 代采
  与源B 人气份额（人气随源B 死亡无源，官方口径已覆盖 published 面）。
  htft6 面 = ``{"bqc": {...}}`` 单奖级（100% 按注均分，「九」是每腿 hafu
  选码空间非奖级数——票 11 B 线）。
- 幂等：period/matches 当前态刷新、states 同值跳过异值覆盖；历史回填按
  "该期已有官方 prize_tiers" 跳过。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, cast

import httpx
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import pool as pool_store
from goalx_backend.data.ingest.shell import sporttery_json_headers

SOURCE = "sporttery-official"
PARSE_VERSION = "zucai_official_v1"
CURRENT_URL = "https://webapi.sporttery.cn/gateway/lottery/getFootBallMatchV1.qry"
DRAW_INFO_URL = (
    "https://webapi.sporttery.cn/gateway/lottery/getFootBallDrawInfoByDrawNumV2.qry"
)
CURRENT_REFERER = "https://www.sporttery.cn/ctzc/jsq/index.html"
DRAW_REFERER = "https://www.sporttery.cn/ctzc/kjgg/"
CST = timezone(timedelta(hours=8))
# 14场=任9 同期同场次（zucai 先例 ttt14 一份对阵）；4场进球独立市场；
# 6场半全场（98）票 11 B 线起回填消费（当期同步仍 90/94）
MARKET_SFC = "ttt14"
MARKET_JQC = "goals4"
MARKET_HTFT6 = "htft6"
GAME_SFC = "90"
GAME_JQC = "94"
GAME_HTFT6 = "98"
GAME_MARKET = {
    GAME_SFC: MARKET_SFC,
    GAME_JQC: MARKET_JQC,
    GAME_HTFT6: MARKET_HTFT6,
}
#: 市场码 → 期望游戏号（V2 响应身份校验用，反查 GAME_MARKET）
MARKET_GAME = {market: game for game, market in GAME_MARKET.items()}
# 历史回填请求间距=20/min 等效（spec 69 story 12：官方采集同 20/min 护栏）
BACKFILL_SLEEP_SECONDS = 3.2


def _headers(referer: str) -> dict[str, str]:
    """同域同头直通（Origin=开奖族 CORS 闸，实测缺则空响应）。"""
    # 键序按迁移前原文（UA/Referer/Origin/Accept）——出网头字节序属红线
    base = sporttery_json_headers()
    return {
        "User-Agent": base["User-Agent"],
        "Referer": referer,
        "Origin": "https://www.sporttery.cn",
        "Accept": base["Accept"],
    }


def fetch_current(
    client: httpx.Client, settings: Settings, *, stats: PoolSyncStats | None = None
) -> dict[str, Any]:
    """
    当期响应（在售对阵 + 上期彩果）；``sfc`` 硬失败，``jqc(94)``/``bqc(98)`` 逐面隔离。

    ``param=90,0`` 独供 sfc；``param=94,0`` 独供 jqc；``param=98,0`` 独供 bqc
    （六场半全场，v4 Ex-C9）。任一辅助面（94/98）拉取失败均记告警按缺面降级，
    绝不阻塞 90/另一面同步。
    """
    value_sfc = _fetch_current_face(client, settings, GAME_SFC, stats=stats)
    try:
        value_jqc = _fetch_current_face(client, settings, GAME_JQC, stats=stats)
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("zucai official 当期 jqc 面拉取失败，本拍按缺面合并: {}", exc)
        value_jqc = {}
    try:
        value_bqc = _fetch_current_face(client, settings, GAME_HTFT6, stats=stats)
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning(
            "zucai official 当期 bqc(98) 面拉取失败，本拍按缺面合并: {}", exc
        )
        value_bqc = {}
    merged = dict(value_sfc)
    jqc = cast("dict[str, Any]", value_jqc.get("jqcMatch") or {})
    if jqc.get("matchList"):
        merged["jqcMatch"] = jqc
    jqc_last = cast("dict[str, Any]", jqc.get("lastPoolDraw") or {})
    if jqc_last.get("lotteryDrawNum") and not (
        cast("dict[str, Any]", merged.get("jqcMatch") or {}).get("lastPoolDraw")
    ):
        merged.setdefault("jqcMatch", {})["lastPoolDraw"] = jqc_last
    bqc = cast("dict[str, Any]", value_bqc.get("bqcMatch") or {})
    if bqc.get("matchList"):
        merged["bqcMatch"] = bqc
    bqc_last = cast("dict[str, Any]", bqc.get("lastPoolDraw") or {})
    if bqc_last.get("lotteryDrawNum") and not (
        cast("dict[str, Any]", merged.get("bqcMatch") or {}).get("lastPoolDraw")
    ):
        merged.setdefault("bqcMatch", {})["lastPoolDraw"] = bqc_last
    return merged


def _fetch_current_face(
    client: httpx.Client,
    settings: Settings,
    game_num: str,
    *,
    stats: PoolSyncStats | None = None,
) -> dict[str, Any]:
    """单玩法当期响应（param={game},0）。"""
    response = client.get(
        settings.zucai_official_current_url or CURRENT_URL,
        params={
            "param": f"{game_num},0",
            "lotteryDrawNum": "",
            "sellStatus": "0",
            "termLimits": "10",
        },
        headers=_headers(CURRENT_REFERER),
        timeout=25.0,
    )
    response.raise_for_status()
    if stats is not None:
        stats.pages += 1
    payload = cast("dict[str, Any]", response.json())
    if not payload.get("success"):
        msg = f"足彩当期端点返回失败({game_num}): {payload.get('errorMessage')}"
        raise RuntimeError(msg)
    return cast("dict[str, Any]", payload.get("value") or {})


def fetch_draw_info(
    client: httpx.Client, settings: Settings, game_num: str, draw_num: str
) -> dict[str, Any]:
    """一期历史彩果响应（对阵+比分+奖级+销量/奖池）。"""
    response = client.get(
        settings.zucai_official_draw_url or DRAW_INFO_URL,
        params={
            "isVerify": "1",
            "lotteryGameNum": game_num,
            "lotteryDrawNum": draw_num,
        },
        headers=_headers(DRAW_REFERER),
        timeout=25.0,
    )
    response.raise_for_status()
    payload = cast("dict[str, Any]", response.json())
    if not payload.get("success"):
        msg = (
            f"足彩历史端点返回失败({game_num}/{draw_num}):"
            f" {payload.get('errorMessage')}"
        )
        raise RuntimeError(msg)
    return cast("dict[str, Any]", payload.get("value") or {})


def _money(raw: object) -> float | None:
    """'25,162,994' → 25162994.0；空/坏值 None。"""
    if raw is None:
        return None
    text = str(raw).replace(",", "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _cst_naive_to_utc(text: object) -> str | None:
    """'YYYY-MM-DD[ HH:MM:SS]'（北京钟面）→ UTC ISO；日期精度落当日 00:00。"""
    if not isinstance(text, str) or not text.strip():
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return (
                datetime.strptime(text.strip(), fmt)
                .replace(tzinfo=CST)
                .astimezone(UTC)
                .isoformat(timespec="seconds")
            )
        except ValueError:
            continue
    return None


def _cst_publish_date_or_utc(text: object) -> tuple[str | None, str | None]:
    """
    开奖时刻 → (published_at, published_date)（批 2 日精度诚实化）。

    官方 ``lotteryDrawTime`` 全量只有 10 字符日期（htft6 3,629 期实测）——
    按北京 00:00 展开 UTC 时刻会造出 533 个"早于销售截止"的伪赛前开奖
    时点。日期精度 → ``(None, 北京日历日)``；真带时刻才给 published_at。
    """
    if not isinstance(text, str) or not text.strip():
        return None, None
    stripped = text.strip()
    try:
        datetime.strptime(stripped, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            datetime.strptime(stripped, "%Y-%m-%d")
        except ValueError:
            return None, None
        return None, stripped  # 日精度：不造时刻，只留日历日
    return _cst_naive_to_utc(stripped), None


def _tier_rows(prize_list: object) -> list[dict[str, object]]:
    """奖级数组 → 归一行（level/stake_count/stake_amount/prize_amount）。"""
    rows: list[dict[str, object]] = []
    if not isinstance(prize_list, list):
        return rows
    for tier in cast("list[dict[str, Any]]", prize_list):
        rows.append(
            {
                "level": str(tier.get("prizeLevel") or ""),
                "stake_count": _money(tier.get("stakeCount")),
                "stake_amount": _money(
                    tier.get("stakeAmountFormat") or tier.get("stakeAmount")
                ),
                "prize_amount": _money(tier.get("totalPrizeamount")),
            }
        )
    return rows


def _tiers_face(market: str) -> str:
    """
    市场码 → prize_tiers 档内 face 键（sfc/jqc/bqc）。

    "bqc" 为 htft6 档内约定（票 11 B 线）：V1 ``param=98,0`` 实测当期面键
    为 ``bqcMatch``（与 sfcMatch/jqcMatch 同构），档案键沿袭去 Match 后缀；
    下游按 ``state.get("sfc")`` 型读面的分析脚本对 htft6 同理取 "bqc"。
    """
    if market == MARKET_JQC:
        return "jqc"
    if market == MARKET_HTFT6:
        return "bqc"
    return "sfc"


def _game_state(
    game: dict[str, Any], *, market: str = MARKET_SFC, rj: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """一玩法彩果面 → prize_tiers json 内容（键随市场；ttt14 另并任9 面）。"""
    tiers = _tier_rows(game.get("prizeLevelList"))
    if not tiers:
        return None
    face = _tiers_face(market)
    state: dict[str, Any] = {
        face: {
            "total_sale": _money(game.get("totalSaleAmount")),
            "pool_after": _money(
                game.get("poolBalanceAfterDraw") or game.get("poolBalanceAfterdraw")
            ),
            "tiers": tiers,
        }
    }
    if rj is not None:
        rj_tiers = _tier_rows(rj.get("prizeLevelList"))
        if rj_tiers:
            state["rj"] = {
                "total_sale": _money(rj.get("totalSaleAmount")),
                "pool_after": _money(
                    rj.get("poolBalanceAfterDraw") or rj.get("poolBalanceAfterdraw")
                ),
                "tiers": rj_tiers,
            }
    return state


@dataclass
class OfficialPeriod:
    """一期官方口径数据（market 维度归一；matches 可缺=仅彩果面）。"""

    market: str
    period_no: str
    sales_deadline_utc: str | None = None
    published_at: str | None = None
    published_date: str | None = None  # 开奖时刻只有日精度时的北京日历日
    matches: list[pool_store.PoolMatchInput] = field(default_factory=list)
    sales_amount: float | None = None
    rollover_in: float | None = None
    prize_tiers: dict[str, Any] | None = None


def parse_match_list(match_list: object) -> list[pool_store.PoolMatchInput]:
    """
    在售/历史 matchList → 对阵行（infohubMatchId=uniform 同族身份）。

    缺 startTime 的行跳过并计数告警（审计批D #12）：此前 NOT NULL 列兜底
    ``now()`` 伪造开球时刻，假 kickoff 随每次同步 DELETE+INSERT 漂移、可
    击穿 ±2 天映射守卫——缺账不造假（现库观测 0/1788，latent）。
    """
    rows: list[pool_store.PoolMatchInput] = []
    if not isinstance(match_list, list):
        return rows
    skipped_no_start = 0
    for row in cast("list[dict[str, Any]]", match_list):
        seq = row.get("matchNum")
        home = row.get("masterTeamAllName") or row.get("masterTeamName")
        away = row.get("guestTeamAllName") or row.get("guestTeamName")
        if seq is None or not home or not away:
            continue
        kickoff = _cst_naive_to_utc(row.get("startTime"))
        if kickoff is None:
            skipped_no_start += 1
            continue
        rows.append(
            pool_store.PoolMatchInput(
                match_seq=int(seq),
                source_match_id=(
                    str(row["infohubMatchId"]) if row.get("infohubMatchId") else None
                ),
                league=str(row.get("matchName") or ""),
                kickoff_utc=kickoff,
                home_team=str(home),
                away_team=str(away),
                euro_odds=(
                    None,
                    None,
                    None,
                ),  # 官方无欧指（源B 时代的页面值随判死消失）
            )
        )
    if skipped_no_start:
        logger.warning(
            "zucai official matchList：{} 行缺 startTime 跳行（不伪造 kickoff）",
            skipped_no_start,
        )
    rows.sort(key=lambda m: m.match_seq)
    return rows


def _carryover_from_face(game: dict[str, Any]) -> float | None:
    """Extract ``lastPoolDraw.poolBalanceAfterDraw`` carryover for on-sale periods."""
    last = cast("dict[str, Any]", game.get("lastPoolDraw") or {})
    raw = last.get("poolBalanceAfterDraw")
    if raw is None:
        raw = last.get("poolBalanceAfterdraw")
    return _money(raw)


def parse_current(value: dict[str, Any]) -> list[OfficialPeriod]:
    """
    当期响应 → 期次清单（纯函数）。

    sfc(90) 在售 + jqc(94) 在售 + bqc(98/htft6) 在售 + 上期彩果（lastPoolDraw
    并 lastPoolDrawRj 任9 面）。在售期次未开奖时自动携带上期滚存底数。
    """
    periods: list[OfficialPeriod] = []
    for market, face_key in (
        (MARKET_SFC, "sfcMatch"),
        (MARKET_JQC, "jqcMatch"),
        (MARKET_HTFT6, "bqcMatch"),
    ):
        face_obj = cast("dict[str, Any]", value.get(face_key) or {})
        if not face_obj.get("matchList"):
            continue
        period = _period_from_game(market, face_obj)
        if period.prize_tiers is None:
            carryover = _carryover_from_face(face_obj)
            if carryover is not None:
                period.rollover_in = carryover
        periods.append(period)
    for market, face_key, rj_key in (
        (MARKET_SFC, "sfcMatch", "lastPoolDrawRj"),
        (MARKET_JQC, "jqcMatch", None),
        (MARKET_HTFT6, "bqcMatch", None),
    ):
        face_obj = cast("dict[str, Any]", value.get(face_key) or {})
        last = cast("dict[str, Any]", face_obj.get("lastPoolDraw") or {})
        last_num = str(last.get("lotteryDrawNum") or "").strip()
        onsale_num = (
            str(face_obj.get("lotteryDrawNum") or "").strip()
            if face_obj.get("matchList")
            else ""
        )
        if last_num and last_num != onsale_num:
            rj_obj = (
                cast("dict[str, Any]", face_obj.get(rj_key))
                if rj_key and face_obj.get(rj_key)
                else None
            )
            periods.append(_period_from_game(market, last, rj=rj_obj))
    return periods


def _period_from_game(
    market: str, game: dict[str, Any], *, rj: dict[str, Any] | None = None
) -> OfficialPeriod:
    """一玩法 game 对象（V1 当期/上期或 V2 历史形态）→ OfficialPeriod。"""
    published_at, published_date = _cst_publish_date_or_utc(game.get("lotteryDrawTime"))
    period = OfficialPeriod(
        market=market,
        period_no=str(game.get("lotteryDrawNum") or ""),
        sales_deadline_utc=_cst_naive_to_utc(game.get("lotterySaleEndtime")),
        published_at=published_at,
        published_date=published_date,
        matches=parse_match_list(game.get("matchList")),
    )
    face = _tiers_face(market)
    tiers = _game_state(game, market=market, rj=rj)
    if tiers is not None:
        period.prize_tiers = tiers
        period.sales_amount = tiers[face]["total_sale"]
        period.rollover_in = tiers[face]["pool_after"]
    return period


def parse_draw_info(market: str, value: dict[str, Any]) -> OfficialPeriod | None:
    """
    V2 历史响应 → OfficialPeriod（空期/无对阵 None——jqc 大多数期无数据）。

    身份校验（批 2）：响应 ``lotteryGameNum`` 必须等于该市场的期望游戏号
    （goals4=94/htft6=98/ttt14=90）——审计实证 game=98 的响应可被静默解析
    成 goals4（入口零校验）。不符抛 ValueError（确定性坏响应，不重试）。
    """
    if not value.get("lotteryDrawNum") or not value.get("matchList"):
        return None
    expected_game = MARKET_GAME.get(market)
    got_game = str(value.get("lotteryGameNum") or "")
    if expected_game is not None and got_game != expected_game:
        msg = (
            f"zucai V2 响应游戏号不符：market={market} 期望 game={expected_game}"
            f" 实得 game={got_game or '(空)'} draw={value.get('lotteryDrawNum')}"
        )
        raise ValueError(msg)
    period = _period_from_game(market, value)
    # V2 的任9 面只有金额无奖级（totalSaleAmountRj 等）——并进 sfc 面留档
    if period.prize_tiers is not None:
        rj_sale = _money(value.get("totalSaleAmountRj"))
        if rj_sale is not None:
            period.prize_tiers["rj_amounts"] = {
                "total_sale": rj_sale,
                "pool_after": _money(value.get("poolBalanceAfterdrawRj")),
            }
    return period


@dataclass
class PoolSyncStats(pool_store.PoolSyncStats):
    """一次官方同步统计（复用仓储形状，附来源常量与解析版本默认值）。"""

    source: str = SOURCE
    parse_version: str = PARSE_VERSION
    # 回填缺账（票 03）：空期数（老期/无 jqc）与因起点期号缺失被跳过的玩法
    empty_periods: int = 0
    skipped_games: int = 0
    # 批 2 身份闸拒绝数（响应游戏号与市场不符——错期/错玩法响应，不落库）
    wrong_game_periods: int = 0


def _ingest_period(
    conn: sqlite3.Connection, period: OfficialPeriod, stats: PoolSyncStats
) -> None:
    """一期 → pool 三表（期次 deadline 保留既有值——彩果面常无销售窗）。"""
    deadline = period.sales_deadline_utc
    if deadline is None:
        existing = pool_store.pool_period_id(conn, period.market, period.period_no)
        if existing is not None:
            deadline = pool_store.pool_period_deadline(conn, existing)
    pool_period_id = pool_store.upsert_pool_period(
        conn, period.market, period.period_no, deadline
    )
    if period.matches:
        stats.matches += pool_store.replace_pool_matches(
            conn, pool_period_id, period.matches
        )
    if period.prize_tiers is not None:
        pool_store.upsert_pool_state(
            conn,
            pool_period_id,
            sales_amount=period.sales_amount,
            rollover_in=period.rollover_in,
            prize_tiers=period.prize_tiers,
            published_at=period.published_at,
            source=SOURCE,
            published_date=period.published_date,
        )
    elif period.rollover_in is not None:
        pool_store.seed_carryover_rollover_in(
            conn,
            pool_period_id,
            period.rollover_in,
            observed_at=stats.observed_at,
        )
    if period.period_no not in stats.period_nos:
        stats.period_nos.append(period.period_no)


def _has_official_state(conn: sqlite3.Connection, market: str, period_no: str) -> bool:
    """
    该期是否已有官方 prize_tiers（回填跳过判据；AI 代采无 tiers 不算）。

    批 2 键校验：必须含**本市场 face 键**（goals4=jqc/htft6=bqc/ttt14=sfc）
    且档内非空——旧判据只看 prize_tiers 非空，22 期 goals4 错键行（sfc 键，
    初版导入器 ``d1d3acb7`` 硬写）被永久跳过、常规回填绕开不治。
    """
    pool_period_id = pool_store.pool_period_id(conn, market, period_no)
    if pool_period_id is None:
        return False
    state = pool_store.pool_state_for_period(conn, pool_period_id)
    return state is not None and _state_face_tiers_ok(state, market)


def sync_current(
    conn: sqlite3.Connection, settings: Settings, client: httpx.Client
) -> PoolSyncStats:
    """当期同步：在售对阵刷新 + 上期彩果落 state（幂等；三拍调度入口）。"""
    stats = PoolSyncStats(observed_at=datetime.now(UTC).isoformat(timespec="seconds"))
    value = fetch_current(client, settings, stats=stats)
    # 缺账（防断供 4 个月重演）：预期当期面空时留痕，晨检漂移项消费
    for market, face_key in (
        ("sfc", "sfcMatch"),
        ("jqc", "jqcMatch"),
        ("bqc", "bqcMatch"),
    ):
        face = cast("dict[str, Any]", value.get(face_key) or {})
        if not face.get("matchList"):
            stats.empty_markets.append(market)
    # 上期彩果面（票 03）：sfc 面恒带 lastPoolDraw——恒空即面级缺账
    # （官方改版候选），与当期面同进 empty_markets 留痕
    sfc_face = cast("dict[str, Any]", value.get("sfcMatch") or {})
    if not cast("dict[str, Any]", sfc_face.get("lastPoolDraw") or {}).get(
        "lotteryDrawNum"
    ):
        stats.empty_markets.append("sfc_last_draw")
    for period in parse_current(value):
        _ingest_period(conn, period, stats)
    pool_store.record_pool_sync_run(conn, stats)
    return stats


def _backfill_starts(
    client: httpx.Client,
    settings: Settings,
    games: tuple[str, ...],
    start: str | None,
    stats: PoolSyncStats,
) -> dict[str, str]:
    """
    回填起点：显式 start 各玩法同序；否则各取自家当期号（缺者跳过）。

    动态发现只认 90/94 当期面（fetch_current 双请求）——98（htft6）无
    start 时取不到当期号，按缺起点跳过留痕（skipped_games），不误拿
    sfc/jqc 序列（goals4 断供前科的镜像守卫，票 11 B 线）。
    """
    if start is not None:
        return dict.fromkeys(games, start)
    value = fetch_current(client, settings, stats=stats)
    # 起点 face 白名单（三轴 review F1）：仅 90/94 有自家当期面可当起点；
    # 其余玩法（98）不得借 jqcMatch——94 面生产形态恒供 jqcMatch，旧三元
    # 表达式会让 98 误拿 goals4 当期号当游标。白名单外 face 恒缺 → 起点
    # 空 → 走下方缺起点跳过留痕分支。
    start_faces = {GAME_SFC: "sfcMatch", GAME_JQC: "jqcMatch"}
    starts = {
        game: str(
            (cast("dict[str, Any]", value.get(start_faces.get(game, "")) or {})).get(
                "lotteryDrawNum"
            )
            or ""
        )
        for game in games
    }
    # sfc 面失败维持硬失败（fail-loud）；仅当 sfc 真在本次回填玩法内才适用
    if GAME_SFC in games and not starts.get(GAME_SFC):
        msg = "当期响应无 sfc 期号，回填起点未知"
        raise RuntimeError(msg)
    missing = [GAME_MARKET.get(g, g) for g in games if not starts[g]]
    if missing:
        logger.warning("zucai official 回填：{} 当期无期号，本轮跳过该玩法", missing)
        stats.skipped_games = len(missing)
    return starts


def backfill_draws(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    periods: int = 20,
    start: str | None = None,
    games: tuple[str, ...] = (GAME_SFC, GAME_JQC),
    sleeper: float = BACKFILL_SLEEP_SECONDS,
) -> PoolSyncStats:
    """
    历史彩果回填：从各玩法当期期号（或 start）逐期倒查 V2，落官方 state。

    期号序列按玩法独立（2026-11-01 断供修复：sfc/goals4 各走各的当期号，
    实测 26155/26225 并行——旧行为拿 sfc 号回填 jqc 会系统性错位）。已有
    官方 prize_tiers 的期跳过（幂等重跑零请求耗在已落期）；jqc 大多数期
    无数据（空响应跳过留痕于计数）。一次坐十年 ≈1000 期 ×2 玩法 ≈2000
    请求，官方域低频礼貌推进。显式 start 时两玩法同序回填（兼容旧用法）。
    htft6（98）票 11 B 线起可回填：须显式 start（年段驱动，见
    docs/plans/edge-deep-20261113/research/htft6-backfill-driver.py——
    2026 年内期号已至 26227，直线下倒查跨年段烧请求；无 start 时按缺
    起点跳过留痕）。
    """
    stats = PoolSyncStats(observed_at=datetime.now(UTC).isoformat(timespec="seconds"))
    starts = _backfill_starts(client, settings, games, start, stats)
    active_games = tuple(g for g in games if starts.get(g))
    empty_periods = 0
    for offset in range(periods):
        got_any = False
        for game in active_games:
            market = GAME_MARKET[game]
            period_no = f"{int(starts[game]) - offset:05d}"
            if _has_official_state(conn, market, period_no):
                continue
            value = fetch_draw_info(client, settings, game, period_no)
            stats.pages += 1
            try:
                period = parse_draw_info(market, value)
            except ValueError as exc:
                # 游戏号不符=确定性坏响应：计数留痕不炸整轮回填（其余期继续）
                stats.wrong_game_periods += 1
                logger.warning("zucai V2 游戏号不符跳期：{}", exc)
                continue
            if period is None:
                continue
            _ingest_period(conn, period, stats)
            got_any = True
            if sleeper:
                time.sleep(sleeper)
        if not got_any:
            empty_periods += 1
    stats.empty_periods = empty_periods
    if empty_periods:
        logger.info("zucai official 回填：{} 期无数据（老期/无 jqc）", empty_periods)
    pool_store.record_pool_sync_run(conn, stats)
    return stats


def stats_dict(stats: PoolSyncStats) -> dict[str, Any]:
    """统计 → 可 JSON 化 dict（flow 返回值/日志用）。"""
    return {
        "source": stats.source,
        "observed_at": stats.observed_at,
        "period_nos": stats.period_nos,
        "pages": stats.pages,
        "matches": stats.matches,
        "share_rows": stats.share_rows,
        "missing_shares": stats.missing_shares,
        "empty_markets": stats.empty_markets,
        "empty_periods": stats.empty_periods,
        "skipped_games": stats.skipped_games,
        "wrong_game_periods": stats.wrong_game_periods,
    }


def _state_face_tiers_ok(state: sqlite3.Row, market: str) -> bool:
    """
    状态行的本市场 face 键奖级是否非空。

    ``_has_official_state`` 与错键推导共用（调用方保证 state 非 None）。
    """
    if state["prize_tiers"] is None:
        return False
    try:
        tiers = cast("dict[str, Any]", json.loads(state["prize_tiers"]))
    except (TypeError, ValueError):
        return False
    face = cast("dict[str, Any]", tiers.get(_tiers_face(market)) or {})
    return bool(face.get("tiers"))


def goals4_wrong_key_periods(conn: sqlite3.Connection) -> list[str]:
    """
    goals4 有状态行但缺本市场 face 键（jqc）的期号（批 2 错键实测集）。

    审计钉 22 期（26112…26133）：初版导入器 ``d1d3acb7`` 的 ``_game_state``
    对所有玩法硬写 ``sfc`` 键，``638a62fa`` 修后旧行留存——`_has_official_state`
    旧判据（奖级非空即跳过）让常规回填永久绕开。此处动态推导（不硬编码
    期号）：治愈后再跑 = 空集。
    """
    out: list[str] = []
    for period_no in pool_store.market_period_nos(conn, MARKET_JQC):
        pool_period_id = pool_store.pool_period_id(conn, MARKET_JQC, period_no)
        if pool_period_id is None:
            continue
        state = pool_store.pool_state_for_period(conn, pool_period_id)
        if state is None or state["prize_tiers"] is None:
            continue  # 无状态行不是错键问题（另账）
        if not _state_face_tiers_ok(state, MARKET_JQC):
            out.append(period_no)
    return sorted(out)


#: goals4（四场进球）每期对阵场数（spec 批 2 逐期核「期号与 4 场」）
GOALS4_MATCH_COUNT = 4


def _goals4_verify_problems(period: OfficialPeriod | None, period_no: str) -> list[str]:
    """
    goals4 逐期核验失败项（空列表=通过）：期号相符 / 4 场对阵 / jqc 奖级。

    ``period=None``（V2 响应空——官方无该期数据）按「无法取得原证」计。
    """
    if period is None:
        return ["no_original_available:game=94 V2 响应空（无该期数据）"]
    problems: list[str] = []
    if period.period_no != period_no:
        problems.append(f"draw_num={period.period_no}")
    if len(period.matches) != GOALS4_MATCH_COUNT:
        problems.append(f"matches={len(period.matches)}")
    if period.prize_tiers is None or not period.prize_tiers.get("jqc"):
        problems.append("no_jqc_tiers")
    return problems


def heal_goals4_wrong_keys(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    evidence_dir: Path | None = None,
    apply: bool = False,
    sleeper: float = BACKFILL_SLEEP_SECONDS,
) -> dict[str, Any]:
    """
    批 2 治愈通道：goals4 错键 22 期逐期取 game=94 原证核验（spec 批 2）。

    逐期核：响应游戏号=94（``parse_draw_info`` 身份闸）、期号相符、4 场
    对阵、奖级非空。全过 → ``apply=True`` 时重落正确 jqc 状态（错键 sfc
    数据被同值跳过/异值覆盖语义替换）并解除既有隔离；官方无数据或核验
    失败 → 隔离登记（``pool_state_quarantine``，不硬凑）。原证 JSON 归档
    ``evidence_dir``（缺省不落盘）。幂等可重跑：候选集动态推导。
    """
    wrong = goals4_wrong_key_periods(conn)
    result: dict[str, Any] = {
        "candidates": wrong,
        "verified": [],
        "healed": [],
        "quarantined": {},
        "failed": {},
        "pages": 0,
        "apply": apply,
    }
    for period_no in wrong:
        try:
            value = fetch_draw_info(client, settings, GAME_JQC, period_no)
        except (httpx.HTTPError, RuntimeError) as exc:
            # 网络态失败≠无原证：不隔离，留待重跑
            result["failed"][period_no] = f"{type(exc).__name__}: {exc}"[:120]
            continue
        result["pages"] += 1
        if evidence_dir is not None:
            _archive_goals4_evidence(evidence_dir, period_no, value)
        try:
            period = parse_draw_info(MARKET_JQC, value)
            problems = _goals4_verify_problems(period, period_no)
        except ValueError as exc:
            period, problems = None, [f"wrong_game_response:{exc}"]
        if problems:
            result["quarantined"][period_no] = "; ".join(problems)[:200]
            if apply:
                pool_store.quarantine_pool_state(
                    conn,
                    MARKET_JQC,
                    period_no,
                    reason="goals4_wrong_key_heal",
                    detail=result["quarantined"][period_no],
                )
        else:
            result["verified"].append(period_no)
            if apply:
                # 核验通过⇒period 非空（_goals4_verify_problems 对 None 恒报问题）
                _ingest_period(conn, cast("OfficialPeriod", period), PoolSyncStats())
                pool_store.resolve_pool_quarantine(
                    conn,
                    MARKET_JQC,
                    period_no,
                    detail="game=94原证核验通过(期号/4场/奖级)",
                )
                result["healed"].append(period_no)
        if sleeper:
            time.sleep(sleeper)
    if apply:
        conn.commit()
    return result


def _archive_goals4_evidence(
    evidence_dir: Path, period_no: str, value: dict[str, Any]
) -> None:
    """原证 JSON 落盘（批 2 evidence：请求游戏号+期号+响应全文）。"""
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / f"goals4-94-{period_no}.json").write_text(
        json.dumps(
            {"requested_game": GAME_JQC, "period_no": period_no, "value": value},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )


def planned_public_share_beats(sales_deadline_utc: str) -> list[str]:
    """返回赛前公众份额固定采集拍点（T-24h / T-6h / T-2h / T-30m UTC ISO）。"""
    return pool_store.planned_public_share_beats(sales_deadline_utc)


def ingest_public_share_snapshot(
    conn: sqlite3.Connection,
    pool_period_id: int,
    rows: list[pool_store.PoolShareInput],
    *,
    raw_payload: bytes,
    source: str,
    captured_at: str,
    sales_progress_yuan: float | None = None,
) -> int:
    """计算原文 SHA-256 并委托仓储写入 ``origin='measured'`` 赛前份额快照。"""
    if not raw_payload:
        raise ValueError("raw_payload must be non-empty bytes")
    digest = hashlib.sha256(raw_payload).hexdigest()
    return pool_store.ingest_measured_public_shares(
        conn,
        pool_period_id,
        rows,
        source=source,
        captured_at=captured_at,
        raw_payload_sha256=digest,
        sales_progress_yuan=sales_progress_yuan,
    )
