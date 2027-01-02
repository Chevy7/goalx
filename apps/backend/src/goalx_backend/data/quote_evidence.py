"""
报价证据判定（票 35）：按指定 as-of 取证，返回 有效/未知/拒绝 + 原因。

这是「报价与验证之间的最小交接契约」的实现：验证任务（票 34）与页面
（票 36）只消费本模块的判定，服务器锁定时再次校验；不各自解读快照的
时间语义。

时间规则（docs/plans/trusted-paper-handoff.md）：
- 任何用于决策的本机观测必须不晚于该决策时点（observed_at <= as_of）；
- 新鲜度与两源时差工程初值各 5 分钟，可配置但不自动放宽；
- 源时间未知/无法证明旧观测时间的记录只用于观察，不进正式候选；
- 旧数据 captured_at 按源解释：odds_api* = 观测时间；sporttery = 源
  调盘时间（其 observed_at 不可证明 → 状态 unknown，不倒填资格）。
"""

from __future__ import annotations

import contextlib
import math
import sqlite3
import time
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol

import duckdb
from loguru import logger

from goalx_backend import odds_math as om
from goalx_backend.data import far_rows, propline_proof
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.markets import SELECTIONS

DuckCon = duckdb.DuckDBPyConnection


# 快照行统一类型（odds-read-switch 票 02）：sqlite3.Row（legacy odds_api
# 快照）与 corpus 伪行 dict 同走 str 键取列，消费逻辑共用不分源
SnapshotRow = sqlite3.Row | dict[str, Any]


DEFAULT_FRESHNESS_SECONDS = 300.0
DEFAULT_PAIR_GAP_SECONDS = 300.0

VALID = "valid"
REJECTED = "rejected"
UNKNOWN = "unknown"

# --- 源T 欧赔读侧（odds-read-switch 票 02） ---

# corpus 共识书集上限：按 bookmaker 维度全局覆盖数取 top-N（克隆去重缓议，
# 记入票 02 歧义账）；sharp 主锚 cid177 永不因截断出局
SRCT_EU_BOOK_CAP = 12
SRCT_MARKET = "1x2"
# 源T 1x2d 百家行主锚（bookmaker 字典 space=1x2；sharp 锚活路径，票75
# 收盘锚同书）。原票 75 段内定义，票 02 上移至读侧常量区（消费在桥+锚）
SRCT_PINNACLE_BOOK = "srct:1x2:177"
SRCT_PINNACLE_AH_BOOK = "srct:ah:47"
SRCT_PINNACLE_OU_BOOK = "srct:ou:47"
# had 判定 EU 段新鲜度门（票 02 人裁决默认）：corpus 行 admitted = 本机
# 观测年龄 ≤60min，替代 odds_api 快照新鲜度语义；pair-gap（300s 两源时差
# 门）对 corpus 行不适用——srct 的 price-since（published_at）跨日不动，
# 时差门结构性误杀，观察新鲜度已由本门兜住
EU_AGE_MAX_SECONDS = 3600.0


def parse_ts(value: str) -> datetime:
    """ISO 时间串 → aware datetime（naive 按 UTC 解释）。"""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def seconds_between(later: str, earlier: str) -> float:
    """两 ISO 串的秒差（later − earlier；naive 按 UTC 解释）。"""
    return (parse_ts(later) - parse_ts(earlier)).total_seconds()


# 可比身份白名单（票 03）：漂移对账（betting.frozen）与账本侧主指标
# （data.delay_survival）共用——跨类相减=参考切换伪装漂移/伪装存活。
IDENTITY_COMPARABLE_CLASSES: tuple[str, ...] = ("anchor", "consensus")


def reference_identity_class(ref: str | None) -> str:
    """
    参考取法身份类：anchor=单主锚，consensus=欧共识，NULL=unknown，其余 other。

    report-audit-20261027 票 03 口径：anchor 覆盖 entry ``pinnacle`` 与
    源T 主锚两条馈线（asof/closing 标签）；跨类相减=参考切换伪装漂移，
    两端同身份才算可比。raw 身份串存列，本函数只给分类判定。
    """
    if ref is None:
        return "unknown"
    if ref.startswith("eu_consensus"):
        return "consensus"
    if ref == "pinnacle" or ref.startswith("srct"):
        return "anchor"
    return "other"


def effective_observed_at(row: SnapshotRow) -> str | None:
    """本机观测时间；旧行按源解释（odds_api*=captured_at，sporttery=未知）。"""
    observed = row["observed_at"]
    if observed:
        return str(observed)
    if str(row["source"]).startswith("odds_api:"):
        return str(row["captured_at"])
    return None


def effective_source_updated_at(row: SnapshotRow) -> str | None:
    """源自报更新时间；sporttery 的 captured_at 即调盘时间（源语义）。"""
    updated = row["source_updated_at"]
    if updated:
        return str(updated)
    if str(row["source"]) == "sporttery":
        return str(row["captured_at"])
    return None


@dataclass
class HadQuoteVerdict:
    """
    一个 fixture 在某 as-of 时点的 had 报价判定（交接契约的载荷）。

    五时钟（票 08 分时钟；全部只记录展示，stale_source 判定只用
    jc_age_seconds 一只钟——规则零改动）：
    1. jc_observed_at/_age_seconds = 最近成功确认观测（本机观测时刻）
    2. jc_source_updated_at/jc_age_seconds = 价格持续未变时长（源调盘时刻）
    3. sale_observed_at/_age_seconds = 销售状态最近确认
    4. eu_source_updated_at/eu_age_seconds = 国际参考最近观测
    5. pair_gap_seconds = 两源配对时差
    """

    fixture_id: int
    as_of: str
    kickoff_utc: str
    # 证据链走完且无降级原因才保持 valid；mark_unknown/reject 只降不升
    status: str = VALID  # valid | rejected | unknown
    reasons: list[str] = field(default_factory=list)
    sale_state: str | None = None
    single_eligible: bool | None = None
    jc_odds: dict[str, float] = field(default_factory=dict)
    jc_source_updated_at: str | None = None
    jc_age_seconds: float | None = None
    jc_observed_at: str | None = None
    jc_observed_age_seconds: float | None = None
    sale_observed_at: str | None = None
    sale_age_seconds: float | None = None
    eu_books: int = 0
    eu_probabilities: dict[str, float] | None = None
    eu_fair_odds: dict[str, float] | None = None
    eu_source_updated_at: str | None = None
    eu_age_seconds: float | None = None
    pair_gap_seconds: float | None = None
    sources: list[str] = field(default_factory=list)

    def reject(self, reason: str) -> None:
        """记录阻断原因并置为 rejected（只降不升）。"""
        self.status = REJECTED
        self.reasons.append(reason)

    def mark_unknown(self, reason: str) -> None:
        """记录证据不足原因；valid 降为 unknown，rejected 不动。"""
        if self.status == VALID:
            self.status = UNKNOWN
        self.reasons.append(reason)


def latest_per_selection(rows: list[SnapshotRow]) -> dict[str, SnapshotRow]:
    """按 captured_at 取每选项最新一行（并列时 id 大者胜）。"""
    latest: dict[str, SnapshotRow] = {}
    for row in rows:
        sel = str(row["selection_code"])
        current = latest.get(sel)
        key = (str(row["captured_at"]), int(row["id"]))
        if current is None or key >= (str(current["captured_at"]), int(current["id"])):
            latest[sel] = row
    return latest


def had_snapshot_rows(
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    market_code: str = "had",
    purpose: str | None = None,
) -> list[SnapshotRow]:
    """一场比赛某市场的欧赔快照行（odds_api 源，按 captured_at,id 稳定排序）。"""
    sql = """
        SELECT * FROM odds_snapshots
        WHERE fixture_id = ? AND market_code = ? AND source LIKE 'odds_api:%'
    """
    params: tuple[str | int, ...] = (fixture_id, market_code)
    if purpose is not None:
        sql += " AND purpose = ?"
        params = (*params, purpose)
    sql += " ORDER BY captured_at, id"
    return conn.execute(sql, params).fetchall()


def _count_far(duck_con: DuckCon, base: str, params: Sequence[object]) -> int:
    """同一筛选下被隔离的远期行数（``base`` 与取价语句同文，只差远期谓词的正反）。"""
    row = duck_con.execute(
        "SELECT count(*) FROM odds_change_event"  # noqa: S608 base=模块内常量拼装的筛选子句，值全参数绑定
        + f" WHERE {base} AND {far_rows.FAR_EVENT_SQL}",
        list(params),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _utc_from_duck(value: datetime) -> datetime:
    """Attach UTC tzinfo to naive UTC timestamps returned by ``AT TIME ZONE 'UTC'``."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def srct_snapshot_rows_asof(
    duck_con: DuckCon,
    sid: str,
    as_of: str,
    *,
    max_age_seconds: float | None = None,
    exclusive: bool = False,
) -> list[SnapshotRow]:
    """
    源T 逐书 as-of 最新三向（odds-read-switch 票 02 读侧桥）。

    逐书取 ``published_at`` 最新一行（并列按 observed_at 决胜），admission
    = ``observed_at`` ≤ as_of（重放语义：本机未看到的不进 as-of 决策）；
    ``max_age_seconds`` 同口径对 observed_at 施下界。任一价 NULL 的书剔除
    （三向不完整）。共识书集按 bookmaker 维度全局覆盖 top-N 截断
    （cid177 主锚豁免）。产出伪快照行（dict，键同 odds_snapshots 语义列：
    source/selection_code/odds/captured_at/observed_at/source_updated_at），
    时间统一 UTC iso 秒（与 as_of 字符串比较兼容）。corpus 异常降级空表
    并告警（EU 段空值，不炸调用方——corpus_anchor 同款降级哲学）。


    远期行（``published_at`` 早于开球 300 天以上，被回推一年的赛后价）在读侧
    隔离——不参与「最新一笔」决胜，数量与 sid 经 :func:`far_rows.note_isolated`
    具名带出（quant-data-repair 票 01；四口 Silver as-of 读桥同此）。

    ponytail: sid 无索引、逐场单查百毫秒级——今日页 28 场 ≈ 秒级可接受；
    页面变慢后按 sid 批量聚合一次拿全。历史时点（早于 silver 最新观测）
    的青铜重放见 ingest.srct_asof（票 04，分层：本模块不依赖 ingest）。
    """
    try:
        cutoff = parse_ts(as_of)
    except ValueError:
        # correctness（报告审计 2026-11-04 票 05）：脏 as_of（如 forecasts
        # 脏 issued_at）降级空表并告警，不炸调用方——同 duckdb.Error 哲学
        logger.warning("srct eu rows: as_of 不可解析, 降级空表: {!r}", as_of)
        return []
    compare = "<" if exclusive else "<="
    age_clause = ""
    age_param: list[object] = []
    if max_age_seconds is not None:
        floor = cutoff - timedelta(seconds=max_age_seconds)
        age_clause = "AND observed_at >= ?"
        age_param = [floor]
    base = (
        f"sid = ? AND market = ? AND observed_at {compare} ? {age_clause}"
        f" AND (published_at IS NULL OR published_at {compare} ?)"
    )
    params = [sid, SRCT_MARKET, cutoff, *age_param, cutoff]
    try:
        rows = duck_con.execute(
            f"""
            SELECT bookmaker_id, odds_home, odds_draw, odds_away,
                   published_at AT TIME ZONE 'UTC',
                   observed_at AT TIME ZONE 'UTC'
            FROM (
                SELECT bookmaker_id, odds_home, odds_draw, odds_away,
                       published_at, observed_at, source_order,
                       ROW_NUMBER() OVER (
                           PARTITION BY bookmaker_id
                           ORDER BY published_at DESC NULLS LAST,
                                    observed_at DESC NULLS LAST,
                                    source_order DESC NULLS LAST
                       ) AS rn
                FROM odds_change_event
                WHERE {base} AND NOT {far_rows.FAR_EVENT_SQL}
            ) ranked
            WHERE rn = 1
            """,  # noqa: S608 compare/age_clause 为常量白名单插值（<,<=/固定子句）
            params,
        ).fetchall()
        isolated = _count_far(duck_con, base, params)
    except duckdb.Error as exc:
        logger.warning("srct eu rows degraded: {}", exc)
        return []
    far_rows.note_isolated(sid, isolated, where="srct_snapshot_rows_asof")
    by_book: dict[str, tuple[float, float, float, str, str]] = {}
    for book, home, draw, away, published, observed in rows:
        if home is None or draw is None or away is None or observed is None:
            continue
        pub_iso = (
            _utc_from_duck(published).isoformat(timespec="seconds")
            if published is not None
            else None
        )
        obs_iso = _utc_from_duck(observed).isoformat(timespec="seconds")
        by_book[str(book)] = (
            float(home),
            float(draw),
            float(away),
            pub_iso or obs_iso,
            obs_iso,
        )
    return pseudo_rows_capped(duck_con, by_book)


def srct_anchor_season_face(duck_con: DuckCon, *, season: str) -> dict[str, Any] | None:
    """
    锚书（cid177）分季入库节奏观察面（票 19 晨检/周报数源；只读只报数）。

    账本 §4.1#7 放宽注记的积累读数：某季锚书轨迹在库场次（DISTINCT sid）
    + 最新观测时刻——S4 有分辨面（corpus as-of 接线后）的数据积累可见性。
    season=语料树 hive 分区键（``silver.season_of``，形 "2026-27"）。
    无行季=空真（n_sids=0、latest=None 不冒充）；视图缺席/查询异常
    None 降级（调用方黄面，不炸晨检/周报）。
    """
    try:
        row = duck_con.execute(
            """
            SELECT COUNT(DISTINCT sid), MAX(observed_at) AT TIME ZONE 'UTC'
            FROM odds_change_event
            WHERE season = ? AND bookmaker_id = ?
            """,
            [season, SRCT_PINNACLE_BOOK],
        ).fetchone()
    except duckdb.Error as exc:
        logger.warning("srct anchor season face degraded: {}", exc)
        return None
    if row is None or row[0] is None:
        return None
    latest = row[1]
    return {
        "season": season,
        "book": SRCT_PINNACLE_BOOK,
        "n_sids": int(row[0]),
        "latest_observed": (
            _utc_from_duck(latest).isoformat(timespec="seconds")
            if latest is not None
            else None
        ),
    }


def _oce_has_season(duck_con: DuckCon) -> bool:
    """Return True when ``odds_change_event`` exposes a Hive ``season`` column."""
    try:
        cols = {
            str(r[0]).lower()
            for r in duck_con.execute("DESCRIBE odds_change_event").fetchall()
        }
        return "season" in cols
    except duckdb.Error:
        return False


_SEASON_START_MONTH = 8


def _season_for_dt(dt: datetime) -> str:
    return (
        f"{dt.year}-{str(dt.year + 1)[-2:]}"
        if dt.month >= _SEASON_START_MONTH
        else f"{dt.year - 1}-{str(dt.year)[-2:]}"
    )


def candidate_seasons_for_kickoffs(
    kickoff_isos: Iterable[str],
    *,
    as_of_iso: str | None = None,
    include_unknown: bool = False,
) -> list[str]:
    """
    Compute Hive ``season`` partition keys covering kickoffs.

    Excludes ``_unknown`` by default when all target kickoffs parse validly;
    includes ``_unknown`` when ``include_unknown=True``, when a target kickoff
    is missing/unparseable, or when no valid season can be inferred.
    """
    seasons: set[str] = {"_unknown"} if include_unknown else set()
    kickoff_list = list(kickoff_isos)
    needs_unknown = False
    for raw in kickoff_list:
        if not raw:
            needs_unknown = True
            continue
        try:
            dt = parse_ts(raw)
        except ValueError:
            needs_unknown = True
            continue
        for delta_days in (-30, 0, 30):
            seasons.add(_season_for_dt(dt + timedelta(days=delta_days)))
    if as_of_iso:
        try:
            as_of_dt = parse_ts(as_of_iso)
        except ValueError:
            needs_unknown = True
        else:
            for delta_days in (-30, 0, 30):
                seasons.add(_season_for_dt(as_of_dt + timedelta(days=delta_days)))
    if needs_unknown or not seasons:
        seasons.add("_unknown")
    return sorted(seasons)


def _has_temp_oce(duck_con: DuckCon) -> bool:
    try:
        duck_con.execute("DESCRIBE temp.main.odds_change_event")
    except duckdb.Error:
        return False
    return True


_PINNED_OCE_COLUMNS: tuple[str, ...] = (
    "sid",
    "bookmaker_id",
    "market",
    "kickoff",
    "published_at",
    "observed_at",
    "first_materialized_at",
    "published_read_at",
    "available_upper_at",
    "identity_confirmed_at",
    "revoked_at",
    "quarantined",
    "source_order",
    "odds_home",
    "odds_draw",
    "odds_away",
    "line",
    "home_water",
    "away_water",
    "season",
)


def _main_oce_columns(duck_con: DuckCon) -> frozenset[str] | None:
    try:
        return frozenset(
            str(r[0]).lower()
            for r in duck_con.execute("DESCRIBE main.odds_change_event").fetchall()
        )
    except duckdb.Error:
        return None


type _OcePinSpec = tuple[frozenset[str], frozenset[str] | None, frozenset[str] | None]
_ACTIVE_OCE_PINS: dict[int, _OcePinSpec] = {}


def _pin_covers(active: _OcePinSpec, requested: _OcePinSpec) -> bool:
    act_sids, act_seasons, act_markets = active
    req_sids, req_seasons, req_markets = requested
    if not (req_sids <= act_sids):
        return False
    if act_seasons is not None and (
        req_seasons is None or not (req_seasons <= act_seasons)
    ):
        return False
    return not (
        act_markets is not None
        and (req_markets is None or not (req_markets <= act_markets))
    )


def _materialize_temp_oce(
    duck_con: DuckCon,
    spec: _OcePinSpec,
    *,
    main_cols: frozenset[str],
) -> None:
    sids_set, seasons_set, markets_set = spec
    projected = [col for col in _PINNED_OCE_COLUMNS if col in main_cols]
    select_list = ", ".join(projected) if projected else "*"
    clauses = ["sid IN (SELECT unnest(?))"]
    params: list[object] = [sorted(sids_set)]
    if seasons_set is not None and "season" in main_cols:
        clauses.append("season IN (SELECT unnest(?))")
        params.append(sorted(seasons_set))
    if markets_set is not None and "market" in main_cols:
        clauses.append("market IN (SELECT unnest(?))")
        params.append(sorted(markets_set))
    where_sql = " AND ".join(clauses)
    duck_con.execute("DROP TABLE IF EXISTS temp.main._oce_pin_staging")
    duck_con.execute(
        f"CREATE TEMP TABLE _oce_pin_staging AS "  # noqa: S608 constant column/clause names only
        f"SELECT {select_list} FROM main.odds_change_event WHERE {where_sql}",
        params,
    )
    duck_con.execute("DROP TABLE IF EXISTS temp.main.odds_change_event")
    duck_con.execute(
        "ALTER TABLE temp.main._oce_pin_staging RENAME TO odds_change_event"
    )


@contextmanager
def pinned_odds_change_events(
    duck_con: DuckCon | None,
    sids: Sequence[str],
    *,
    seasons: Sequence[str] | None = None,
    markets: Sequence[str] | None = None,
) -> Generator[None]:
    """
    Pin ``odds_change_event`` rows for ``sids`` into ``temp`` for single-scan reuse.

    Subset nested calls become zero-cost no-ops; non-subset nested calls re-pin for
    their requested scope and restore the outer pin (or drop ``temp``) on exit.
    """
    req_sids = frozenset(str(s) for s in sids if s)
    if duck_con is None or not req_sids:
        yield
        return
    req_seasons = frozenset(str(s) for s in seasons if s) if seasons else None
    req_markets = frozenset(str(m) for m in markets if m) if markets else None
    req_spec: _OcePinSpec = (req_sids, req_seasons, req_markets)
    con_key = id(duck_con)
    prev_spec = _ACTIVE_OCE_PINS.get(con_key)
    if (
        prev_spec is not None
        and _has_temp_oce(duck_con)
        and _pin_covers(prev_spec, req_spec)
    ):
        yield
        return

    changed_here = False
    main_cols: frozenset[str] = frozenset()
    try:
        if _has_temp_oce(duck_con):
            duck_con.execute("DROP TABLE IF EXISTS temp.main.odds_change_event")
        found_cols = _main_oce_columns(duck_con)
        if found_cols is not None:
            main_cols = found_cols
            _materialize_temp_oce(duck_con, req_spec, main_cols=main_cols)
            _ACTIVE_OCE_PINS[con_key] = req_spec
            changed_here = True
    except duckdb.Error as exc:
        logger.warning("pin odds_change_event skipped: {}", exc)
        _ACTIVE_OCE_PINS.pop(con_key, None)
    try:
        yield
    finally:
        if changed_here:
            with contextlib.suppress(duckdb.Error):
                if prev_spec is not None:
                    duck_con.execute("DROP TABLE IF EXISTS temp.main.odds_change_event")
                    _materialize_temp_oce(duck_con, prev_spec, main_cols=main_cols)
                    _ACTIVE_OCE_PINS[con_key] = prev_spec
                else:
                    duck_con.execute("DROP TABLE IF EXISTS temp.main.odds_change_event")
                    _ACTIVE_OCE_PINS.pop(con_key, None)


def jc_last_move_map_asof(
    conn: sqlite3.Connection,
    fixture_ids: Sequence[int],
    as_of: str,
) -> dict[int, str]:
    """Batch-fetch latest sporttery HAD ``captured_at`` per fixture as of ``as_of``."""
    ids = sorted({int(fid) for fid in fixture_ids})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT fixture_id, MAX(captured_at) AS last_move
        FROM odds_snapshots
        WHERE fixture_id IN ({placeholders})
          AND market_code = 'had'
          AND source = 'sporttery'
          AND COALESCE(observed_at, captured_at) <= ?
        GROUP BY fixture_id
        """,  # noqa: S608 placeholders are generated "?" only
        (*ids, as_of),
    ).fetchall()
    return {
        int(row["fixture_id"]): str(row["last_move"])
        for row in rows
        if row["last_move"] is not None
    }


def srct_anchor_triplets_at_cutoffs(
    duck_con: DuckCon,
    requests: list[tuple[str, tuple[datetime, ...]]],
    *,
    source_clock_research: bool = False,
    seasons: Sequence[str] | None = None,
) -> list[list[tuple[float, float, float] | None]]:
    """
    源T 1x2 锚书三向多切点批查（misprice 票 03 临场态投影读口）。

    逐请求条目 (sid, 切点元组) 取 ``published_at`` ≤ 各切点的锚书（cid177）
    末价三向（并列按 source_order 决胜）。默认还要求本机已收讫，
    显式源端研究才可对照 gold B 级切片。两者均非 A 级完整凭证。
    返回按请求序对齐的三向列表，无价切点
    None。同 sid 多条（共享链不同开球时刻——correctness F1）逐条各窗，
    不合并。查询异常降级为逐请求空列表（调用面让位，序对齐不变）。远期行
    读侧隔离（:mod:`goalx_backend.data.far_rows`），逐请求记到 sid 名下。

    ponytail: 切点元数逐请求统一（混合元数 ValueError——调用方 bug
    fail-loud）；sid 无索引全扫，今日页量级批查秒内（单查先例同）。
    """
    if not requests:
        return []
    arity = len(requests[0][1])
    if any(len(cuts) != arity for _sid, cuts in requests):
        raise ValueError("切点元数不齐：逐请求须传同形切点元组")
    cols = ", ".join(f"c{i}" for i in range(arity))
    values = ", ".join(["(?, ?" + ", ?" * arity + ")"] * len(requests))
    arg_max_expr = (
        "arg_max(struct_pack(h := e.odds_home, d := e.odds_draw, a := e.odds_away),"
        " struct_pack(t := epoch_ms(e.published_at), o := e.source_order))"
    )
    selects = ", ".join(
        f"{arg_max_expr} FILTER (WHERE e.published_at <= b.c{i} "
        + ("" if source_clock_research else f"AND e.observed_at <= b.c{i}")
        + f") AS q{i}"
        for i in range(arity)
    )
    season_list = sorted({str(s) for s in seasons if s}) if seasons else []
    use_season = bool(season_list) and _oce_has_season(duck_con)
    season_clause = "AND e.season IN (SELECT unnest(?))" if use_season else ""
    params: list[object] = []
    for rid, (sid, cuts) in enumerate(requests):
        params.append(rid)
        params.append(sid)
        params.extend(cuts)
    params.extend((SRCT_MARKET, SRCT_PINNACLE_BOOK))
    if use_season:
        params.append(season_list)
    try:
        rows = duck_con.execute(
            f"""
            WITH bounds(rid, sid, {cols}) AS (VALUES {values})
            SELECT b.rid, {selects}
            FROM odds_change_event e
            JOIN bounds b ON b.sid = e.sid
            WHERE e.market = ? AND e.bookmaker_id = ?
              {season_clause}
              AND NOT {far_rows.FAR_EVENT_SQL}
            GROUP BY b.rid
            """,  # noqa: S608 列名/占位=行集形状推导，值全参数绑定
            params,
        ).fetchall()
        isolated = duck_con.execute(
            f"""
            WITH bounds(rid, sid, {cols}) AS (VALUES {values})
            SELECT b.sid, count(*)
            FROM odds_change_event e
            JOIN bounds b ON b.sid = e.sid
            WHERE e.market = ? AND e.bookmaker_id = ?
              {season_clause}
              AND {far_rows.FAR_EVENT_SQL}
            GROUP BY b.sid
            """,  # noqa: S608 同上
            params,
        ).fetchall()
    except duckdb.Error as exc:
        logger.warning("srct 锚书切片批查降级: {}", exc)
        return [[] for _ in requests]
    for sid, count in isolated:
        far_rows.note_isolated(str(sid), int(count), where="srct_anchor_triplets")
    by_rid: dict[int, list[tuple[float, float, float] | None]] = {}
    for row in rows:
        triplets: list[tuple[float, float, float] | None] = []
        for i in range(arity):
            q = row[1 + i]
            triplets.append(
                None
                if q is None or q["h"] is None or q["d"] is None or q["a"] is None
                else (float(q["h"]), float(q["d"]), float(q["a"]))
            )
        by_rid[int(row[0])] = triplets
    return [by_rid.get(rid, [None] * arity) for rid in range(len(requests))]


def _parse_cutoff_requests(
    requests: Sequence[tuple[str, str]],
    max_age_seconds: float | None,
) -> tuple[list[int], list[str], list[datetime], list[datetime]]:
    rids: list[int] = []
    sids: list[str] = []
    cutoffs: list[datetime] = []
    floors: list[datetime] = []
    for rid, (sid, raw_as_of) in enumerate(requests):
        try:
            cutoff = parse_ts(raw_as_of)
        except ValueError:
            logger.warning("srct cutoff rows: as_of invalid, skipped: {!r}", raw_as_of)
            continue
        rids.append(rid)
        sids.append(str(sid))
        cutoffs.append(cutoff)
        if max_age_seconds is not None:
            floors.append(cutoff - timedelta(seconds=max_age_seconds))
    return rids, sids, cutoffs, floors


def srct_snapshot_rows_at_cutoffs(
    duck_con: DuckCon,
    requests: Sequence[tuple[str, str]],
    *,
    max_age_seconds: float | None = None,
    seasons: Sequence[str] | None = None,
) -> list[list[SnapshotRow]]:
    """Batch-fetch per-request ``(sid, as_of)`` 1X2 snapshots in one DuckDB scan."""
    rids, sids, cutoffs, floors = _parse_cutoff_requests(requests, max_age_seconds)
    if not rids:
        return [[] for _ in requests]
    season_list = sorted({str(s) for s in seasons if s}) if seasons else []
    use_season = bool(season_list) and _oce_has_season(duck_con)
    season_clause = "AND e.season IN (SELECT unnest(?))" if use_season else ""
    if max_age_seconds is not None:
        cut_subquery = (
            "SELECT unnest(?) AS rid, unnest(?) AS sid, "
            "unnest(?) AS cutoff_ts, unnest(?) AS floor_ts"
        )
        floor_clause = "AND e.observed_at >= cut.floor_ts"
        params: list[object] = [rids, sids, cutoffs, floors, SRCT_MARKET]
    else:
        cut_subquery = (
            "SELECT unnest(?) AS rid, unnest(?) AS sid, unnest(?) AS cutoff_ts"
        )
        floor_clause = ""
        params = [rids, sids, cutoffs, SRCT_MARKET]
    if use_season:
        params.append(season_list)
    try:
        rows = duck_con.execute(
            f"""
            SELECT rid, sid, bookmaker_id, odds_home, odds_draw, odds_away,
                   published_at AT TIME ZONE 'UTC',
                   observed_at AT TIME ZONE 'UTC'
            FROM (
                SELECT cut.rid, e.sid, e.bookmaker_id,
                       e.odds_home, e.odds_draw, e.odds_away,
                       e.published_at, e.observed_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY cut.rid, e.bookmaker_id
                           ORDER BY e.published_at DESC NULLS LAST,
                                    e.observed_at DESC NULLS LAST,
                                    e.source_order DESC NULLS LAST
                       ) AS rn
                FROM odds_change_event e
                JOIN (
                    {cut_subquery}
                ) cut ON cut.sid = e.sid
                WHERE e.market = ?
                  AND e.observed_at <= cut.cutoff_ts
                  AND (e.published_at IS NULL OR e.published_at <= cut.cutoff_ts)
                  {floor_clause}
                  {season_clause}
                  AND NOT {far_rows.FAR_EVENT_SQL}
            ) ranked
            WHERE rn = 1
            """,  # noqa: S608 constant clauses only; values parameterized
            params,
        ).fetchall()
        isolated = duck_con.execute(
            f"""
            SELECT e.sid, count(*)
            FROM odds_change_event e
            JOIN (
                {cut_subquery}
            ) cut ON cut.sid = e.sid
            WHERE e.market = ?
              AND e.observed_at <= cut.cutoff_ts
                  AND (e.published_at IS NULL OR e.published_at <= cut.cutoff_ts)
              {floor_clause}
              {season_clause}
              AND {far_rows.FAR_EVENT_SQL}
            GROUP BY e.sid
            """,  # noqa: S608 constant clauses only; values parameterized
            params,
        ).fetchall()
    except duckdb.Error as exc:
        logger.warning("srct cutoff batch rows degraded: {}", exc)
        return [[] for _ in requests]
    for iso_sid, count in isolated:
        far_rows.note_isolated(
            str(iso_sid), int(count), where="srct_snapshot_rows_at_cutoffs"
        )
    by_rid: dict[int, dict[str, tuple[float, float, float, str, str]]] = {}
    for rid, _sid, book, home, draw, away, published, observed in rows:
        if home is None or draw is None or away is None or observed is None:
            continue
        pub_iso = (
            _utc_from_duck(published).isoformat(timespec="seconds")
            if published is not None
            else None
        )
        obs_iso = _utc_from_duck(observed).isoformat(timespec="seconds")
        by_rid.setdefault(int(rid), {})[str(book)] = (
            float(home),
            float(draw),
            float(away),
            pub_iso or obs_iso,
            obs_iso,
        )
    return [
        pseudo_rows_capped(duck_con, by_rid[rid]) if rid in by_rid else []
        for rid in range(len(requests))
    ]


def srct_snapshot_rows_bulk(
    duck_con: DuckCon,
    sids: list[str],
    as_of: str,
    *,
    on_error: Callable[[str], None] | None = None,
    seasons: Sequence[str] | None = None,
) -> dict[str, list[SnapshotRow]]:
    """
    Bulk 版 :func:`srct_snapshot_rows_asof`（odds-read-switch 票 05 批查）。

    一次 SQL 取多 sid 的逐书 as-of 最新三向（今日页 28 场×4 查 → 1 批查）。
    书集截断逐 sid 独立同规（top-N 覆盖、cid177 豁免、维度滞后降级
    保全量）；空 sid 集或 corpus 异常返回空 dict。

    ``on_error`` 给定时，corpus 读失败的原因除了告警还交给它——调用方要区分
    「读不出」（空≠无）与「确实没有」时用它把降级具名带出。远期行读侧隔离
    （:mod:`goalx_backend.data.far_rows`），逐 sid 记账。
    """
    if not sids:
        return {}
    cutoff = parse_ts(as_of)
    season_list = sorted({str(s) for s in seasons if s}) if seasons else []
    use_season = bool(season_list) and _oce_has_season(duck_con)
    season_clause = "AND season IN (SELECT unnest(?))" if use_season else ""
    base = (
        "sid IN (SELECT unnest(?)) AND market = ? AND observed_at <= ? "
        f"AND (published_at IS NULL OR published_at <= ?) {season_clause}"
    )
    params: list[object] = [sids, SRCT_MARKET, cutoff, cutoff]
    if use_season:
        params.append(season_list)
    try:
        rows = duck_con.execute(
            f"""
            SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away,
                   published_at AT TIME ZONE 'UTC',
                   observed_at AT TIME ZONE 'UTC'
            FROM (
                SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away,
                       published_at, observed_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY sid, bookmaker_id
                           ORDER BY published_at DESC NULLS LAST,
                                    observed_at DESC NULLS LAST,
                                    source_order DESC NULLS LAST
                       ) AS rn
                FROM odds_change_event
                WHERE {base} AND NOT {far_rows.FAR_EVENT_SQL}
            ) ranked
            WHERE rn = 1
            """,  # noqa: S608 base=模块内常量拼装的筛选子句，值全参数绑定
            params,
        ).fetchall()
        isolated = duck_con.execute(
            f"""
            SELECT sid, count(*) FROM odds_change_event
            WHERE {base} AND {far_rows.FAR_EVENT_SQL}
            GROUP BY sid
            """,  # noqa: S608 同上
            params,
        ).fetchall()
    except duckdb.Error as exc:
        logger.warning("srct eu bulk rows degraded: {}", exc)
        if on_error is not None:
            on_error(f"srct eu bulk rows: {exc}")
        return {}
    for isolated_sid, count in isolated:
        far_rows.note_isolated(
            str(isolated_sid), int(count), where="srct_snapshot_rows_bulk"
        )
    by_sid: dict[str, dict[str, tuple[float, float, float, str, str]]] = {}
    for sid, book, home, draw, away, published, observed in rows:
        if home is None or draw is None or away is None or observed is None:
            continue
        pub_iso = (
            _utc_from_duck(published).isoformat(timespec="seconds")
            if published is not None
            else None
        )
        obs_iso = _utc_from_duck(observed).isoformat(timespec="seconds")
        by_sid.setdefault(str(sid), {})[str(book)] = (
            float(home),
            float(draw),
            float(away),
            pub_iso or obs_iso,
            obs_iso,
        )
    return {
        sid: rows_of_books(_cap_srct_books(duck_con, by_book))
        for sid, by_book in by_sid.items()
    }


def pseudo_rows_capped(
    duck_con: DuckCon, by_book: dict[str, tuple[float, float, float, str, str]]
) -> list[SnapshotRow]:
    """Corpus 逐书三向 → 书集截断 + 伪快照行（silver 读桥与 ingest.srct_asof 共用）。"""
    return rows_of_books(_cap_srct_books(duck_con, by_book))


def rows_of_books(
    books: dict[str, tuple[float, float, float, str, str]],
) -> list[SnapshotRow]:
    """
    逐书三向 → 伪快照行（单/批两桥共用；``books_of_rows`` 的逆）。

    也是 ``rows=`` 注入缝可用的形态：读口实际读到的行先存成紧凑证据形
    （冻结基准的 ``evidence`` 列），重放时由此还原回同一批行。
    """
    pseudo: list[SnapshotRow] = []
    for seq, (book, (h, d, a, source_time, observed_iso)) in enumerate(
        sorted(books.items())
    ):
        for sel, price in zip(SELECTIONS, (h, d, a), strict=True):
            pseudo.append(
                {
                    "id": seq,
                    "source": book,
                    "selection_code": sel,
                    "odds": price,
                    "captured_at": source_time,
                    "observed_at": observed_iso,
                    "source_updated_at": source_time,
                }
            )
    return pseudo


def books_of_rows(
    rows: Sequence[SnapshotRow],
) -> dict[str, tuple[float, float, float, str, str]]:
    """
    伪快照行 → 逐书 ``[主, 平, 客, 源发布时刻, 本机收到时刻]``（``rows_of_books`` 逆）。

    读口实际读到的行存成紧凑证据形（冻结基准的 ``evidence`` 列），重放时
    ``rows_of_books`` 还原回同一批行——同一锚重新得到同一价格。三向不全的书
    剔除。
    """
    by_book: dict[str, dict[str, tuple[float, str, str]]] = {}
    for row in rows:
        by_book.setdefault(str(row["source"]), {})[str(row["selection_code"])] = (
            float(row["odds"]),
            str(row["captured_at"]),
            str(row["observed_at"]),
        )
    return {
        book: (sel["h"][0], sel["d"][0], sel["a"][0], sel["h"][1], sel["h"][2])
        for book, sel in by_book.items()
        if set(sel) == set(SELECTIONS)
    }


# 维度覆盖缓存（票 05 性能）：08:10 全量重建前覆盖数不变，10min TTL
# 足够新鲜；进程内多线程共享（API 线程池/拍班子进程各自一份），无锁——
# 过期重填走整只 rebond（新实例一次换入），读者要么旧整只要么新整只
_DIM_TTL_SECONDS = 600.0


@dataclass
class _DimCache:
    """进程内维度缓存（整只换入：count/name 表 + 取数时刻）。"""

    counts: dict[str, int] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    at: float = 0.0


_dim_cache = _DimCache()


def _dim_tables(duck_con: DuckCon) -> tuple[dict[str, int], dict[str, str]]:
    """维度表：book→覆盖数与 book→显示名（TTL 缓存；异常降级空表）。"""
    global _dim_cache  # noqa: PLW0603 整只 rebond：线程池并发读者无锁见整只快照
    now = time.monotonic()
    if _dim_cache.counts and now - _dim_cache.at < _DIM_TTL_SECONDS:
        return _dim_cache.counts, _dim_cache.names
    try:
        rows = duck_con.execute(
            "SELECT bookmaker_id, match_count, name_en FROM bookmaker"
        ).fetchall()
    except duckdb.Error as exc:
        logger.warning("srct dim ranking degraded: {}", exc)
        return {}, {}
    fresh = _DimCache(
        counts={str(b): int(c) for b, c, _ in rows},
        names={str(b): str(n) for b, _, n in rows if n},
        at=now,
    )
    _dim_cache = fresh  # 整只 rebond：并发读者见旧整只或新整只，无撕裂
    return fresh.counts, fresh.names


def _dim_match_counts(duck_con: DuckCon) -> dict[str, int]:
    """Bookmaker 维度 book→覆盖数（书集截断用）。"""
    return _dim_tables(duck_con)[0]


def book_display_names(
    duck_con: DuckCon | None, sources: Iterable[str]
) -> dict[str, str]:
    """
    书商显示名（bookmaker 字典 name_en；srct: 前缀源才有行）。

    无名（撤采锚留空）/legacy ``odds_api:*`` 源不返回——展示侧回退 cid。
    2026-11-06 书商名展示解禁后研究页直名显示的唯一出处。
    """
    if duck_con is None:  # corpus 缺席降级（reader 派发 None）→ 回退 cid
        return {}
    _, names = _dim_tables(duck_con)
    return {s: names[s] for s in sources if s in names}


def _cap_srct_books(
    duck_con: DuckCon, by_book: dict[str, tuple[float, float, float, str, str]]
) -> dict[str, tuple[float, float, float, str, str]]:
    """书集截断：bookmaker 维度全局覆盖 top-N；cid177 主锚豁免不截。"""
    if len(by_book) <= SRCT_EU_BOOK_CAP:
        return by_book
    dim = _dim_match_counts(duck_con)
    if not dim:
        # 维度整体缺席/查询异常 → 覆盖排序无据，降级保全量（F3 空表塌缩
        # 防线）。部分缺席属常态——odds 流书数 > 维度全量覆盖面，缺者按
        # 覆盖 0 排尾部参与截断，不触发保全量
        logger.warning(
            "srct book cap: dim unavailable, keeping all {} books", len(by_book)
        )
        return by_book
    keep: set[str] = {SRCT_PINNACLE_BOOK} & set(by_book)
    ranked = sorted(by_book, key=lambda book: (-dim.get(book, 0), book))
    for book in ranked:
        if len(keep) >= SRCT_EU_BOOK_CAP:
            break
        keep.add(book)
    return {book: by_book[book] for book in sorted(keep)}


def _eu_rows_asof(  # noqa: PLR0913 行源接缝集随 as-of/源切换口径累加；票 07 起 reader 为主入口，本缝留 rows= 批量/重放用户
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    duck_con: DuckCon | None,
    sid: str | None = None,
    purpose: str | None = None,
    exclusive: bool = False,
    max_age_seconds: float | None = None,
) -> list[SnapshotRow]:
    """
    EU 行源统一分发（odds-read-switch 票 02）。

    ``duck_con``+``sid`` 双给 → corpus 桥（as-of 已过滤，**corpus 唯一
    真值，空即空不回退**——防历史评测口径混源）；sid 由调用方经
    ``mapping.srct_sid_for_fixture_strict`` 解析后传入（票 75 先例：本模块不
    依赖 mapping，分层契约钉死）。缺任一 → legacy odds_snapshots（单测/
    演示/9-25 前历史行，行未过滤由调用方体过滤）。purpose 行（closing
    等 odds_api 专用语义）不走 corpus。
    """
    if duck_con is not None and sid is not None and purpose is None:
        return srct_snapshot_rows_asof(
            duck_con,
            sid,
            as_of,
            max_age_seconds=max_age_seconds,
            exclusive=exclusive,
        )
    return had_snapshot_rows(conn, fixture_id, purpose=purpose)


def books_complete_asof(  # noqa: PLR0913 票35 接缝集随 as-of/源切换/配对窗口累加；票 07 起 reader 为主入口（rows= 批量用户留此）
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    market_code: str = "had",
    purpose: str | None = None,
    exclusive: bool = False,
    max_age_seconds: float | None = None,
    per_book_window: bool = False,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
) -> dict[str, dict[str, float]]:
    """
    as_of 时点可用的各 book 完整三向最新报价（本包统一的报价读取口径）。

    行源（odds-read-switch 票 02）：``duck_con`` 给定且有 srct 链 →
    corpus 源T 逐书 as-of；否则 legacy odds_snapshots（odds_api 历史/
    单测/演示口径）。资格按行判定：观测时间（旧行按源解释）须不晚于
    as_of（exclusive=True 时严格早于）；给 max_age_seconds 时还须不早于
    as_of − 该窗。每 book 按 captured_at 取各选项最新行，三向不完整的
    book 剔除。

    票 07 per_book_window=True：max_age_seconds 改按「该 book 入选各选项
    最新行的最大观测时间」判定（配对语义，haircut 历史口径）——不逐行
    截断，先选最新再验窗；收编 evaluation/haircut 私有副本。
    """
    source_rows: list[SnapshotRow] = (
        rows
        if rows is not None
        else _eu_rows_asof(
            conn,
            fixture_id,
            as_of,
            duck_con=duck_con,
            sid=sid,
            purpose=purpose,
            exclusive=exclusive,
            max_age_seconds=None if per_book_window else max_age_seconds,
        )
    )
    by_book: dict[str, list[SnapshotRow]] = {}
    for row in source_rows:
        observed = effective_observed_at(row)
        if observed is None:
            continue
        if (observed >= as_of) if exclusive else (observed > as_of):
            continue
        if (
            not per_book_window
            and max_age_seconds is not None
            and seconds_between(as_of, observed) > max_age_seconds
        ):
            continue
        by_book.setdefault(str(row["source"]), []).append(row)
    books: dict[str, dict[str, float]] = {}
    for book, book_rows in by_book.items():
        latest = latest_per_selection(book_rows)
        if set(latest) != set(SELECTIONS):
            continue
        if per_book_window and max_age_seconds is not None:
            newest_observed = max(
                observed
                for observed in (effective_observed_at(r) for r in latest.values())
                if observed is not None
            )
            if seconds_between(as_of, newest_observed) > max_age_seconds:
                continue
        books[book] = {sel: float(r["odds"]) for sel, r in latest.items()}
    return books


def eu_consensus_asof(
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    market_code: str = "had",
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
) -> dict[str, float] | None:
    """
    as_of 前最新欧赔完整三向共识的 Shin 概率（评分基准，非成交口径）。

    rows=调用方注入行（票 04：历史时点青铜重放行经 ingest.srct_asof
    产出后由此进入共识；缺省走 duck/sid corpus 或 legacy 行源）。
    """
    books = books_complete_asof(
        conn,
        fixture_id,
        as_of,
        market_code=market_code,
        duck_con=duck_con,
        sid=sid,
        rows=rows,
    )
    if not books:
        return None
    consensus = om.consensus_odds(
        [{b: books[b][s] for b in sorted(books)} for s in SELECTIONS]
    )
    if consensus is None:
        return None
    probs = om.shin_implied(consensus)
    return dict(zip(SELECTIONS, probs, strict=True))


def eu_book_odds(
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
) -> dict[str, dict[str, float]]:
    """
    Latest per-book odds for a fixture: ``selection -> {book: odds}``.

    自 fixtures.py 迁入（odds-read-switch 票 02：欧赔读 SQL 归本包单一
    出处）。行源同 ``_eu_rows_asof``——corpus 有链走源T，否则 legacy
    ``odds_api:%``（as_of 取当下，不限年龄=「最新已知」口径不变）。
    """
    source_rows: list[SnapshotRow] = (
        rows
        if rows is not None
        else _eu_rows_asof(conn, fixture_id, utc_now_iso(), duck_con=duck_con, sid=sid)
    )
    latest: dict[str, dict[str, tuple[str, float]]] = {}
    for row in source_rows:
        sel = str(row["selection_code"])
        book = str(row["source"])
        latest.setdefault(sel, {})[book] = (str(row["captured_at"]), float(row["odds"]))
    return {
        sel: {book: captured[1] for book, captured in books.items()}
        for sel, books in latest.items()
    }


def eu_book_quotes(
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    as_of: str | None = None,
) -> dict[str, dict[str, tuple[float, str]]]:
    """
    Latest per-book quotes with capture time: ``book -> {selection: (odds, at)}``.

    工作台 v2 票 02（研究页逐书赔率明细）；行源/迁入同 :func:`eu_book_odds`，
    ``(fixture, market, book, selection)`` 取最新一条；传入 ``as_of`` 时严守 PIT。
    """
    cutoff = as_of if as_of is not None else utc_now_iso()
    rows = _eu_rows_asof(conn, fixture_id, cutoff, duck_con=duck_con, sid=sid)
    latest: dict[str, dict[str, tuple[float, str]]] = {}
    for row in rows:
        obs = effective_observed_at(row)
        if as_of is not None and obs is not None and obs > cutoff:
            continue
        book = str(row["source"])
        latest.setdefault(book, {})[str(row["selection_code"])] = (
            float(row["odds"]),
            str(row["captured_at"]),
        )
    return latest


def _srct_open_quotes_from_duck(
    duck_con: DuckCon, sid: str, cutoff: str
) -> dict[str, dict[str, float]]:
    try:
        cutoff_dt = parse_ts(cutoff)
        rows = duck_con.execute(
            f"""
            SELECT bookmaker_id, odds_home, odds_draw, odds_away, snap_cnt
            FROM (
                SELECT bookmaker_id, odds_home, odds_draw, odds_away,
                       COUNT(*) OVER (PARTITION BY bookmaker_id) AS snap_cnt,
                       ROW_NUMBER() OVER (
                           PARTITION BY bookmaker_id
                           ORDER BY published_at ASC NULLS LAST,
                                    observed_at ASC NULLS LAST,
                                    source_order ASC NULLS LAST
                       ) AS rn
                FROM odds_change_event
                WHERE sid = ? AND market = ? AND observed_at <= ?
                  AND (published_at IS NULL OR published_at <= ?)
                  AND NOT {far_rows.FAR_EVENT_SQL}
            ) ranked
            WHERE rn = 1 AND snap_cnt >= 2
            """,  # noqa: S608 FAR_EVENT_SQL 为模块内固定谓词常量
            [sid, SRCT_MARKET, cutoff_dt, cutoff_dt],
        ).fetchall()
    except duckdb.Error:
        return {}
    opened: dict[str, dict[str, float]] = {}
    for book_id, home, draw, away, _cnt in rows:
        if home is None or draw is None or away is None:
            continue
        opened[f"srct:{SRCT_MARKET}:{book_id}"] = {
            "h": float(home),
            "d": float(draw),
            "a": float(away),
        }
    return opened


def eu_book_open_quotes(
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    as_of: str | None = None,
) -> dict[str, dict[str, float]]:
    """
    Earliest per-book opening quotes backed by >=2 observations as-of cutoff.

    WC-02: 仅当某书商在 ``as_of`` 前存在早于当前快照的历史初盘记录时才返回初盘三向，
    单快照书商绝不伪造初盘与变赔箭头。
    """
    cutoff = as_of if as_of is not None else utc_now_iso()
    if duck_con is not None and sid is not None:
        opened = _srct_open_quotes_from_duck(duck_con, sid, cutoff)
        if opened:
            return opened

    raw_rows = had_snapshot_rows(conn, fixture_id)
    first_seen: dict[str, dict[str, tuple[float, str]]] = {}
    counts: dict[str, dict[str, int]] = {}
    for row in raw_rows:
        obs = effective_observed_at(row)
        if obs is not None and obs > cutoff:
            continue
        book = str(row["source"])
        sel = str(row["selection_code"])
        counts.setdefault(book, {})[sel] = counts.get(book, {}).get(sel, 0) + 1
        if sel not in first_seen.setdefault(book, {}):
            first_seen[book][sel] = (float(row["odds"]), str(row["captured_at"]))

    result: dict[str, dict[str, float]] = {}
    for book, sels in first_seen.items():
        if max(counts.get(book, {}).values(), default=0) >= 2:  # noqa: PLR2004
            result[book] = {sel: val[0] for sel, val in sels.items()}
    return result


def market_rows_with_competition(
    conn: sqlite3.Connection, *, market_code: str = "had"
) -> list[sqlite3.Row]:
    """
    全量比赛的市场快照行（sporttery + odds_api），带联赛名。

    haircut 批量配对用；按 captured_at,id 稳定排序。
    """
    # business_date 列（odds-read-switch 票 05）：haircut 分代口径的切换键
    return conn.execute(
        """
        SELECT f.id AS fixture_id, c.name AS competition,
               s.id AS id, s.selection_code, s.source, s.odds, s.captured_at,
               s.observed_at, s.source_updated_at,
               (SELECT MAX(mc.business_date) FROM match_codes mc
                WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
               ) AS business_date
        FROM odds_snapshots s
        JOIN fixtures f ON f.id = s.fixture_id
        JOIN competitions c ON c.id = f.competition_id
        WHERE s.market_code = ?
          AND (s.source = 'sporttery' OR s.source LIKE 'odds_api:%')
        ORDER BY s.captured_at, s.id
        """,
        (market_code,),
    ).fetchall()


class _UnsetSaleAnchor:
    pass


_UNSET_SALE_ANCHOR = _UnsetSaleAnchor()


def adjudicate_had_quote(  # noqa: PLR0913 判定接缝集随 as-of/源切换/批量预取累加；票 07 起 reader 为主入口（rows= 批量用户留此）
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    freshness_seconds: float = DEFAULT_FRESHNESS_SECONDS,
    max_pair_gap_seconds: float = DEFAULT_PAIR_GAP_SECONDS,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
    sale_anchor: str | None | _UnsetSaleAnchor = _UNSET_SALE_ANCHOR,
) -> HadQuoteVerdict:
    """
    判定某时点 had 报价是否可作正式候选依据。

    status=valid 仅表示「报价证据链完整且新鲜」；single_eligible 单独
    返回——单关正式候选还须它为 True，未知即拒绝（票 35 验收 4）。
    """
    fixture = fx_store.get_fixture(conn, fixture_id)
    kickoff = str(fixture["kickoff_utc"]) if fixture else None
    verdict = HadQuoteVerdict(
        fixture_id=fixture_id, as_of=as_of, kickoff_utc=kickoff or ""
    )
    if fixture is None:
        verdict.reject("fixture_not_found")
        return verdict
    if parse_ts(as_of) >= parse_ts(kickoff or ""):
        verdict.reject("kickoff_passed")
        return verdict

    sale = fx_store.latest_sale_status_asof(conn, fixture_id, "had", as_of)
    if sale is None:
        verdict.mark_unknown("sale_status_unknown")
    else:
        verdict.sale_state = str(sale["sale_state"])
        # 时钟③销售状态最近确认（票 08：只记录展示，不参与判定）
        verdict.sale_observed_at = str(sale["observed_at"])
        verdict.sale_age_seconds = seconds_between(as_of, verdict.sale_observed_at)
        if sale["sale_state"] == "stopped":
            verdict.reject("sale_stopped")
            return verdict
        if sale["sale_state"] == "not_on_sale":
            # 票 09：未开售≠停售≠未知——不可购同样短路，但归因独立。
            # 窗相位自算（sale-window 票 01）：窗外=相位事实（全场未开售），
            # 窗内仍未开售才是场次级归因。
            resolved_anchor = (
                fx_store.sale_window_anchor_for(conn, as_of)
                if isinstance(sale_anchor, _UnsetSaleAnchor)
                else sale_anchor
            )
            phase = fx_store.sale_window_phase(as_of, anchor=resolved_anchor)
            verdict.reject(fx_store.not_on_sale_reject_reason(phase))
            return verdict
        if sale["sale_state"] == "unknown":
            verdict.mark_unknown("sale_status_unknown_value")
        if sale["single_eligible"] is not None:
            verdict.single_eligible = bool(sale["single_eligible"])
        else:
            verdict.mark_unknown("single_eligibility_unknown")

    _adjudicate_jc(conn, verdict, as_of, freshness_seconds)
    if verdict.status == REJECTED:
        return verdict
    _adjudicate_eu(
        conn,
        verdict,
        as_of,
        max_pair_gap_seconds=max_pair_gap_seconds,
        duck_con=duck_con,
        sid=sid,
        rows=rows,
    )
    return verdict


class QuoteBinding(NamedTuple):
    """一选项的服务器报价绑定（含内容寻址观测凭证）。"""

    snapshot_id: int
    odds: float
    observed_at: str
    observation_sha256: str | None = None
    quote_source: str | None = None
    quote_observed_at: str | None = None


@dataclass(frozen=True)
class ResolvedQuoteEvidence:
    """内容寻址（或历史行 snapshot_id 回退）解析得到的锁价原始证据。"""

    snapshot_id: int
    odds: float
    source: str
    observed_at: str | None
    observation_sha256: str | None
    resolution: Literal["content_address", "snapshot_id_fallback"]
    fixture_id: int
    market_code: str
    selection_code: str
    goal_line: float | None = None


def _parse_goal_line_meta(raw_meta: object) -> float | None:
    if not raw_meta:
        return None
    import json  # noqa: PLC0415

    try:
        parsed = json.loads(str(raw_meta))
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    raw = parsed.get("goal_line")
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _row_field(row: SnapshotRow, name: str) -> object:
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except (KeyError, IndexError):
        return None


def latest_jc_had_rows(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> tuple[dict[str, SnapshotRow], str | None]:
    """
    as_of 前可证的每选项最新 sporttery had 快照行（判定与价绑定的共同核）。

    返回 ``(selection → 行, 拿不到三向齐全的原因)``；原因为空即三向齐
    （原因口径与 _adjudicate_jc 既有 reasons 一致，供其分层降级）。
    """
    if table_exists(conn, "quote_observations"):
        rows = conn.execute(
            """
            SELECT o.*,
                   qo.raw_sha256 AS observation_sha256,
                   qo.observed_at AS quote_obs_observed_at
            FROM odds_snapshots o
            LEFT JOIN quote_observations qo ON qo.id = o.observation_id
            WHERE o.fixture_id = ? AND o.market_code = 'had' AND o.source = 'sporttery'
            ORDER BY o.captured_at, o.id
            """,
            (fixture_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM odds_snapshots
            WHERE fixture_id = ? AND market_code = 'had' AND source = 'sporttery'
            ORDER BY captured_at, id
            """,
            (fixture_id,),
        ).fetchall()
    if not rows:
        return {}, "jc_no_quote"
    eligible = [r for r in rows if (t := effective_observed_at(r)) and t <= as_of]
    if not eligible:
        # 有报价但无法证明 as_of 前已观测（含旧行 observed_at 未知）
        return {}, "jc_observed_at_unknown"
    latest = latest_per_selection(eligible)
    if set(latest) != set(SELECTIONS):
        return {}, "jc_three_way_incomplete"
    return latest, None


FIXED_ODDS_MARKETS: frozenset[str] = frozenset({"had", "hhad", "crs", "ttg", "hafu"})
_GOAL_LINE_TOL = 1e-6


def _row_to_quote_binding(row: SnapshotRow) -> QuoteBinding:
    obs_at = str(effective_observed_at(row))
    raw_sha = _row_field(row, "observation_sha256")
    raw_src = _row_field(row, "source")
    raw_qo_obs = _row_field(row, "quote_obs_observed_at")
    return QuoteBinding(
        snapshot_id=int(row["id"]),
        odds=float(row["odds"]),
        observed_at=obs_at,
        observation_sha256=str(raw_sha) if raw_sha else None,
        quote_source=str(raw_src) if raw_src else None,
        quote_observed_at=str(raw_qo_obs) if raw_qo_obs else obs_at,
    )


def had_quote_binding(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> dict[str, QuoteBinding] | None:
    """
    当前有效 had 三向报价绑定：每选项携带快照行 id、赔率、观测时刻及内容寻址凭证。

    None=无法绑定（无报价/观测时点不可证/三向不齐）——调用方按
    "手工研究假设"降级，不得当系统验证价。
    """
    latest, _reason = latest_jc_had_rows(conn, fixture_id, as_of)
    if not latest:
        return None
    return {sel: _row_to_quote_binding(row) for sel, row in latest.items()}


def _query_selection_snapshots(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    selection_code: str,
    source: str,
) -> list[SnapshotRow]:
    if table_exists(conn, "quote_observations"):
        return conn.execute(
            """
            SELECT o.*,
                   qo.raw_sha256 AS observation_sha256,
                   qo.observed_at AS quote_obs_observed_at
            FROM odds_snapshots o
            LEFT JOIN quote_observations qo ON qo.id = o.observation_id
            WHERE o.fixture_id = ?
              AND o.market_code = ?
              AND o.selection_code = ?
              AND o.source = ?
            ORDER BY o.captured_at, o.id
            """,
            (fixture_id, market_code, selection_code, source),
        ).fetchall()
    return conn.execute(
        """
        SELECT * FROM odds_snapshots
        WHERE fixture_id = ?
          AND market_code = ?
          AND selection_code = ?
          AND source = ?
        ORDER BY captured_at, id
        """,
        (fixture_id, market_code, selection_code, source),
    ).fetchall()


def selection_quote_binding(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    selection_code: str,
    as_of: str,
    *,
    goal_line: float | None = None,
    source: str = "sporttery",
) -> QuoteBinding | None:
    """
    跨全五种固定赔率玩法的单选项有效报价内容寻址绑定。

    关联 ``odds_snapshots`` 与 ``quote_observations``，按有效观测时点 ``<= as_of``
    先取该 ``(fixture_id, market_code, selection_code, source)`` 的最新快照，再对
    ``hhad`` 严格核对当前活跃盘线 ``goal_line``（盘线已切换或 ``hhad`` 缺盘线均返回
    ``None``，绝不回退绑定已失效的历史旧盘线快照）。
    """
    if market_code not in FIXED_ODDS_MARKETS or not table_exists(
        conn, "odds_snapshots"
    ):
        return None
    if market_code == "hhad" and goal_line is None:
        return None
    rows = _query_selection_snapshots(
        conn, fixture_id, market_code, selection_code, source
    )
    if not rows:
        return None
    dated_rows = [
        (str(seen_at), row)
        for row in rows
        if (seen_at := effective_observed_at(row)) and seen_at <= as_of
    ]
    if not dated_rows:
        return None
    latest_seen_at = max(seen_at for seen_at, _ in dated_rows)
    eligible: list[tuple[tuple[str, str, float, int], SnapshotRow]] = []
    for seen_at, row in dated_rows:
        if goal_line is not None:
            # 盘线型玩法（如 hhad）只认最新有效观测批次，防止盘线已从 -1 切至 -2 后
            # 回退绑定早先已关停的 -1 历史快照。
            row_line = _parse_goal_line_meta(row["meta"])
            if (
                seen_at != latest_seen_at
                or row_line is None
                or abs(row_line - float(goal_line)) >= _GOAL_LINE_TOL
            ):
                continue
        sort_key = (
            seen_at,
            str(row["captured_at"]),
            float(row["odds"]),
            int(row["id"]),
        )
        eligible.append((sort_key, row))
    if not eligible:
        return None
    best_row = max(eligible, key=lambda item: item[0])[1]
    return _row_to_quote_binding(best_row)


def _resolve_by_content_address(
    conn: sqlite3.Connection,
    *,
    observation_sha256: str,
    market_code: str,
    selection_code: str,
    goal_line: float | None,
    fixture_id: int | None,
    quote_source: str | None,
) -> ResolvedQuoteEvidence | None:
    if not observation_sha256:
        return None
    clauses = [
        "qo.raw_sha256 = ?",
        "o.market_code = ?",
        "o.selection_code = ?",
    ]
    params: list[object] = [observation_sha256, market_code, selection_code]
    if fixture_id is not None:
        clauses.append("o.fixture_id = ?")
        params.append(int(fixture_id))
    if quote_source is not None:
        clauses.append("o.source = ?")
        params.append(quote_source)
    if goal_line is not None:
        clauses.append(
            "ABS(CAST(json_extract(o.meta, '$.goal_line') AS REAL) - ?) < 1e-6"
        )
        params.append(float(goal_line))
    where_sql = " AND ".join(clauses)
    order_sql = (
        "CASE WHEN json_extract(o.meta, '$.goal_line') IS NULL THEN 0 ELSE 1 END, "
        "o.id ASC"
        if goal_line is None
        else "o.id ASC"
    )
    row = conn.execute(
        f"""
        SELECT o.*, qo.raw_sha256 AS observation_sha256,
               qo.observed_at AS quote_obs_observed_at
        FROM odds_snapshots o
        JOIN quote_observations qo ON qo.id = o.observation_id
        WHERE {where_sql}
        ORDER BY {order_sql}
        LIMIT 1
        """,  # noqa: S608 constant clauses only; values parameterized
        params,
    ).fetchone()
    if row is None:
        return None
    return ResolvedQuoteEvidence(
        snapshot_id=int(row["id"]),
        odds=float(row["odds"]),
        source=str(row["source"]),
        observed_at=(
            str(row["quote_obs_observed_at"])
            if row["quote_obs_observed_at"]
            else effective_observed_at(row)
        ),
        observation_sha256=str(row["observation_sha256"]),
        resolution="content_address",
        fixture_id=int(row["fixture_id"]),
        market_code=str(row["market_code"]),
        selection_code=str(row["selection_code"]),
        goal_line=_parse_goal_line_meta(row["meta"]),
    )


def _resolve_by_snapshot_id(
    conn: sqlite3.Connection, snapshot_id: int, *, has_obs_table: bool
) -> ResolvedQuoteEvidence | None:
    if has_obs_table:
        row = conn.execute(
            """
            SELECT o.*, qo.raw_sha256 AS observation_sha256,
                   qo.observed_at AS quote_obs_observed_at
            FROM odds_snapshots o
            LEFT JOIN quote_observations qo ON qo.id = o.observation_id
            WHERE o.id = ?
            """,
            (int(snapshot_id),),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM odds_snapshots WHERE id = ?",
            (int(snapshot_id),),
        ).fetchone()
    if row is None:
        return None
    raw_sha = _row_field(row, "observation_sha256")
    raw_qo_obs = _row_field(row, "quote_obs_observed_at")
    return ResolvedQuoteEvidence(
        snapshot_id=int(row["id"]),
        odds=float(row["odds"]),
        source=str(row["source"]),
        observed_at=str(raw_qo_obs) if raw_qo_obs else effective_observed_at(row),
        observation_sha256=str(raw_sha) if raw_sha else None,
        resolution="snapshot_id_fallback",
        fixture_id=int(row["fixture_id"]),
        market_code=str(row["market_code"]),
        selection_code=str(row["selection_code"]),
        goal_line=_parse_goal_line_meta(row["meta"]),
    )


def has_snapshot_table(conn: sqlite3.Connection) -> bool:
    """Return True when ``odds_snapshots`` table exists in ``conn``."""
    return table_exists(conn, "odds_snapshots")


def has_any_snapshot(conn: sqlite3.Connection) -> bool:
    """Return True when ``odds_snapshots`` exists and contains at least one row."""
    if not has_snapshot_table(conn):
        return False
    return conn.execute("SELECT 1 FROM odds_snapshots LIMIT 1").fetchone() is not None


def resolve_quote_evidence(  # noqa: PLR0913
    conn: sqlite3.Connection,
    *,
    observation_sha256: str | None,
    market_code: str,
    selection_code: str,
    goal_line: float | None = None,
    snapshot_id: int | None = None,
    fixture_id: int | None = None,
    quote_source: str | None = None,
) -> ResolvedQuoteEvidence | None:
    """
    解析锁单报价存证：优先内容寻址，仅 ``observation_sha256 IS NULL`` 回退行号。

    当 ``observation_sha256`` 非空时，严格按 ``(raw_sha256, market_code,
    selection_code, goal_line)``（并附可选 ``fixture_id`` / ``quote_source``）
    关联 ``odds_snapshots`` 与 ``quote_observations``；未命中直接返回 ``None``，
    绝不静默回退到可能已错位的 ``snapshot_id``。
    """
    if not table_exists(conn, "odds_snapshots"):
        return None
    has_obs_table = table_exists(conn, "quote_observations")
    if observation_sha256 is not None:
        if not has_obs_table:
            return None
        return _resolve_by_content_address(
            conn,
            observation_sha256=observation_sha256,
            market_code=market_code,
            selection_code=selection_code,
            goal_line=goal_line,
            fixture_id=fixture_id,
            quote_source=quote_source,
        )
    if snapshot_id is None:
        return None
    return _resolve_by_snapshot_id(conn, snapshot_id, has_obs_table=has_obs_table)


def _adjudicate_jc(
    conn: sqlite3.Connection,
    verdict: HadQuoteVerdict,
    as_of: str,
    freshness_seconds: float,
) -> None:
    latest, reason = latest_jc_had_rows(conn, verdict.fixture_id, as_of)
    if reason == "jc_three_way_incomplete":
        verdict.reject(reason)
        return
    if reason is not None:
        verdict.mark_unknown(reason)
        return
    for sel, row in latest.items():
        verdict.jc_odds[sel] = float(row["odds"])
    source_times = [
        t for t in (effective_source_updated_at(r) for r in latest.values()) if t
    ]
    if not source_times:
        verdict.mark_unknown("jc_source_time_unknown")
        return
    verdict.jc_source_updated_at = max(source_times)
    age = seconds_between(as_of, verdict.jc_source_updated_at)
    verdict.jc_age_seconds = age
    # 时钟①最近成功确认观测（票 08：影子口径的钟——stale_source 判定
    # 仍只看 jc_age_seconds，规则零改动）。票 03：快照行 observed_at 是
    # 该价首见时刻（同价重采被自然键去重吸收），与确认关联表（v40）的
    # 最近确认时刻取 max——无确认行的旧数据/直插种子回退首见口径。
    observed_times = [
        t for t in (effective_observed_at(r) for r in latest.values()) if t
    ]
    confirmed_at = fx_store.latest_had_confirmation_asof(
        conn, verdict.fixture_id, as_of
    )
    if confirmed_at is not None:
        observed_times.append(confirmed_at)
    if observed_times:
        verdict.jc_observed_at = max(observed_times)
        verdict.jc_observed_age_seconds = seconds_between(as_of, verdict.jc_observed_at)
    if age > freshness_seconds:
        verdict.reject("stale_source")
    verdict.sources.append("sporttery")


def _book_asof(
    book: str,
    book_rows: list[SnapshotRow],
    jc_source_updated_at: str | None,
    *,
    max_pair_gap_seconds: float,
) -> tuple[dict[str, float] | None, str | None, str]:
    """
    一个 book 的 as-of 校验：返回 ``(prices, source_time, note)``。

    prices 为 None 时 note 说明剔除原因（三向不完整/源时间未知/超配对窗）。
    """
    latest = latest_per_selection(book_rows)
    if set(latest) != set(SELECTIONS):
        return None, None, f"{book}:three_way_incomplete"
    source_times = [
        t for t in (effective_source_updated_at(r) for r in latest.values()) if t
    ]
    if not source_times:
        return None, None, f"{book}:source_time_unknown"
    book_time = max(source_times)
    if jc_source_updated_at is not None:
        gap = abs(seconds_between(book_time, jc_source_updated_at))
        if gap > max_pair_gap_seconds:
            return None, book_time, f"{book}:pair_gap_exceeded"
    return (
        {sel: float(r["odds"]) for sel, r in latest.items()},
        book_time,
        "",
    )


def _collect_valid_books(
    verdict: HadQuoteVerdict,
    eligible: list[SnapshotRow],
    *,
    max_pair_gap_seconds: float,
) -> dict[str, dict[str, float]]:
    """按 book 校验并把通过者写入 verdict 的 notes/时差/源时间字段。"""
    by_book: dict[str, list[SnapshotRow]] = {}
    for row in eligible:
        by_book.setdefault(str(row["source"]), []).append(row)
    valid_books: dict[str, dict[str, float]] = {}
    book_notes: list[str] = []
    for book, book_rows in sorted(by_book.items()):
        prices, book_time, note = _book_asof(
            book,
            book_rows,
            verdict.jc_source_updated_at,
            max_pair_gap_seconds=max_pair_gap_seconds,
        )
        if note:
            book_notes.append(note)
        if prices is None or book_time is None:
            continue
        if verdict.jc_source_updated_at is not None:
            gap = abs(seconds_between(book_time, verdict.jc_source_updated_at))
            if verdict.pair_gap_seconds is None or gap > verdict.pair_gap_seconds:
                verdict.pair_gap_seconds = gap
        valid_books[book] = prices
        if (
            verdict.eu_source_updated_at is None
            or book_time > verdict.eu_source_updated_at
        ):
            verdict.eu_source_updated_at = book_time
    verdict.reasons.extend(book_notes)
    return valid_books


def _adjudicate_eu(
    conn: sqlite3.Connection,
    verdict: HadQuoteVerdict,
    as_of: str,
    *,
    max_pair_gap_seconds: float,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
) -> None:
    corpus = duck_con is not None and sid is not None
    source_rows: list[SnapshotRow] = (
        rows
        if rows is not None
        else _eu_rows_asof(
            conn,
            verdict.fixture_id,
            as_of,
            duck_con=duck_con,
            sid=sid,
            max_age_seconds=EU_AGE_MAX_SECONDS if corpus else None,
        )
    )
    if corpus:
        # 60min 观察龄门对预取行同样生效（F1：bulk 不带 max_age，漏滤会
        # 使今日页判定与逐查/下注闸门分裂——旧行 3h 照样 valid）
        source_rows = [
            r
            for r in source_rows
            if (obs := effective_observed_at(r)) is not None
            and seconds_between(as_of, obs) <= EU_AGE_MAX_SECONDS
        ]
    if not source_rows:
        verdict.mark_unknown("eu_no_quote")
        return
    eligible = [
        r for r in source_rows if (t := effective_observed_at(r)) and t <= as_of
    ]
    if not eligible:
        verdict.mark_unknown("eu_observed_at_unknown")
        return
    valid_books = _collect_valid_books(
        verdict,
        eligible,
        # corpus 行 pair-gap 不适用（见 EU_AGE_MAX_SECONDS 注释）——
        # 300s 两源时差门是 odds_api 快照时代语义，对 30min 拍点结构性误杀
        max_pair_gap_seconds=float("inf") if corpus else max_pair_gap_seconds,
    )
    if not valid_books:
        verdict.mark_unknown("eu_no_valid_books")
        return
    consensus = om.consensus_odds(
        [{b: valid_books[b][s] for b in sorted(valid_books)} for s in SELECTIONS]
    )
    if consensus is None:  # 完整三向已校验，理论不可达
        raise RuntimeError("consensus incomplete after three-way validation")
    probs = om.shin_implied(consensus)
    verdict.eu_books = len(valid_books)
    verdict.eu_probabilities = {
        s: round(p, 6) for s, p in zip(SELECTIONS, probs, strict=True)
    }
    verdict.eu_fair_odds = {
        s: round(1.0 / p, 4) for s, p in zip(SELECTIONS, probs, strict=True)
    }
    # 时钟④国际参考最近观测（票 08）：观测时基（本机 effective_observed_at，
    # 与 EU 段 60min 观测龄闸同时基）——非书源自报时间；只记录不参与判定
    eu_observed_times = [
        t for t in (effective_observed_at(r) for r in eligible) if t is not None
    ]
    if eu_observed_times:
        verdict.eu_age_seconds = seconds_between(as_of, max(eu_observed_times))
    verdict.sources.extend(sorted(valid_books))


# --- 票 48：陈盘信号（纯派生，零 schema——append-only 原料可重放） ---

# 主锚书（票 40 语义：单书 Shin）。与 evaluation/clv.PINNACLE_SOURCE 同值
# 复制——分层禁止 data 上行 import evaluation，改动须两处同步。
# odds-read-switch 票 02：活路径主锚 = 源T cid177（SRCT_PINNACLE_BOOK，
# 票 75 收盘锚同书）；odds_api 值保留给历史行/legacy 路径（9-25 摘除）。
SHARP_ANCHOR_SOURCE = "odds_api:pinnacle"
# 定格端参考新鲜度上界：p0 过旧会把竞彩已吸收的冻前移动混入漂移（夸大），
# 宁缺毋滥。12h 覆盖隔夜采集间隔；票 47 停售锚落地后临场窗口天然新鲜。
SHARP_FREEZE_MAX_AGE_SECONDS = 12 * 3600


@dataclass(frozen=True)
class StaleLineSignal:
    """
    一场比赛的陈盘信号（as-of 决策时点的只读派生视图）。

    分钟数 = 竞彩距上次调盘（sporttery captured_at = 源调盘时间）；
    drift = sharp 参考（pinnacle 主锚，缺则欧共识兜底，双端同法才可比）
    在"竞彩定格时刻 → as_of"区间内漂移最大的选项的概率变化（带符号，
    正=该向概率上行）。任一端无参考点 → drift=None（只报陈旧时长）。
    """

    as_of: str
    jc_last_move: str
    minutes_since_move: int
    drift: float | None = None
    drift_selection: str | None = None
    sharp_ref: str | None = None


def _probs_from_books(books: dict[str, dict[str, float]]) -> dict[str, float] | None:
    """欧共识三向 Shin（books_complete_asof 的兜底参考口径）。"""
    if not books:
        return None
    consensus = om.consensus_odds(
        [{b: books[b][s] for b in sorted(books)} for s in SELECTIONS]
    )
    if consensus is None:
        return None
    return dict(zip(SELECTIONS, om.shin_implied(consensus), strict=True))


def sharp_probs_asof(  # noqa: PLR0913 锚接缝集随 as-of/源切换/批量预取累加；票 07 起 reader 为主入口（rows= 批量用户留此）
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    max_age_seconds: float | None = None,
    anchor_only: bool = False,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
) -> tuple[dict[str, float], str] | None:
    """
    As_of 时点的 sharp 参考概率与取法身份（pinnacle 主锚优先）。

    身份串含共识书集（排序拼接）——双端按书集精确判等同法，避免同数
    不同书误判（评审修正）。anchor_only=True 只认 pinnacle 主锚（缺=
    None，不走共识兜底——同步报价账本的单锚口径，measure-07）。
    行源随 books_complete_asof（票 02）：corpus 路径主锚 = cid177，
    身份串用书 id（双端同源恒等）；legacy 路径身份 "pinnacle" 不变。
    """
    books = books_complete_asof(
        conn,
        fixture_id,
        as_of,
        max_age_seconds=max_age_seconds,
        duck_con=duck_con,
        sid=sid,
        rows=rows,
    )
    # 身份串契约：legacy="pinnacle"（持久化值不动）；srct=书 id（双端同源恒等）
    for anchor_id, identity in (
        (SHARP_ANCHOR_SOURCE, "pinnacle"),
        (SRCT_PINNACLE_BOOK, SRCT_PINNACLE_BOOK),
    ):
        anchor = books.get(anchor_id)
        if anchor is not None:
            probs = dict(
                zip(
                    SELECTIONS,
                    om.shin_implied(tuple(anchor[s] for s in SELECTIONS)),
                    strict=True,
                )
            )
            return probs, identity
    if anchor_only:
        return None
    consensus = _probs_from_books(books)
    if consensus is not None:
        return consensus, f"eu_consensus[{','.join(sorted(books))}]"
    return None


class QuoteReads:
    """
    PIT 报价读取 seam（票 07 F1）。

    conn/duck_con/sid 解析一次绑定，四法 reader 域内下传——调用方从
    五参协议（duck_con/sid/行源分派）减为单参调用。corpus/legacy 分派、
    空杯不回退全在本层；``rows=`` 注入缝留在底层函数（reader 不对外
    暴露——批量预取/青铜重放路径直用底层）。
    """

    __slots__ = ("conn", "duck_con", "resolve_sid")

    def __init__(
        self,
        conn: sqlite3.Connection,
        duck_con: DuckCon | None,
        resolve_sid: Callable[[int], str | None] | None,
    ) -> None:
        self.conn = conn
        self.duck_con = duck_con
        self.resolve_sid = resolve_sid

    @classmethod
    def legacy(cls, conn: sqlite3.Connection) -> QuoteReads:
        """
        无 corpus 链解析的缺省 reader（恒 legacy 行源）。

        迁移期旧调用方（测试缺省/cli 漏斗）语义不变。
        """
        return cls(conn, None, None)

    def _sid(self, fixture_id: int) -> str | None:
        """分派缝单点：sid 解析（resolver 缺省=恒 None→legacy）。"""
        return self.resolve_sid(fixture_id) if self.resolve_sid is not None else None

    def adjudicate_had_quote(
        self,
        fixture_id: int,
        as_of: str,
        *,
        freshness_seconds: float = DEFAULT_FRESHNESS_SECONDS,
        max_pair_gap_seconds: float = DEFAULT_PAIR_GAP_SECONDS,
    ) -> HadQuoteVerdict:
        """Had 报价判定（票 35 全语义；sid 内解析、corpus/legacy 内分派）。"""
        sid = self._sid(fixture_id)
        return adjudicate_had_quote(
            self.conn,
            fixture_id,
            as_of,
            freshness_seconds=freshness_seconds,
            max_pair_gap_seconds=max_pair_gap_seconds,
            duck_con=self.duck_con,
            sid=sid,
        )

    def sharp_probs_asof(
        self,
        fixture_id: int,
        as_of: str,
        *,
        max_age_seconds: float | None = None,
        anchor_only: bool = False,
    ) -> tuple[dict[str, float], str] | None:
        """Sharp 参考概率与取法身份（pinnacle 主锚优先，票 07 收口）。"""
        sid = self._sid(fixture_id)
        return sharp_probs_asof(
            self.conn,
            fixture_id,
            as_of,
            max_age_seconds=max_age_seconds,
            anchor_only=anchor_only,
            duck_con=self.duck_con,
            sid=sid,
        )

    def books_complete_asof(
        self,
        fixture_id: int,
        as_of: str,
        *,
        market_code: str = "had",
        purpose: str | None = None,
        exclusive: bool = False,
        max_age_seconds: float | None = None,
        per_book_window: bool = False,
    ) -> dict[str, dict[str, float]]:
        """as_of 可用各 book 完整三向（含 per_book 配对窗语义，票 07 收编）。"""
        sid = self._sid(fixture_id)
        return books_complete_asof(
            self.conn,
            fixture_id,
            as_of,
            market_code=market_code,
            purpose=purpose,
            exclusive=exclusive,
            max_age_seconds=max_age_seconds,
            per_book_window=per_book_window,
            duck_con=self.duck_con,
            sid=sid,
        )

    def eu_consensus_asof(
        self,
        fixture_id: int,
        as_of: str,
        *,
        market_code: str = "had",
    ) -> dict[str, float] | None:
        """as_of 前最新欧共识 Shin 概率（票 07 收口）。"""
        sid = self._sid(fixture_id)
        return eu_consensus_asof(
            self.conn,
            fixture_id,
            as_of,
            market_code=market_code,
            duck_con=self.duck_con,
            sid=sid,
        )


def bind_quote_reads(
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    resolve_sid: Callable[[int], str | None] | None = None,
) -> QuoteReads:
    """
    构造 PIT 报价 reader（票 07 F1 工厂）。

    adapter 层各域构造一次（api=请求域 / tasks=班域 / cli=命令域），域内
    下传 reader；``resolve_sid`` 注入（形如
    ``lambda fid: mapping.srct_sid_for_fixture_strict(conn, fid)``——已确认
    sid 才注入；本模块不
    依赖 mapping，分层契约钉死），缺省 None=不解析（恒 legacy 行源）。
    """
    return QuoteReads(conn, duck_con, resolve_sid)


def stale_line_signal(  # noqa: PLR0913 optional batch-prefetch overrides keep single source of truth
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    as_of: str,
    duck_con: DuckCon | None = None,
    sid: str | None = None,
    rows: list[SnapshotRow] | None = None,
    frozen_rows: list[SnapshotRow] | None = None,
    jc_last_move_override: str | None = None,
    asof_resolver: Callable[[str, str], list[SnapshotRow] | None] | None = None,
) -> StaleLineSignal | None:
    """
    陈盘信号（票 48）：距竞彩上次调盘的时长 + sharp 参考自定格起的漂移。

    无竞彩 had 快照 → None（无信号可言）。纯读 odds_snapshots（SQL 归
    本包），同 as_of 重算恒同值（重放确定性，验收项）。sharp 端行源随
    ``duck_con`` 切 corpus（票 02）；双端同源同法，漂移可比性不破。

    票 19 asof_resolver 注入缝：历史时点青铜重放（实现在
    ingest.srct_asof，分层位于本模块之上——组合根注入，本模块不依赖
    ingest）。两 sharp 端（定格 ``jc_last_move`` 与决策 ``as_of``）都先问
    resolver；None=不适用（as_of 不早于 silver 最新观测——silver 快路径
    即真相）则该端走既有行源。[]（当时本机零可见）为空真，不回退。
    决策端显式 ``rows=`` 优先于 resolver（批量预取用户契约不变）。
    """
    if jc_last_move_override is not None:
        if not jc_last_move_override:
            return None
        jc_last_move = jc_last_move_override
    else:
        # observed_at 门槛（评审修正）：本机未看到的调盘不进 as-of 决策（重放
        # 语义）；旧行无 observed_at 时按 captured_at 解释（源调盘时间，票 35 口径）
        jc_rows = conn.execute(
            """
            SELECT captured_at FROM odds_snapshots
            WHERE fixture_id = ? AND market_code = 'had' AND source = 'sporttery'
              AND COALESCE(observed_at, captured_at) <= ?
            ORDER BY captured_at DESC, id DESC LIMIT 1
            """,
            (fixture_id, as_of),
        ).fetchall()
        if not jc_rows:
            return None
        jc_last_move = str(jc_rows[0]["captured_at"])
    signal = StaleLineSignal(
        as_of=as_of,
        jc_last_move=jc_last_move,
        minutes_since_move=max(0, int(seconds_between(as_of, jc_last_move) // 60)),
    )

    def replay_rows(endpoint_as_of: str) -> list[SnapshotRow] | None:
        if asof_resolver is None or sid is None:
            return None
        return asof_resolver(sid, endpoint_as_of)

    frozen = sharp_probs_asof(
        conn,
        fixture_id,
        jc_last_move,
        max_age_seconds=SHARP_FREEZE_MAX_AGE_SECONDS,
        duck_con=duck_con,
        sid=sid,
        rows=frozen_rows if frozen_rows is not None else replay_rows(jc_last_move),
    )
    current = sharp_probs_asof(
        conn,
        fixture_id,
        as_of,
        duck_con=duck_con,
        sid=sid,
        rows=rows if rows is not None else replay_rows(as_of),
    )
    if frozen is None or current is None or frozen[1] != current[1]:
        # 双端取法不一致（主锚中途出现/消失）→ 漂移不可比，只报时长
        return signal
    p0, p1 = frozen[0], current[0]
    selection = max(SELECTIONS, key=lambda s: abs(p1[s] - p0[s]))
    return replace(
        signal,
        drift=round(p1[selection] - p0[selection], 4),
        drift_selection=selection,
        sharp_ref=current[1],
    )


# --- 源T 主锚收盘证据（票 75 CLV 收盘锚接管；corpus.duckdb 只读面） ---

# SRCT_PINNACLE_BOOK 已上移至读侧常量区（票 02）


def srct_pinnacle_closing_triplet(
    con: duckdb.DuckDBPyConnection,
    home: str,
    away: str,
    kickoff_utc: str,
    *,
    sid: str | None = None,
    allow_fallback: bool = False,
) -> tuple[float, float, float] | None:
    """
    竞彩场次 → 源T 主锚盘前三向收盘（票 75 CLV 收盘锚接管的数据面）。

    场次匹配走**已确认**物化链（``sid`` 直传）；``sid`` 缺席时缺省返回
    None——桥内两步法兜底（① home/away 中文队名 + 北京日期；② kickoff
    精确 + home 精确=**单侧**）只在 ``allow_fallback=True`` 时启用，该
    口径仅限**明确标记的历史研究用途**（旧报表可复现）。前向/正式消费
    不得开：严格读口的拒绝（待核/歧义）会被单侧推断悄悄覆盖成同主队
    的另一场（srct-identity-followup 批 1 复审反例）。
    资格线 = published_at（源自报时点）≤ kickoff，取最新一笔。
    库/视图缺席（首夜 silver 落地前重建视图等）同样降级 None 并告警，
    不打断对账主流程（票 75 验收 5）。连接由调用方开合（编排层经
    corpus_duckdb.connect，ADR-0008 分层：本模块不依赖 ingest）。

    ponytail: odds_change_event 为 3,000 万行级 parquet 视图、sid 无索引，
    单查秒级内——日频对账×个位数腿可接受；腿数上量后按 sid 分区物化。
    """
    try:
        return _srct_pinnacle_asof(
            con,
            home,
            away,
            kickoff_utc,
            kickoff_utc,
            sid,
            allow_fallback,
            require_observed_at_cutoff=False,
        )
    except duckdb.Error as exc:
        logger.warning("srct 收盘锚查询降级: {}", exc)
        return None


def srct_pinnacle_asof_triplet(
    con: duckdb.DuckDBPyConnection,
    home: str,
    away: str,
    kickoff_utc: str,
    *,
    as_of: str,
    sid: str | None = None,
    allow_fallback: bool = False,
) -> tuple[float, float, float] | None:
    """
    源T 主锚三向 as-of 报价（measure-07 账本参考面）：截止 as_of 的最新一笔。

    严格 PIT 预赛读取：要求 ``published_at <= as_of AND observed_at <= as_of``，
    阻断赛后夜班补采泄漏进赛前时点；事后收盘对账见
    :func:`srct_pinnacle_closing_triplet`（仅门禁 ``published_at <= kickoff``）。
    ``allow_fallback`` 语义见收盘版。异常降级 None（同收盘版惯例）。
    """
    try:
        return _srct_pinnacle_asof(
            con,
            home,
            away,
            kickoff_utc,
            as_of,
            sid,
            allow_fallback,
            require_observed_at_cutoff=True,
        )
    except duckdb.Error as exc:
        logger.warning("srct as-of 锚查询降级: {}", exc)
        return None


def _oce_closing_order_sql(con: duckdb.DuckDBPyConnection) -> str:
    try:
        cols = {
            str(r[0]).lower()
            for r in con.execute("DESCRIBE odds_change_event").fetchall()
        }
    except duckdb.Error:
        return "published_at DESC"
    parts = ["published_at DESC"]
    if "observed_at" in cols:
        parts.append("observed_at DESC")
    if "source_order" in cols:
        parts.append("source_order DESC")
    return ", ".join(parts)


def _srct_pinnacle_asof(  # noqa: PLR0913 - internal closing vs strict-PIT shared reader
    con: duckdb.DuckDBPyConnection,
    home: str,
    away: str,
    kickoff_utc: str,
    as_of: str,
    sid: str | None,
    allow_fallback: bool = False,
    *,
    require_observed_at_cutoff: bool = True,
) -> tuple[float, float, float] | None:
    """
    查询体：sid 直传（缺省不兜底）+ published_at ≤ as_of 最新一笔。

    ``require_observed_at_cutoff=True`` 时同时要求 ``observed_at <= as_of``
    （赛前严格 PIT）；事后收盘对账（夜班收口终版页 ``observed_at > kickoff``）
    置 ``False``。远期行读侧隔离（:mod:`goalx_backend.data.far_rows`）。
    """
    cutoff = parse_ts(as_of)
    if sid is None:
        if not allow_fallback:
            return None
        sid = _resolve_sid_fallback(
            con, home, away, fx_store.beijing_naive(kickoff_utc)
        )
    if sid is None:
        return None
    if require_observed_at_cutoff:
        base = "sid = ? AND bookmaker_id = ? AND published_at <= ? AND observed_at <= ?"
        params: list[object] = [sid, SRCT_PINNACLE_BOOK, cutoff, cutoff]
    else:
        base = "sid = ? AND bookmaker_id = ? AND published_at <= ?"
        params = [sid, SRCT_PINNACLE_BOOK, cutoff]
    order_sql = _oce_closing_order_sql(con)
    event = con.execute(
        f"""
        SELECT odds_home, odds_draw, odds_away FROM odds_change_event
        WHERE {base} AND NOT {far_rows.FAR_EVENT_SQL}
        ORDER BY {order_sql} LIMIT 1
        """,  # noqa: S608 base/order_sql=模块内常量白名单子句，值全参数绑定
        params,
    ).fetchone()
    far_rows.note_isolated(
        sid, _count_far(con, base, params), where="srct_pinnacle_asof"
    )
    if event is None or any(price is None for price in event):
        return None
    return float(event[0]), float(event[1]), float(event[2])


#: 哨兵第二源腿的快照源标签（票 34：propline 采集面的 pinnacle-only 写入）
PROPLINE_PINNACLE_SOURCE = "propline:pinnacle"
LineMarket = propline_proof.LineMarket
LineQuote = propline_proof.LineQuote


def propline_pinnacle_closing_triplet(
    conn: sqlite3.Connection,
    fixture_id: int,
    kickoff_utc: str,
    *,
    raw_root: Path | None = None,
) -> tuple[float, float, float] | None:
    """同一归档观测的最后完整组，仅限断点诊断。"""
    return propline_proof.closing(conn, fixture_id, kickoff_utc, raw_root)


def propline_pinnacle_closing_line(
    conn: sqlite3.Connection,
    fixture_id: int,
    kickoff_utc: str,
    *,
    market: propline_proof.LineMarket,
    raw_root: Path | None = None,
) -> propline_proof.LineQuote | None:
    """Certified pre-kickoff ``propline:pinnacle`` AH/OU line quote for sentinel."""
    return propline_proof.closing_line(
        conn, fixture_id, kickoff_utc, market, root=raw_root
    )


def propline_pinnacle_asof_had(
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of_utc: datetime,
    *,
    max_age_seconds: float = EU_AGE_MAX_SECONDS,
    raw_root: Path | None = None,
) -> tuple[float, float, float] | None:
    """Certified pre-cutoff ``propline:pinnacle`` 1X2 triplet for grayscale outage."""
    return propline_proof.asof_triplet(
        conn, fixture_id, as_of_utc, max_age_seconds=max_age_seconds, root=raw_root
    )


def _to_line_quote(
    market: LineMarket, event: tuple[Any, ...] | None
) -> LineQuote | None:
    if event is None or any(val is None for val in event):
        return None
    raw_line, raw_hw, raw_aw = float(event[0]), float(event[1]), float(event[2])
    if not (
        math.isfinite(raw_line) and math.isfinite(raw_hw) and math.isfinite(raw_aw)
    ):
        return None
    if raw_hw <= 0.0 or raw_aw <= 0.0:
        return None
    if market == "ah":
        norm_line = -raw_line if raw_line != 0.0 else 0.0
    elif raw_line <= 0.0:
        return None
    else:
        norm_line = raw_line
    return LineQuote(
        market=market,
        line=norm_line,
        side_a_odds=round(1.0 + raw_hw, 4),
        side_b_odds=round(1.0 + raw_aw, 4),
    )


def srct_pinnacle_line_closing(
    con: duckdb.DuckDBPyConnection,
    home: str,
    away: str,
    kickoff_utc: str,
    *,
    market: LineMarket,
    sid: str | None = None,
    allow_fallback: bool = False,
) -> LineQuote | None:
    """
    Read pre-kickoff Source T ``cid47`` AH/OU closing quote (GoalX sign convention).

    Source T AH ``line`` uses inverted sign relative to GoalX/PropLine (``+0.75``
    means home gives ``0.75`` goals), so it is negated to ``-0.75``. Source T HK
    net waters convert to decimal odds via ``1.0 + water``.
    """
    if market not in ("ah", "ou"):
        return None
    book_id = SRCT_PINNACLE_AH_BOOK if market == "ah" else SRCT_PINNACLE_OU_BOOK
    try:
        cutoff = parse_ts(kickoff_utc)
        resolved_sid = sid
        if resolved_sid is None:
            if not allow_fallback:
                return None
            resolved_sid = _resolve_sid_fallback(
                con, home, away, fx_store.beijing_naive(kickoff_utc)
            )
        if resolved_sid is None:
            return None
        base = "sid = ? AND market = ? AND bookmaker_id = ? AND published_at <= ?"
        params: list[object] = [resolved_sid, market, book_id, cutoff]
        order_sql = _oce_closing_order_sql(con)
        event = con.execute(
            f"""
            SELECT line, home_water, away_water FROM odds_change_event
            WHERE {base} AND NOT {far_rows.FAR_EVENT_SQL}
            ORDER BY {order_sql}
            LIMIT 1
            """,  # noqa: S608 base/order_sql=模块内常量白名单子句，值全参数绑定
            params,
        ).fetchone()
        far_rows.note_isolated(
            resolved_sid, _count_far(con, base, params), where="srct_pinnacle_line"
        )
    except (duckdb.Error, ValueError) as exc:
        logger.warning("srct line closing query degraded: {}", exc)
        return None
    return _to_line_quote(market, event)


def assert_odds_change_event_view(con: duckdb.DuckDBPyConnection) -> None:
    """
    金丝雀读：odds_change_event 视图须可解析（缺则抛 duckdb.Error）。

    桥文件在而视图缺（gold-rebuild 崩一半等）时 CatalogException 会被
    srct_pinnacle_asof_triplet 逐场吞成 None——整周全 None 落成假 1b
    alert（票 34 哨兵）。对账面前置金丝雀把该形态转 deferred
    （独立复核 F2）。odds_change_event 读侧属主查询（ADR-0008）。
    """
    con.execute("SELECT 1 FROM odds_change_event LIMIT 1").fetchall()


def _resolve_sid_fallback(
    con: duckdb.DuckDBPyConnection, home: str, away: str, beijing: datetime
) -> str | None:
    """
    无链兜底：两步确定性键查询（票 75 语义）。

    多命中=歧义 → 拒绝并告警（report-audit-20261027 票 05：不再
    ORDER BY sid 任选首行——确定性任意选择仍是任意选择，歧义显式
    拒绝并把候选集留审计痕迹）。

    命名注记：这是确定性精确匹配的兜底路径，非模糊匹配（词条 _Avoid_）。
    """

    def _rows(sql: str, params: list[object]) -> list[Any]:
        return con.execute(sql, params).fetchall()

    day_rows = _rows(
        """
        SELECT sid FROM fixture_universe
        WHERE home = ? AND away = ? AND CAST(kickoff AS DATE) = ?
        """,
        [home, away, beijing.date().isoformat()],
    )
    kickoff_rows = _rows(
        """
        SELECT sid FROM fixture_universe
        WHERE kickoff = ? AND home = ?
        """,
        [beijing, home],
    )
    if len(day_rows) == 1:
        return str(day_rows[0][0])
    if len(kickoff_rows) == 1:
        # 第一步零匹配走原第二步路径；同日多场（correctness I4）第一步
        # 歧义但精确 kickoff 唯一 → 消歧接受
        return str(kickoff_rows[0][0])
    ambiguous = day_rows if day_rows else kickoff_rows
    if len(ambiguous) > 1:
        logger.warning(
            "sid 兜底多候选拒绝: home={} away={} kickoff={} candidates={}",
            home,
            away,
            beijing.isoformat(),
            [str(r[0]) for r in ambiguous],
        )
    return None


def jc_sp_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    JC 官方 SP 行（uniform 彩果，void=0 三向全；票 17 配对面）。

    表归属取数口（ADR-0008）：evaluation 侧（haircut 十年重估）经此引，
    不散写第二份 SQL。betting_single 供单关 overround 分层。
    """
    return conn.execute(
        """
        SELECT fixture_id, league_name, match_date,
               odds_h, odds_d, odds_a, betting_single
        FROM uniform_result_observations
        WHERE fixture_id IS NOT NULL AND void_flag = 0
          AND odds_h IS NOT NULL AND odds_d IS NOT NULL AND odds_a IS NOT NULL
          AND trim(odds_h) <> '' AND trim(odds_d) <> '' AND trim(odds_a) <> ''
          AND CAST(odds_h AS REAL) > 1.0
          AND CAST(odds_d AS REAL) > 1.0
          AND CAST(odds_a AS REAL) > 1.0
        ORDER BY id
        """
    ).fetchall()


def jc_sp_overround_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    全量 JC SP 面的 overround 行（不需 fixture 链；1.129 基线对照）。

    odds 列是 TEXT：数值比较必须 CAST（TEXT 与数字比是字典序，
    'abc'>1 为真——correctness F1）；坏值行在此拦下不出 NULL overround。
    """
    return conn.execute(
        """
        SELECT 1.0 / odds_h + 1.0 / odds_d + 1.0 / odds_a AS overround,
               betting_single
        FROM uniform_result_observations
        WHERE void_flag = 0
          AND trim(odds_h) <> '' AND trim(odds_d) <> '' AND trim(odds_a) <> ''
          AND CAST(odds_h AS REAL) > 1.0
          AND CAST(odds_d AS REAL) > 1.0
          AND CAST(odds_a AS REAL) > 1.0
        """
    ).fetchall()


# ---- 票 08：新鲜度双口径影子测量（300s 规则并行对照，不改规则） ----


class _ShadowQuote(Protocol):
    """
    影子记录器消费的判定摘要面（结构性类型——今日读模型行满足）。

    只读属性规避可变属性的不变方差。
    """

    @property
    def reasons(self) -> list[str]: ...

    @property
    def jc_age_seconds(self) -> float | None: ...

    @property
    def jc_observed_age_seconds(self) -> float | None: ...

    @property
    def sale_age_seconds(self) -> float | None: ...

    @property
    def eu_age_seconds(self) -> float | None: ...

    @property
    def pair_gap_seconds(self) -> float | None: ...


class _ShadowRow(Protocol):
    """影子记录器消费的今日行面（结构性类型，避免反向 import today）。"""

    @property
    def fixture_id(self) -> int: ...

    @property
    def had_quote(self) -> _ShadowQuote | None: ...


def record_freshness_shadow(
    conn: sqlite3.Connection,
    rows: Sequence[_ShadowRow],
    business_date: str,
    *,
    as_of: str,
    freshness_seconds: float = DEFAULT_FRESHNESS_SECONDS,
) -> dict[str, int]:
    """
    一日影子快照：今日读模型行 → 五时钟 + 双口径结论落库。

    规则口径 = 现行 stale_source 判定（调盘龄 > 300s）；观测口径 =
    观测龄 > 同 300s（人裁决：最尖对照）。仅记录——正式判定字段零改动，
    影子落独立表 freshness_shadow（日拍 INSERT OR REPLACE，同场同日
    最新一拍生效）。行来自 ``build_today_view``（sid/corpus 已在该层
    解析，本模块不依赖 mapping——分层契约不变）。返回计数供 flow
    日志/晨检读数。

    分歧方向语义：rule_stale & not observed_stale = "价久未变但刚确认过"
    （现行规则拒、观测口径放）——票 08 要测量的正是这一类。
    """
    counts: dict[str, int] = {
        "n": 0,
        "rule_stale": 0,
        "observed_stale": 0,
        "rule_stale_observed_fresh": 0,
        "rule_fresh": 0,
        "observed_fresh": 0,
        "n_comparable": 0,
    }
    for row in rows:
        quote = row.had_quote
        rule_stale = quote is not None and "stale_source" in quote.reasons
        price_age: float | None = quote.jc_age_seconds if quote else None
        observed_age: float | None = quote.jc_observed_age_seconds if quote else None
        observed_stale = observed_age is not None and observed_age > freshness_seconds
        # 可比行=两钟都可算（无 JC 证据的行两种口径都无法判——计入 n
        # 可见但不进覆盖分子，防 unknown 混充 fresh）
        # gap=观测龄−价格龄（差值入库）；可比=两钟都可算（无 JC 证据行
        # 计入 n 可见但不进覆盖分子，防 unknown 混充 fresh）
        gap: float | None = None
        if price_age is not None and observed_age is not None:
            gap = observed_age - price_age
        comparable = gap is not None
        counts["n"] += 1
        counts["rule_stale"] += int(rule_stale)
        counts["observed_stale"] += int(observed_stale)
        counts["rule_stale_observed_fresh"] += int(rule_stale and not observed_stale)
        counts["rule_fresh"] += int(comparable and not rule_stale)
        counts["observed_fresh"] += int(comparable and not observed_stale)
        counts["n_comparable"] += int(comparable)
        conn.execute(
            """
            INSERT OR REPLACE INTO freshness_shadow
                (fixture_id, business_date, as_of, rule_stale_source,
                 observed_stale, price_age_seconds, observed_age_seconds,
                 clock_gap_seconds, sale_age_seconds, eu_age_seconds,
                 pair_gap_seconds)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.fixture_id,
                business_date,
                as_of,
                int(rule_stale),
                int(observed_stale),
                price_age,
                observed_age,
                gap,
                quote.sale_age_seconds if quote else None,
                quote.eu_age_seconds if quote else None,
                quote.pair_gap_seconds if quote else None,
            ),
        )
    conn.commit()
    return counts


def latest_freshness_shadow_date(conn: sqlite3.Connection) -> str | None:
    """
    最新已拍业务日（无行/表未建 None——晨检读数入口）。

    v38 前旧库（只读连接无法自 migrate）降级 None 不抛——晨检是新代码
    首个跑面，缺表部署窗不该打灭整张红绿面（correctness F3）。
    """
    try:
        row = conn.execute(
            """
            SELECT business_date FROM freshness_shadow
            ORDER BY business_date DESC LIMIT 1
            """
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return str(row["business_date"]) if row is not None else None


def freshness_shadow_summary(
    conn: sqlite3.Connection, business_date: str
) -> dict[str, int] | None:
    """
    一日影子读数（晨检/面板只读消费）：双口径新鲜覆盖 + 分歧计数。

    覆盖分母=可比行（两钟都可算；无 JC 证据行计入 n 可见但不进分子）。
    无当日行/表未建返回 None（未拍不硬判——同 latest_ 入口缺表降级）。
    """
    try:
        rows = conn.execute(
            """
            SELECT rule_stale_source, observed_stale, price_age_seconds,
                   observed_age_seconds
            FROM freshness_shadow WHERE business_date = ?
            """,
            (business_date,),
        ).fetchall()
    except sqlite3.OperationalError:
        return None
    if not rows:
        return None
    n = len(rows)
    comparable = [
        r
        for r in rows
        if r["price_age_seconds"] is not None and r["observed_age_seconds"] is not None
    ]
    n_comparable = len(comparable)
    rule_stale = sum(int(r["rule_stale_source"]) for r in rows)
    observed_stale = sum(int(r["observed_stale"]) for r in rows)
    divergent = sum(
        1 for r in rows if int(r["rule_stale_source"]) and not int(r["observed_stale"])
    )
    return {
        "n": n,
        "n_comparable": n_comparable,
        "rule_fresh": sum(1 for r in comparable if not int(r["rule_stale_source"])),
        "observed_fresh": sum(1 for r in comparable if not int(r["observed_stale"])),
        "rule_stale": rule_stale,
        "observed_stale": observed_stale,
        "divergent_rule_stale_observed_fresh": divergent,
    }


def observation_count_since(
    conn: sqlite3.Connection, source: str, since_iso: str
) -> int:
    """窗口内某源新观测数（批 5 观测面：常规 Odds API 外呼=0 日门）。"""
    return int(
        conn.execute(
            """
            SELECT count(*) FROM quote_observations
            WHERE source = ? AND observed_at >= ?
            """,
            (source, since_iso),
        ).fetchone()[0]
    )
