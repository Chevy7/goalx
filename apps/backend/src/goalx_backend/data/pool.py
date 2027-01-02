"""
奖池域读写模型（票 43）：期次/对阵/分布快照 + 彩池口径概率与 EV。

本模块拥有 pool_periods / pool_states / public_shares / pool_matches /
pool_sync_runs 全部 SQL（ADR 0008：他包不走裸 SQL）。

彩池口径（研究 03 §4 + staking-plans §2.3 三修正，票 43 只落第一修正）：
- **抽水折算**：传统足彩返奖率 65%（64% 当期 + 1% 调节基金，规则口径）。
  parimutuel 估计派彩赔率 = 返奖率 / 公众份额 share_i（origin=estimated 行
  来自源B 人气投票**存量语料**——源B 2026-09-25 停采、采集器 ingest/zucai
  已留档不调；research/28 裁决不补外部人气源）。断供后份额走**投影器 P0**
  （auto-paper 票 07）：实测缺位时以 JC 官方 had 赔率去水隐含概率作公众
  份额零参数先验（share_source=projected 显式标注，不冒充实测；有实测
  优先用实测）。P1 训练版（十年官方注数）待滚存轮/池线激活触发；
  EV_i = p_i × (0.65 / share_i) − 1。
- **price impact**（自己的注额推动赔率）：goalx 个人资金量级下可忽略
  （Isaacs 1953 / Kelly 1956 的竞速彩池结论），接口保留"按注额重算派彩"
  的可能性但 v1 不建模。
- **分彩风险**（中奖注数多时派彩被摊薄）：EV 的 d 是随机变量，保守做法用
  分位数而非均值（Hausch–Ziemba–Rubinstein 1981）；v1 用均值口径并在
  词典/页面上如实标注"未建模分彩风险"。
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal, cast

from pydantic import BaseModel

from goalx_backend import odds_math as om
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.markets import GOALS4_CODES, HAFU_SELECTIONS, SELECTIONS

if TYPE_CHECKING:  # 仅类型标注（本模块与 modelling 有局部导入环）
    from goalx_backend.modelling.score_matrix import ScoreMatrix

CST = timezone(timedelta(hours=8))  # 传统足彩业务时区：北京时间

# 官方池码（胜/平/负）——与 selections 种子及 settlement 判定同口径
POOL_WDL_CODES: tuple[str, str, str] = ("3", "1", "0")
_ALLOWED_PUBLIC_SHARE_CODES: tuple[str, ...] = (
    *POOL_WDL_CODES,
    *sorted(GOALS4_CODES),
    *HAFU_SELECTIONS,
)
_WDL_TO_HAD = {"3": "h", "1": "d", "0": "a"}
_HAD_TO_WDL = {v: k for k, v in _WDL_TO_HAD.items()}
# 传统足彩规则返奖率（研究 03 §0：64% 当期 + 1% 调节基金）
POOL_RETURN_RATE = 0.65
# 代理公众份额（JC 去水隐含）默认相对不确定度（±15% 敏感性区间）
PROXY_SHARE_UNCERTAINTY = 0.15
# 共享代理标记字面量：严禁冒充实测公众份额
DIAGNOSTIC_PROXY_SHARE = "diagnostic_proxy_share"
# 实测赛前公众份额来源标签 / 通过 E-47 门控的 P1 结构份额来源标签
MEASURED_SHARE_SOURCE = "measured"
STRUCTURAL_P1_SHARE_SOURCE = "structural_p1"
# 赛前公众份额固定采集拍点（距 sales_deadline 提前分钟数）：T-24h/T-6h/T-2h/T-30m
PUBLIC_SHARE_BEAT_LEADS_MINUTES: tuple[int, ...] = (1440, 360, 120, 30)
# 冷门阈值：公众份额 < 25% 计冷选项（v2 判定/生成器口径，前端同值镜像；
# evaluation/pool_replay 复验同源引用——单一正典在数据域，api 层再分发）
COLD_SHARE_MAX = 0.25
# 池场次 ↔ 竞彩场次映射的开赛时间容差（同一场比赛两源时间口径差）
_MATCH_KICKOFF_TOLERANCE_SECONDS = 2 * 3600
# id 直连路径的日期护栏（北京钟面）：池 kickoff 只有日期精度，只比对日期不比时刻；
# 超 2 天视为脏 id/跨季复用，回落名字+时间窗（pool-mapping-goals4/01）
_MATCH_KICKOFF_DAY_TOLERANCE = 2


@dataclass
class PoolMatchInput:
    """一期一场对阵（ingest 输入；欧赔为期次页"99 家平均欧指"当前态）。"""

    match_seq: int
    source_match_id: str | None
    league: str
    kickoff_utc: str
    home_team: str
    away_team: str
    euro_odds: tuple[float | None, float | None, float | None]


@dataclass
class PoolShareInput:
    """一期一场三向公众份额（estimated=第三方人气代理 / published=官方公布）。"""

    match_seq: int
    shares: dict[str, float]  # 官方池码 → 份额（0-1）
    votes: dict[str, int] | None = None  # 票数（可选，量级参考）


@dataclass
class PoolSyncStats:
    """一次彩池同步的统计。"""

    source: str = ""
    observed_at: str = ""
    period_nos: list[str] = field(default_factory=list)
    pages: int = 0
    matches: int = 0
    share_rows: int = 0
    missing_shares: int = 0
    parse_version: str = ""
    # 预期当期面空的缺账（ingest-orchestration 票 02；防断供 4 个月重演）。
    # 元素=玩法码（sfc/jqc）或面哨兵 "sfc_last_draw"（票 03：上期彩果面）
    empty_markets: list[str] = field(default_factory=list)


def pool_watermark(conn: sqlite3.Connection) -> str:
    """Return a compact watermark string across pool period/match tables."""
    parts: list[str] = []
    if table_exists(conn, "pool_periods"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(sales_deadline), '') "
            "FROM pool_periods"
        ).fetchone()
        parts.append(f"pp:{r[0]}:{r[1]}:{r[2]}")
    if table_exists(conn, "pool_matches"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM pool_matches"
        ).fetchone()
        parts.append(f"pm:{r[0]}:{r[1]}")
    return "|".join(parts)


# --- 写路径（ingest / AI 代采） ---


def upsert_pool_period(
    conn: sqlite3.Connection,
    market_code: str,
    period_no: str,
    sales_deadline: str | None,
) -> int:
    """按 (market, period_no) 幂等落期次；截止时间以最新同步为准刷新。"""
    conn.execute(
        """
        INSERT INTO pool_periods (market_code, period_no, sales_deadline)
        VALUES (?, ?, ?)
        ON CONFLICT (market_code, period_no)
        DO UPDATE SET sales_deadline = excluded.sales_deadline
        """,
        (market_code, period_no, sales_deadline),
    )
    row = conn.execute(
        "SELECT id FROM pool_periods WHERE market_code = ? AND period_no = ?",
        (market_code, period_no),
    ).fetchone()
    if row is None:  # pragma: no cover - INSERT 成功后必存在
        raise RuntimeError(f"pool_period upsert failed: {market_code}/{period_no}")
    return int(row["id"])


def replace_pool_matches(
    conn: sqlite3.Connection, pool_period_id: int, matches: list[PoolMatchInput]
) -> int:
    """一期对阵当前态整组刷新（场序唯一；欧赔为页面当前值，非时序）。"""
    conn.execute("DELETE FROM pool_matches WHERE pool_period_id = ?", (pool_period_id,))
    conn.executemany(
        """
        INSERT INTO pool_matches
        (pool_period_id, match_seq, source_match_id, league, kickoff_utc,
         home_team, away_team, euro_odds_h, euro_odds_d, euro_odds_a)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                pool_period_id,
                m.match_seq,
                m.source_match_id,
                m.league,
                m.kickoff_utc,
                m.home_team,
                m.away_team,
                *m.euro_odds,
            )
            for m in matches
        ],
    )
    return len(matches)


def planned_public_share_beats(
    sales_deadline_utc: str,
    *,
    leads_minutes: Sequence[int] = PUBLIC_SHARE_BEAT_LEADS_MINUTES,
) -> list[str]:
    """Return pre-deadline UTC ISO beat timestamps for public-share capture."""
    deadline_dt = _parse_utc_dt(sales_deadline_utc)
    if deadline_dt is None:
        raise ValueError(
            "sales_deadline_utc must be a valid timezone-aware ISO timestamp"
        )
    out: list[str] = []
    for lead in leads_minutes:
        if isinstance(lead, bool) or lead <= 0:
            raise ValueError(f"lead minutes must be positive, got {lead!r}")
        beat_dt = deadline_dt - timedelta(minutes=int(lead))
        out.append(beat_dt.isoformat(timespec="seconds"))
    return out


def _canonical_utc_iso(dt: datetime) -> str:
    if dt.microsecond == 0:
        return dt.isoformat(timespec="seconds")
    return dt.isoformat()


def _validate_sales_progress(sales_progress_yuan: float | None) -> float | None:
    if sales_progress_yuan is None:
        return None
    if (
        isinstance(sales_progress_yuan, bool)
        or not math.isfinite(sales_progress_yuan)
        or sales_progress_yuan < 0.0
    ):
        msg = (
            f"sales_progress_yuan must be finite and >= 0, got {sales_progress_yuan!r}"
        )
        raise ValueError(msg)
    return float(sales_progress_yuan)


def _build_measured_share_params(
    pool_period_id: int,
    rows: Sequence[PoolShareInput],
    *,
    source: str,
    captured_at: str,
    digest: str,
    progress_val: float | None,
) -> list[tuple[object, ...]]:
    params: list[tuple[object, ...]] = []
    for row in rows:
        meta_obj: dict[str, object] = {"raw_sha256": digest}
        if row.votes is not None:
            meta_obj["votes"] = row.votes
        if progress_val is not None:
            meta_obj["sales_progress_yuan"] = progress_val
        meta_json = json.dumps(meta_obj, ensure_ascii=False)
        for code in _ALLOWED_PUBLIC_SHARE_CODES:
            if code not in row.shares:
                continue
            share_val = row.shares[code]
            if (
                isinstance(share_val, bool)
                or not math.isfinite(share_val)
                or not (0.0 <= share_val <= 1.0)
            ):
                raise ValueError(
                    f"match_seq={row.match_seq} code={code} share out of [0, 1]:"
                    f" {share_val!r}"
                )
            params.append(
                (
                    pool_period_id,
                    row.match_seq,
                    code,
                    float(share_val),
                    MEASURED_SHARE_SOURCE,
                    source,
                    captured_at,
                    meta_json,
                )
            )
    return params


def ingest_measured_public_shares(
    conn: sqlite3.Connection,
    pool_period_id: int,
    rows: Sequence[PoolShareInput],
    *,
    source: str,
    captured_at: str,
    raw_payload_sha256: str,
    sales_progress_yuan: float | None = None,
) -> int:
    """
    写入经时点与原文哈希校验的赛前实测公众份额（``origin='measured'``）。

    硬守卫（Ex-E6）：
    - 期次必须存在且具有可解析的 UTC-aware ``sales_deadline``；
    - ``captured_at`` 必须为 UTC-aware ISO 且严格满足 ``<= sales_deadline``；
    - ``source`` 与 ``raw_payload_sha256`` 必须非空；
    - 拒绝一切晚到/缺时点快照，严禁污染 ``origin='measured'``。
    """
    clean_source = source.strip()
    if not clean_source:
        raise ValueError("source must be a non-empty string")
    digest = raw_payload_sha256.strip()
    if not digest:
        raise ValueError("raw_payload_sha256 must be a non-empty string")
    captured_dt = _parse_utc_dt(captured_at)
    if captured_dt is None:
        raise ValueError("captured_at must be a valid timezone-aware ISO timestamp")
    deadline_raw = pool_period_deadline(conn, pool_period_id)
    deadline_dt = _parse_utc_dt(deadline_raw)
    if deadline_dt is None:
        raise ValueError(
            f"pool_period_id={pool_period_id} is missing a valid sales_deadline"
        )
    if captured_dt > deadline_dt:
        raise ValueError(
            f"captured_at={captured_at!r} exceeds sales_deadline={deadline_raw!r};"
            " post-deadline snapshots cannot enter origin='measured'"
        )
    progress_val = _validate_sales_progress(sales_progress_yuan)
    params = _build_measured_share_params(
        pool_period_id,
        rows,
        source=clean_source,
        captured_at=_canonical_utc_iso(captured_dt),
        digest=digest,
        progress_val=progress_val,
    )
    if not params:
        return 0
    conn.executemany(
        """
        INSERT INTO public_shares
        (pool_period_id, match_seq, selection_code, share, origin, source,
         captured_at, meta)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        params,
    )
    return len(params)


def insert_public_shares(
    conn: sqlite3.Connection,
    pool_period_id: int,
    rows: list[PoolShareInput],
    *,
    origin: str,
    source: str,
    captured_at: str,
) -> int:
    """追加一版三向份额快照（append-only 语义，读取取最新 captured_at）。"""
    params: list[tuple[object, ...]] = []
    for row in rows:
        for code in _ALLOWED_PUBLIC_SHARE_CODES:
            if code not in row.shares:
                continue
            meta = (
                json.dumps({"votes": row.votes}, ensure_ascii=False)
                if row.votes
                else None
            )
            params.append(
                (
                    pool_period_id,
                    row.match_seq,
                    code,
                    row.shares[code],
                    origin,
                    source,
                    captured_at,
                    meta,
                )
            )
    conn.executemany(
        """
        INSERT INTO public_shares
        (pool_period_id, match_seq, selection_code, share, origin, source,
         captured_at, meta)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        params,
    )
    return len(params)


def seed_carryover_rollover_in(
    conn: sqlite3.Connection,
    pool_period_id: int,
    rollover_in: float,
    *,
    observed_at: str | None = None,
) -> bool:
    """
    Seed pre-sale ``rollover_in`` from prior draw balance without overriding manuals.

    Records ``published_at`` and ``prize_tiers={"source": "sporttery-carryover"}``
    so pre-sale PIT checks (``is_pool_state_visible_asof``) admit the carryover
    while still protecting drawn results, measured sales, and manual overrides.
    Returns ``True`` when inserted/updated, ``False`` when preserved.
    """
    if rollover_in < 0.0:
        return False
    pub_at = observed_at or utc_now_iso()
    carry_tiers = json.dumps({"source": "sporttery-carryover"}, ensure_ascii=False)
    existing = conn.execute(
        "SELECT sales_amount, rollover_in, prize_tiers, published_at, published_date"
        " FROM pool_states WHERE pool_period_id = ?",
        (pool_period_id,),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO pool_states "
            "(pool_period_id, sales_amount, rollover_in, prize_tiers, published_at, "
            "published_date) VALUES (?, NULL, ?, ?, ?, NULL)",
            (pool_period_id, float(rollover_in), carry_tiers, pub_at),
        )
        return True
    existing_tiers: dict[str, object] | None = None
    raw_tiers = existing["prize_tiers"]
    if isinstance(raw_tiers, str) and raw_tiers.strip():
        try:
            parsed = json.loads(raw_tiers)
            if isinstance(parsed, dict):
                existing_tiers = parsed
        except json.JSONDecodeError:
            existing_tiers = None
    has_draw_keys = bool(
        existing_tiers
        and any(k in existing_tiers for k in ("sfc", "jqc", "bqc", "tiers"))
    )
    has_manual_source = bool(
        existing_tiers
        and existing_tiers.get("source") not in (None, "sporttery-carryover")
    )
    # Never overwrite drawn results, measured sales, manual overrides, or higher roll.
    has_authoritative = (
        (existing["sales_amount"] is not None and float(existing["sales_amount"]) > 0.0)
        or existing["published_date"] is not None
        or has_draw_keys
        or has_manual_source
    )
    if has_authoritative:
        return False
    prev_roll = float(existing["rollover_in"] or 0.0)
    if rollover_in <= prev_roll:
        return False
    conn.execute(
        "UPDATE pool_states "
        "SET rollover_in = ?, "
        "published_at = COALESCE(published_at, ?), "
        "prize_tiers = COALESCE(prize_tiers, ?) "
        "WHERE pool_period_id = ?",
        (float(rollover_in), pub_at, carry_tiers, pool_period_id),
    )
    return True


@dataclass(frozen=True)
class SalesVolumePrior:
    """Pre-G3 lightweight pre-sale sales volume interval prior (yuan)."""

    market_code: str
    low_yuan: float
    median_yuan: float
    high_yuan: float
    rollover_boost_factor: float
    source: str = "sales_volume_prior_pre_g3_v1"


# Frozen pre-G3 median baseline volumes (yuan) from local 1,600+ official draws.
_PRESALE_VOLUME_BASE: dict[str, tuple[float, float]] = {
    # market_code -> (weekday_median_yuan, weekend_median_yuan)
    "ttt14": (22_000_000.0, 36_000_000.0),
    "pick9": (18_000_000.0, 32_000_000.0),
    "goals4": (4_500_000.0, 7_500_000.0),
    "htft6": (3_200_000.0, 5_500_000.0),
}


def estimate_presale_sales_volume(
    market_code: str,
    *,
    sales_deadline_utc: str | None = None,
    rollover_in: float = 0.0,
) -> SalesVolumePrior:
    """Estimate pre-sale sales volume interval ``(low, median, high)`` in yuan."""
    weekday_med, weekend_med = _PRESALE_VOLUME_BASE.get(
        market_code, (10_000_000.0, 18_000_000.0)
    )
    is_weekend = True
    if sales_deadline_utc:
        try:
            dt = datetime.fromisoformat(sales_deadline_utc.replace("Z", "+00:00"))
            # Friday(4)/Saturday(5)/Sunday(6) deadlines carry weekend volume.
            is_weekend = dt.weekday() >= 4  # noqa: PLR2004
        except ValueError:
            is_weekend = True
    base = weekend_med if is_weekend else weekday_med
    roll = max(0.0, float(rollover_in))
    # High rollover draws extra handle: capped smoothly at 1.45x.
    boost = min(1.45, 1.0 + 0.18 * (roll / 20_000_000.0)) if roll > 0.0 else 1.0
    median = round(base * boost, 2)
    return SalesVolumePrior(
        market_code=market_code,
        low_yuan=round(median * 0.72, 2),
        median_yuan=median,
        high_yuan=round(median * 1.35, 2),
        rollover_boost_factor=round(boost, 4),
    )


def upsert_pool_state(  # noqa: PLR0913 — 存储口参数随列走（source/published_date 同型）
    conn: sqlite3.Connection,
    pool_period_id: int,
    *,
    sales_amount: float | None,
    rollover_in: float | None,
    prize_tiers: dict[str, object] | None,
    published_at: str | None,
    source: str,
    published_date: str | None = None,
) -> None:
    """
    写入/刷新一期资金状态（pool_states 为"最新状态"表，同值重放幂等）。

    用于 AI 代采（票 43 兜底层）：代理读官方公布销量/滚存 → 结构化 → 本入口，
    source 记 ``agent``；官方四源直接 GET 全不可得（见票 43 实证）。
    ``published_date``（北京日历日）= 开奖时刻只有日精度时的诚实落点——
    ``published_at`` 不造假时刻（srct-identity-repair 批 2，533 伪赛前
    开奖时点根因）。
    """
    existing = conn.execute(
        "SELECT sales_amount, rollover_in, prize_tiers, published_at, published_date"  # noqa: S608 常量拼接
        + " FROM pool_states WHERE pool_period_id = ?",
        (pool_period_id,),
    ).fetchone()
    tiers_json = json.dumps(prize_tiers, ensure_ascii=False) if prize_tiers else None
    if existing is None:
        conn.execute(
            """
            INSERT INTO pool_states
            (pool_period_id, sales_amount, rollover_in, prize_tiers, published_at,
             published_date)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                pool_period_id,
                sales_amount,
                rollover_in,
                tiers_json,
                published_at,
                published_date,
            ),
        )
        return
    # 同值幂等；新值覆盖（状态表语义：最新公布为准）
    same = (
        existing["sales_amount"] == sales_amount
        and existing["rollover_in"] == rollover_in
        and existing["prize_tiers"] == tiers_json
        and existing["published_at"] == published_at
        and existing["published_date"] == published_date
    )
    if not same:
        conn.execute(
            """
            UPDATE pool_states
            SET sales_amount = ?, rollover_in = ?, prize_tiers = ?, published_at = ?,
                published_date = ?
            WHERE pool_period_id = ?
            """,
            (
                sales_amount,
                rollover_in,
                tiers_json,
                published_at,
                published_date,
                pool_period_id,
            ),
        )


def record_pool_sync_run(conn: sqlite3.Connection, stats: PoolSyncStats) -> int:
    """写一次同步元信息行（append-only 触发器拦改删；最新行即状态）。"""
    cur = conn.execute(
        """
        INSERT INTO pool_sync_runs
        (source, observed_at, period_nos, pages, matches, share_rows,
         missing_shares, parse_version, empty_markets, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            stats.source,
            stats.observed_at or utc_now_iso(),
            json.dumps(stats.period_nos),
            stats.pages,
            stats.matches,
            stats.share_rows,
            stats.missing_shares,
            stats.parse_version,
            json.dumps(stats.empty_markets),
            utc_now_iso(),
        ),
    )
    conn.commit()
    if not cur.lastrowid:
        raise RuntimeError("pool_sync_runs INSERT 未产生 rowid")
    return int(cur.lastrowid)


def latest_period_and_deadline(
    conn: sqlite3.Connection, market_code: str
) -> tuple[str | None, str | None]:
    """库内某市场最新期号与最新截止时刻（晨检漂移面；无期 (None, None)）。"""
    row = conn.execute(
        """
            SELECT MAX(period_no) AS p, MAX(sales_deadline) AS d
            FROM pool_periods WHERE market_code = ?
        """,
        (market_code,),
    ).fetchone()
    return (
        str(row["p"]) if row and row["p"] else None,
        str(row["d"]) if row and row["d"] else None,
    )


def latest_pool_sync_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """最近一次彩池同步元信息（无同步史返回 None）。"""
    return conn.execute(
        "SELECT * FROM pool_sync_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()


def pool_period_id(
    conn: sqlite3.Connection, market_code: str, period_no: str
) -> int | None:
    """期号 → pool_period_id（无该期次返回 None）。"""
    row = conn.execute(
        "SELECT id FROM pool_periods WHERE market_code = ? AND period_no = ?",
        (market_code, period_no),
    ).fetchone()
    return int(row["id"]) if row is not None else None


def pool_period_exists(conn: sqlite3.Connection, pool_period_id: int) -> bool:
    """期次身份是否存在（池票落库前校验，票 04 范围③）。"""
    row = conn.execute(
        "SELECT 1 FROM pool_periods WHERE id = ?", (pool_period_id,)
    ).fetchone()
    return row is not None


def pool_period_count(conn: sqlite3.Connection) -> int:
    """已采集期次总数（同步状态端点用）。"""
    row = conn.execute("SELECT COUNT(*) AS n FROM pool_periods").fetchone()
    return int(row["n"]) if row is not None else 0


def pool_period_meta(
    conn: sqlite3.Connection, pool_period_ids: list[int]
) -> dict[int, tuple[str, str]]:
    """期次 id → (market_code, period_no)（计税归集读面；缺行不返回）。"""
    if not pool_period_ids:
        return {}
    marks = ",".join("?" * len(pool_period_ids))
    rows = conn.execute(
        f"SELECT id, market_code, period_no FROM pool_periods WHERE id IN ({marks})",  # noqa: S608 占位符拼接
        pool_period_ids,
    ).fetchall()
    return {int(r["id"]): (str(r["market_code"]), str(r["period_no"])) for r in rows}


def pool_period_deadline(conn: sqlite3.Connection, pool_period_id: int) -> str | None:
    """一期销售截止时间（无则 None）。"""
    row = conn.execute(
        "SELECT sales_deadline FROM pool_periods WHERE id = ?", (pool_period_id,)
    ).fetchone()
    return (
        str(row["sales_deadline"])
        if row is not None and row["sales_deadline"]
        else None
    )


# --- 读路径（API 视图组装） ---


def _escape_like(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_pool_periods(  # noqa: PLR0913 - 期次列表过滤/分页/轻量摘要读口
    conn: sqlite3.Connection,
    market_code: str = "ttt14",
    *,
    limit: int | None = None,
    offset: int = 0,
    status: str | None = None,
    summary_only: bool = False,
    q: str | None = None,
    now_iso: str | None = None,
) -> list[sqlite3.Row]:
    """期次列表（CTE 预聚合场次数/份额时点/开赛窗口，支持分页、状态与期号检索）。"""
    where_clauses = ["p.market_code = ?"]
    params: list[object] = [market_code]

    if q is not None and q.strip():
        where_clauses.append("p.period_no LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(q.strip())}%")

    if status == "unknown":
        where_clauses.append("(ma.last_kickoff IS NULL OR ma.last_kickoff = '')")
    elif status == "finished":
        cutoff = now_iso or utc_now_iso()
        where_clauses.append(
            "ma.last_kickoff IS NOT NULL AND ma.last_kickoff != '' "
            "AND ma.last_kickoff <= ?"
        )
        params.append(cutoff)
    elif status == "on_sale":
        cutoff = now_iso or utc_now_iso()
        where_clauses.append(
            "ma.last_kickoff IS NOT NULL AND ma.last_kickoff != '' "
            "AND ma.last_kickoff > ?"
        )
        params.append(cutoff)

    if summary_only:
        state_select = (
            "st.sales_amount, st.rollover_in, NULL AS prize_tiers, "
            "json_extract("
            "  CASE WHEN json_valid(st.prize_tiers) THEN st.prize_tiers END, "
            "  '$.bonus_yuan'"
            ") AS bonus_yuan_raw, "
            "json_extract("
            "  CASE WHEN json_valid(st.prize_tiers) THEN st.prize_tiers END, "
            "  '$.source'"
            ") AS state_source, "
            "CASE WHEN st.pool_period_id IS NOT NULL "
            "THEN 1 ELSE 0 END AS has_state_row"
        )
    else:
        state_select = (
            "st.sales_amount, st.rollover_in, st.prize_tiers, "
            "NULL AS bonus_yuan_raw, NULL AS state_source, "
            "CASE WHEN st.pool_period_id IS NOT NULL "
            "THEN 1 ELSE 0 END AS has_state_row"
        )

    sql = f"""
        WITH match_agg AS (
            SELECT pool_period_id,
                   COUNT(*) AS match_count,
                   MIN(kickoff_utc) AS first_kickoff,
                   MAX(kickoff_utc) AS last_kickoff
            FROM pool_matches
            GROUP BY pool_period_id
        ),
        share_agg AS (
            SELECT pool_period_id,
                   MAX(captured_at) AS shares_captured_at
            FROM public_shares
            GROUP BY pool_period_id
        )
        SELECT p.id, p.period_no, p.sales_deadline,
               COALESCE(ma.match_count, 0) AS match_count,
               sa.shares_captured_at,
               {state_select},
               st.published_at AS sales_published_at,
               ma.first_kickoff,
               ma.last_kickoff
        FROM pool_periods p
        LEFT JOIN match_agg ma ON ma.pool_period_id = p.id
        LEFT JOIN share_agg sa ON sa.pool_period_id = p.id
        LEFT JOIN pool_states st ON st.pool_period_id = p.id
        WHERE {" AND ".join(where_clauses)}
        ORDER BY p.period_no DESC
    """  # noqa: S608 - 仅静态 SQL 片段与参数化占位符
    if limit is not None:
        sql += " LIMIT ? OFFSET ?"
        params.extend([limit, max(0, offset)])
    elif offset > 0:
        sql += " LIMIT -1 OFFSET ?"
        params.append(offset)
    return conn.execute(sql, tuple(params)).fetchall()


def pool_matches_for_period(
    conn: sqlite3.Connection, pool_period_id: int
) -> list[sqlite3.Row]:
    """一期对阵（按场序）。"""
    return conn.execute(
        """
        SELECT match_seq, source_match_id, league, kickoff_utc, home_team, away_team,
               euro_odds_h, euro_odds_d, euro_odds_a
        FROM pool_matches WHERE pool_period_id = ? ORDER BY match_seq
        """,
        (pool_period_id,),
    ).fetchall()


def _origin_rank(origin: str) -> int:
    return 1 if origin == MEASURED_SHARE_SOURCE else 0


def latest_shares_for_period(
    conn: sqlite3.Connection,
    pool_period_id: int,
    *,
    cutoff_utc: str | None = None,
) -> dict[int, dict[str, float]]:
    """
    每场最新一版赛前可用份额（官方池码 → 份额）。

    读取 ``origin IN ('measured', 'estimated')``，严格受
    ``min(cutoff_utc, sales_deadline)`` 约束（当 ``sales_deadline`` 存在时），
    并按 ``match_seq`` 优先选取 ``'measured'`` 覆盖遗留 ``'estimated'``。
    """
    deadline_raw = pool_period_deadline(conn, pool_period_id)
    deadline_dt = _parse_utc_dt(deadline_raw)
    if cutoff_utc is not None:
        cutoff_dt = _parse_utc_dt(effective_presale_cutoff(cutoff_utc, deadline_raw))
        if cutoff_dt is None:
            return {}
    else:
        cutoff_dt = deadline_dt

    rows = conn.execute(
        """
        SELECT match_seq, selection_code, share, origin, captured_at
        FROM public_shares
        WHERE pool_period_id = ? AND origin IN ('measured', 'estimated')
        """,
        (pool_period_id,),
    ).fetchall()
    best_key: dict[int, tuple[int, datetime | None, str]] = {}
    out: dict[int, dict[str, float]] = {}
    for row in rows:
        captured_raw = str(row["captured_at"])
        obs_dt = _parse_utc_dt(captured_raw)
        if cutoff_dt is not None and (obs_dt is None or obs_dt > cutoff_dt):
            continue
        seq = int(row["match_seq"])
        rank = _origin_rank(str(row["origin"]))
        prev = best_key.get(seq)
        # Rank measured > estimated, then newest timestamp (UTC-aware when available).
        same_origin_newer = (
            prev is not None
            and rank == prev[0]
            and (
                (obs_dt is not None and prev[1] is not None and obs_dt > prev[1])
                or (obs_dt is not None and prev[1] is None)
                or (obs_dt is None and prev[1] is None and captured_raw > prev[2])
            )
        )
        same_slot = (
            prev is not None
            and rank == prev[0]
            and (
                (obs_dt is not None and prev[1] is not None and obs_dt == prev[1])
                or (obs_dt is None and prev[1] is None and captured_raw == prev[2])
            )
        )
        if prev is None or rank > prev[0] or same_origin_newer:
            best_key[seq] = (rank, obs_dt, captured_raw)
            out[seq] = {str(row["selection_code"]): float(row["share"])}
        elif same_slot:
            out[seq][str(row["selection_code"])] = float(row["share"])
    return out


def is_pool_state_visible_asof(row: sqlite3.Row, cutoff_utc: str) -> bool:
    """
    判定 ``pool_states`` 行在售前 ``cutoff_utc`` 时点是否合法可见（严格 PIT）。

    - ``published_at`` 存在：须可解析为 UTC-aware 且 ``<= cutoff_utc``；
    # 仅日精度 published_date（北京日历日）：仅在严格早于截止北京日历日时可见
    # （当日开奖时刻未知，默认屏蔽以防开奖后销量/pool_after 泄漏）；
    - 两者皆空：售前口径 fail-closed 屏蔽。
    """
    cutoff_dt = _parse_utc_dt(cutoff_utc)
    if cutoff_dt is None:
        return False
    pub_at = row["published_at"]
    if pub_at is not None and str(pub_at).strip():
        pub_dt = _parse_utc_dt(str(pub_at))
        return pub_dt is not None and pub_dt <= cutoff_dt
    pub_date_raw = (
        row["published_date"] if "published_date" in row.keys() else None  # noqa: SIM118
    )
    if pub_date_raw is not None and str(pub_date_raw).strip():
        try:
            pub_date = datetime.fromisoformat(str(pub_date_raw).strip()).date()
        except ValueError:
            return False
        return pub_date < cutoff_dt.astimezone(CST).date()
    return False


def pool_state_for_period(
    conn: sqlite3.Connection,
    pool_period_id: int,
    *,
    cutoff_utc: str | None = None,
) -> sqlite3.Row | None:
    """
    一期资金状态（无 AI 代采/官方数据时 None）。

    传入 ``cutoff_utc`` 时屏蔽一切发布于截止时刻之后的开奖后行
    （防止官方 ``sales_amount`` 与 ``pool_after`` 误入售前估值）。
    """
    row = conn.execute(
        "SELECT * FROM pool_states WHERE pool_period_id = ?", (pool_period_id,)
    ).fetchone()
    if row is None:
        return None
    if cutoff_utc is not None and not is_pool_state_visible_asof(row, cutoff_utc):
        return None
    return row


def pool_period_with_state(
    conn: sqlite3.Connection, pool_period_id: int
) -> sqlite3.Row | None:
    """一期元数据 + 最新奖池开奖状态（结算编排读口，SQL 归 data 域）。"""
    return conn.execute(
        """
        SELECT p.id, p.market_code, p.period_no, p.sales_deadline,
               s.sales_amount, s.rollover_in, s.prize_tiers, s.published_at
        FROM pool_periods p
        LEFT JOIN pool_states s ON s.pool_period_id = p.id
        WHERE p.id = ?
        """,
        (pool_period_id,),
    ).fetchone()


def settled_state_rows(
    conn: sqlite3.Connection,
    *,
    published_from: str | None = None,
    published_to: str | None = None,
) -> list[sqlite3.Row]:
    """
    已发布奖池结构期次（autoresearch 票 04 S5 回看底盘）。

    pool_periods × pool_states 连表（无 state 的期次缺席——未兑付不回看），
    按市场+期号排序输出；published_from/to（含端）按发布日过滤。
    """
    clauses: list[str] = []
    params: list[str] = []
    # 发布日 = date(published_at) 或日精度行的 published_date（批 2：
    # 日期精度开奖时刻不再展开成假 00:00，NULL published_at 不丢行）
    if published_from is not None:
        clauses.append("COALESCE(date(s.published_at), s.published_date) >= ?")
        params.append(published_from)
    if published_to is not None:
        clauses.append("COALESCE(date(s.published_at), s.published_date) <= ?")
        params.append(published_to)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return conn.execute(
        f"""
        SELECT p.market_code, p.period_no, p.sales_deadline,
               s.sales_amount, s.rollover_in, s.prize_tiers, s.published_at,
               s.published_date
        FROM pool_states s
        JOIN pool_periods p ON p.id = s.pool_period_id
        {where}
        ORDER BY p.market_code, p.period_no
        """,  # noqa: S608 — where 子句为固定白名单片段，值全参数化
        params,
    ).fetchall()


def quarantine_pool_state(
    conn: sqlite3.Connection,
    market_code: str,
    period_no: str,
    *,
    reason: str,
    detail: str = "",
) -> None:
    """
    登记一期状态隔离（v69 表；srct-identity-repair 批 2）。

    当前态登记：同期重复登记以最新 reason/detail 为准（created_at 保首登
    时刻）；``resolved_at`` 由 :func:`resolve_pool_quarantine` 写解除。
    """
    conn.execute(
        """
        INSERT INTO pool_state_quarantine
            (market_code, period_no, reason, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(market_code, period_no) DO UPDATE SET
            reason = excluded.reason,
            detail = excluded.detail
        """,
        (market_code, period_no, reason, detail, utc_now_iso()),
    )


def resolve_pool_quarantine(
    conn: sqlite3.Connection,
    market_code: str,
    period_no: str,
    *,
    detail: str = "",
) -> None:
    """解除一期隔离（取得原证治愈后调用；隔离史行保留）。"""
    conn.execute(
        """
        UPDATE pool_state_quarantine
        SET resolved_at = ?
        WHERE market_code = ? AND period_no = ? AND resolved_at IS NULL
        """,
        (utc_now_iso(), market_code, period_no),
    )
    if detail:
        conn.execute(
            """
            UPDATE pool_state_quarantine
            SET detail = detail || ' | ' || ?
            WHERE market_code = ? AND period_no = ?
            """,
            (detail, market_code, period_no),
        )


def pool_quarantine_rows(
    conn: sqlite3.Connection, *, unresolved_only: bool = True
) -> list[sqlite3.Row]:
    """隔离登记清单（批 2 报告/验收查询用）。"""
    where = "WHERE resolved_at IS NULL" if unresolved_only else ""
    query = f"""
        SELECT market_code, period_no, reason, detail, created_at, resolved_at
        FROM pool_state_quarantine {where}
        ORDER BY market_code, period_no
        """  # noqa: S608 — where 为固定白名单两态片段，无外部输入
    return conn.execute(query).fetchall()


def market_period_nos(conn: sqlite3.Connection, market_code: str) -> list[str]:
    """某市场全部期号（升序；zucai 错键治愈候选推导等属主外读取口）。"""
    rows = conn.execute(
        "SELECT period_no FROM pool_periods WHERE market_code = ? ORDER BY period_no",
        (market_code,),
    ).fetchall()
    return [str(row["period_no"]) for row in rows]


#: 足彩名单里一场的主客对 (home_team, away_team)
PoolListedPair = tuple[str, str]

#: 竞彩 matchId → 该场在名单里出现过的主客对（去重排序；缺键 = 不在名单）。
#: :func:`pool_match_orders` 的返回形状，也是研究侧方向审计的入参形状。
PoolOrders = Mapping[str, Sequence[PoolListedPair]]


def pool_match_orders(conn: sqlite3.Connection) -> PoolOrders:
    """
    足彩官方名单按竞彩 matchId 列的主客序（只读；身份裁决队列的方向证据）。

    ``{竞彩 matchId: [(home_team, away_team), ...]}``：同一场进多期/多玩法
    只留互异的主客对并排序——跨期序不一致时都保留，不替调用方挑。名单序 =
    竞彩赔率/赛果帧序，比的是 SP 载荷的名字字段；匹配在研究侧纯函数里做，
    本函数只出名单。

    号段护栏——只读官方采集器（``ingest/zucai_official``）写的行。
    ``source_match_id`` 历史上两段号共用一列：

    - 官方足彩的 ``infohubMatchId``：与竞彩 matchId 同源，是这里要的键；
    - 源B 时代（2026-09-25 判死留档）``ingest/zucai`` 写的澳客场次 mid：
      另一套命名空间（实测 1331808 型；``ingest/srcb`` 读同一列时另设守卫）。

    竞彩 matchId 已知样本从 102xxxx（2024）涨到 204xxxx（2026），与澳客
    mid 的 133xxxx 段数值区间相交——撞号会凭空造出名单对。判据不猜 id 形状
    （老期竞彩 ID 另有 5 位形态），也不走 ``pool_sync_runs`` 的期次来源
    （日志里的期号不带玩法码，也不记本期是否重写了对阵），而用两个写入方
    的行级不变量：官方解析器恒写三向空欧赔，澳客解析器带 mid 的行必带主/客
    欧赔——「三向欧赔全空」恰好划开两段号（测试钉住此前提）。
    """
    orders: dict[str, list[PoolListedPair]] = {}
    for row in conn.execute(
        """
        SELECT DISTINCT source_match_id, home_team, away_team
        FROM pool_matches
        WHERE source_match_id IS NOT NULL
          AND euro_odds_h IS NULL
          AND euro_odds_d IS NULL
          AND euro_odds_a IS NULL
        ORDER BY source_match_id, home_team, away_team
        """
    ):
        orders.setdefault(str(row["source_match_id"]), []).append(
            (str(row["home_team"]), str(row["away_team"]))
        )
    return orders


def pool_listings_for_fixtures(
    conn: sqlite3.Connection, fixture_ids: Sequence[int]
) -> dict[int, list[dict[str, object]]]:
    """
    Bulk fetch official pool period listings keyed by ``fixture_id`` (MD-04).

    Joins via official ``infohubMatchId`` invariant (three-way euro odds NULL) so
    legacy Aoke mids sharing the integer range never collide. Uses a two-step
    lookup across attached ``reference.match_codes`` and ``catalog.pool_matches``
    so SQLite does not build a transient automatic covering index on every call.
    """
    if not fixture_ids:
        return {}
    unique_ids = sorted({int(fid) for fid in fixture_ids})
    fid_placeholders = ", ".join("?" for _ in unique_ids)
    mc_rows = conn.execute(
        f"""
        SELECT fixture_id, source_match_id
        FROM match_codes
        WHERE kind = 'jingcai'
          AND source_match_id IS NOT NULL
          AND fixture_id IN ({fid_placeholders})
        """,  # noqa: S608
        tuple(unique_ids),
    ).fetchall()
    if not mc_rows:
        return {}
    sid_to_fids: dict[str, list[int]] = {}
    for row in mc_rows:
        sid = str(row[1])
        fid = int(row[0])
        fids_for_sid = sid_to_fids.setdefault(sid, [])
        if fid not in fids_for_sid:
            fids_for_sid.append(fid)
    unique_sids = sorted(sid_to_fids)
    sid_placeholders = ", ".join("?" for _ in unique_sids)
    rows = conn.execute(
        f"""
        SELECT DISTINCT pm.source_match_id, pp.market_code, pp.period_no, pm.match_seq
        FROM pool_matches pm
        JOIN pool_periods pp ON pp.id = pm.pool_period_id
        WHERE pm.source_match_id IN ({sid_placeholders})
          AND pm.euro_odds_h IS NULL
          AND pm.euro_odds_d IS NULL
          AND pm.euro_odds_a IS NULL
        ORDER BY pp.period_no DESC, pm.match_seq ASC
        """,  # noqa: S608
        tuple(unique_sids),
    ).fetchall()
    out: dict[int, list[dict[str, object]]] = {}
    seen: set[tuple[int, str, str, int]] = set()
    for row in rows:
        sid = str(row[0])
        game_raw = str(row[1] or "ttt14")
        if game_raw not in ("ttt14", "pick9", "goals4", "htft6"):
            continue
        period = str(row[2])
        slot_no = int(row[3])
        for fid in sid_to_fids.get(sid, ()):
            key = (fid, game_raw, period, slot_no)
            if key in seen:
                continue
            seen.add(key)
            out.setdefault(fid, []).append(
                {
                    "game": game_raw,
                    "period": period,
                    "slot_no": slot_no,
                }
            )
    return out


def pool_state_counts(conn: sqlite3.Connection) -> tuple[int, int]:
    """（已发布结构期数, 其中滚存携带期数）——S5 周报存量摘要。"""
    row = conn.execute(
        "SELECT COUNT(*) AS c, COALESCE(SUM(rollover_in > 0), 0) AS ri FROM pool_states"
    ).fetchone()
    if row is None:  # pragma: no cover - 聚合查询恒有一行
        return (0, 0)
    return int(row["c"]), int(row["ri"])


def shares_captured_at(conn: sqlite3.Connection, pool_period_id: int) -> str | None:
    """一期最新份额快照的观测时点（无快照 None）。"""
    row = conn.execute(
        "SELECT MAX(captured_at) AS latest FROM public_shares WHERE pool_period_id = ?",
        (pool_period_id,),
    ).fetchone()
    return str(row["latest"]) if row is not None and row["latest"] else None


def parimutuel_odds(share: float) -> float:
    """
    估计派彩赔率（抽水折算）：返奖率 / 公众份额。

    share → 0 时赔率发散，调用方需用 :func:`parimutuel_ev` 的护栏。
    """
    return POOL_RETURN_RATE / share


def parimutuel_ev(prob: float, share: float) -> float | None:
    """
    彩池口径单场 EV = p × (返奖率/share) − 1；缺份额返回 None。

    护栏：share<=0（无分布数据）→ None（诚实降级，不伪造无穷赔率）。
    未建模：price impact（个人量级可忽略）与分彩风险（派彩是随机变量，
    v1 用均值口径——见模块 docstring 三修正说明）。
    """
    if share <= 0:
        return None
    return prob * parimutuel_odds(share) - 1.0


def devig_euro_odds(
    odds: tuple[float | None, float | None, float | None],
) -> tuple[float, float, float] | None:
    """期次页三向"99 家平均欧指"去水 → 概率（Shin，与欧共识同法）。"""
    home, draw, away = odds
    if home is None or draw is None or away is None:
        return None
    if home <= 0 or draw <= 0 or away <= 0:
        return None
    return cast("tuple[float, float, float]", om.shin_implied((home, draw, away)))


# 前缀匹配的最短长度护栏（过短的缩写名前缀会误命中他队）
_NAME_PREFIX_MIN_CHARS = 2


def names_match(pool_name: str, fixture_name: str) -> bool:
    """
    池侧名 vs 库内全名的宽松匹配（互为前缀，去空白）。

    源B 缩写名时代路径，官方源全名同走此兜底——id 直连的回落段
    （pool-mapping-goals4/01）。
    """
    a = pool_name.replace(" ", "")
    b = fixture_name.replace(" ", "")
    if a == b:
        return True
    return (_prefix(a, b)) or (_prefix(b, a))


def _prefix(short: str, long_name: str) -> bool:
    """判断 short 是否为 long_name 的足够长前缀。"""
    return len(short) >= _NAME_PREFIX_MIN_CHARS and long_name.startswith(short)


def match_fixture_id(
    conn: sqlite3.Connection,
    kickoff_utc: str,
    home_team: str,
    away_team: str,
    *,
    source_match_id: str | None = None,
) -> int | None:
    """
    池场次 → 竞彩 fixture_id（无映射 None）。

    优先 source_match_id 直连（官方池 infohubMatchId 与竞彩 match_codes 同源
    id，pool-mapping-goals4/01）：官方池 kickoff 只有日期精度（落北京当日
    00:00），名字+时间容差路径对晚场系统性 miss，id 直连是设计本意。id 唯一
    命中且开球日（北京钟面）与池日期差 ≤2 天才采用；歧义或日期打架回落
    名字+窗路径（对老期次/无 id 行仍有效）。

    场次 SQL 归 fixtures 仓储（ADR 0008）：id 查询与候选集都在 fx_store，
    名字+时间容差匹配在纯 Python 层完成。
    """
    if source_match_id:
        hit = fx_store.unique_jc_fixture_by_source_match(conn, source_match_id)
        if hit is not None:
            fixture_id, jc_kickoff = hit
            pool_date = datetime.fromisoformat(kickoff_utc).astimezone(CST).date()
            jc_date = datetime.fromisoformat(jc_kickoff).astimezone(CST).date()
            if abs((jc_date - pool_date).days) <= _MATCH_KICKOFF_DAY_TOLERANCE:
                return fixture_id
    kickoff = datetime.fromisoformat(kickoff_utc)
    base = kickoff.astimezone(CST).date()
    candidates = fx_store.fixtures_for_business_dates(
        conn, [(base + timedelta(days=offset)).isoformat() for offset in (-1, 0, 1)]
    )
    for row in candidates:
        candidate_kickoff = datetime.fromisoformat(str(row["kickoff_utc"]))
        if abs((candidate_kickoff - kickoff).total_seconds()) > (
            _MATCH_KICKOFF_TOLERANCE_SECONDS
        ):
            continue
        if names_match(home_team, str(row["home_team"])) and names_match(
            away_team, str(row["away_team"])
        ):
            return int(row["id"])
    return None


def model_prob_for_fixture(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> dict[str, float] | None:
    """
    映射成功时取 as_of 前最新 ML Forecast 的 had 边际（h/d/a）。

    与票 41 注级快照同读取口径（防时间泄漏：issued_at <= as_of）。
    """
    from goalx_backend.modelling.forecast import (  # noqa: PLC0415 局部导入避免环
        forecast_matrix_from_payload,
        latest_forecast_asof,
    )

    row = latest_forecast_asof(conn, fixture_id, as_of, track="ml")
    if row is None:
        return None
    payload = json.loads(str(row["payload"]))
    matrix = forecast_matrix_from_payload(payload)
    had = matrix.had()
    return {s: had[s] for s in SELECTIONS}


# ---- 期次读模型（票 08 自 api/pool.py 下沉）：概率源策略 + 三向视图 ----
# 视图模型先前在 betting/pool_strategy 定义（review-20260928/02），随策略
# 所需的读模型装配一起归 data 域正典（先例 data/today.py）；
# betting/pool_strategy 保持纯函数决策层，反向引本模块。

# 一场一选的三向顺序：官方池码 + 中文标签 + had 字母（视图装配用）
_POOL_TRIPLE = (("3", "胜", "h"), ("1", "平", "d"), ("0", "负", "a"))
# goals4（四场进球）档位：每场主/客各选 0/1/2/3+ 档，3+ 聚尾
_GOALS4_BAND_LABELS = {0: "0球", 1: "1球", 2: "2球", 3: "3+球"}
# htft6（六场半全场）标准九态顺序与中文标签（storage_schemas.py 同序）
_HTFT6_OPTIONS: tuple[tuple[str, str], ...] = (
    ("hh", "胜胜"),
    ("hd", "胜平"),
    ("ha", "胜负"),
    ("dh", "平胜"),
    ("dd", "平平"),
    ("da", "平负"),
    ("ah", "负胜"),
    ("ad", "负平"),
    ("aa", "负负"),
)


def market_code_for_period(conn: sqlite3.Connection, pool_period_id: int) -> str:
    """期次所属玩法码（selections 形状分支用；期次行必在，缺行返回空串）。"""
    row = conn.execute(
        "SELECT market_code FROM pool_periods WHERE id = ?", (pool_period_id,)
    ).fetchone()
    return str(row["market_code"]) if row else ""


def model_goal_bands_for_fixture(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> dict[str, float] | None:
    """
    映射成功时取 as_of 前最新 ML Forecast 的进球档边际（goals4 面）。

    PIT 口径同 model_prob_for_fixture（issued_at <= as_of）。档位聚合单源
    在 ScoreMatrix.goals4_bands（票 10）。
    """
    matrix = _ml_matrix_for_fixture(conn, fixture_id, as_of)
    return matrix.goals4_bands() if matrix is not None else None


def model_goals4_joint_for_fixture(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> dict[str, dict[str, float]] | None:
    """
    映射成功时取 as_of 前最新 ML Forecast 的同场档位联合（票 10）。

    比分矩阵格聚合（主客档相关，非边际连乘——路线 D 红线）；边缘和恒等
    于 model_goal_bands_for_fixture。
    """
    matrix = _ml_matrix_for_fixture(conn, fixture_id, as_of)
    return matrix.goals4_joint() if matrix is not None else None


def model_hafu_for_fixture(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> dict[str, float] | None:
    """映射成功时取 as_of 前最新 ML Forecast 的半全场九态边际（htft6 面）。"""
    matrix = _ml_matrix_for_fixture(conn, fixture_id, as_of)
    return matrix.hafu() if matrix is not None else None


def _round_simplex_4dp(probs: Sequence[float]) -> list[float]:
    """将概率单纯形按最大余数法四舍五入至 4 位小数，严格保证和 == 1.0。"""
    total = sum(probs)
    if total <= 0.0:
        return [round(p, 4) for p in probs]
    scaled = [(max(0.0, p) / total) * 10_000.0 for p in probs]
    units = [math.floor(x) for x in scaled]
    remainder = 10_000 - sum(units)
    if remainder > 0:
        order = sorted(
            range(len(probs)),
            key=lambda idx: (scaled[idx] - units[idx], probs[idx]),
            reverse=True,
        )
        for idx in order[:remainder]:
            units[idx] += 1
    return [u / 10_000.0 for u in units]


def _ml_matrix_for_fixture(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> ScoreMatrix | None:
    """as_of 前最新 ML Forecast 的比分矩阵（无预测返回 None）。"""
    from goalx_backend.modelling.forecast import (  # noqa: PLC0415 局部导入避免环
        forecast_matrix_from_payload,
        latest_forecast_asof,
    )

    row = latest_forecast_asof(conn, fixture_id, as_of, track="ml")
    if row is None:
        return None
    payload = json.loads(str(row["payload"]))
    return forecast_matrix_from_payload(payload)


class PoolSelectionView(BaseModel):
    """彩池口径选择档（ttt14 三向 h/d/a；goals4 进球档 h0..h3/a0..a3）。"""

    code: str
    label: str
    prob: float | None = None  # 概率（ttt14: 模型/欧指去水；goals4: 仅模型档位边际）
    prob_source: str  # model | euro_devig | none
    share: float | None = None  # 公众份额（实测=源B 存量；缺位时用去水代理）
    # measured | diagnostic_proxy_share | none（严禁代理份额冒充实测）
    share_source: str = "none"
    share_uncertainty: float | None = None  # 代理份额相对不确定度（实测为 None）
    share_low: float | None = None  # 份额敏感性下界（代理份额附带）
    share_high: float | None = None  # 份额敏感性上界（代理份额附带）
    implied_odds: float | None = None  # 估计派彩赔率 = 返奖率/share
    ev: float | None = None  # p × 估计赔率 − 1（缺份额 None）


class PoolMatchView(BaseModel):
    """一期一场对阵。"""

    match_seq: int
    source_match_id: str | None = None
    league: str
    kickoff_utc: str
    home_team: str
    away_team: str
    fixture_id: int | None = None  # 映射到的竞彩场次（无则 None）
    selections: list[PoolSelectionView]
    probability_version: str | None = None
    probability_identified: bool = False
    # goals4 同场档位联合（票 10）：joint["h{i}"]["a{j}"]=P(主 i 档且客 j 档)，
    # 比分矩阵格聚合——主客档相关，不得按边际连乘（路线 D 红线）；
    # 边缘和 == selections 档位概率。非 goals4 / 无预测恒 None。
    goals4_joint: dict[str, dict[str, float]] | None = None


def match_rows_with_fixture_ids(
    conn: sqlite3.Connection, pool_period_id: int
) -> list[tuple[sqlite3.Row, int | None]]:
    """期次对阵行 + 逐行桥接 fixture_id（详情/搏冷/证据卡共用的逐行骨架）。"""
    return [
        (
            row,
            match_fixture_id(
                conn,
                str(row["kickoff_utc"]),
                str(row["home_team"]),
                str(row["away_team"]),
                source_match_id=(
                    str(row["source_match_id"]) if row["source_match_id"] else None
                ),
            ),
        )
        for row in pool_matches_for_period(conn, pool_period_id)
    ]


def projected_wdl_shares(
    conn: sqlite3.Connection, fixture_id: int | None, as_of: str
) -> dict[str, float]:
    """
    份额投影器 P0：JC 官方 had 隐含概率 → 公众份额先验（票 07）。

    零参数先验（normalized_implied，naive 去水）；三腿缺一/非正即无投影
    （不造半套）。goals4 无 JC 对应玩法，不走投影（诚实保持缺位）。
    PIT 纪律与读面其余部分同口径：as-of 有效观测价（observed_at 未知旧行
    不进锚，票 01 同语义），历史读不漏未来调盘。
    """
    if fixture_id is None:
        return {}
    odds_map = fx_store.latest_odds_by_selection_asof(
        conn, fixture_id, "had", "sporttery", as_of
    )
    try:
        triple = tuple(odds_map[sel][0] for sel in SELECTIONS)
    except KeyError:
        return {}
    if any(odds <= 0 for odds in triple):
        return {}
    probs = om.normalized_implied(triple)
    return {
        _HAD_TO_WDL[sel]: float(prob)
        for sel, prob in zip(SELECTIONS, probs, strict=True)
    }


def _wdl_selection_views(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    fixture_id: int | None,
    shares_seq: dict[str, float],
    now: str,
) -> list[PoolSelectionView]:
    """ttt14 三向选择档（模型 → 欧指去水兜底 → none）。"""
    model_prob = (
        model_prob_for_fixture(conn, fixture_id, now)
        if fixture_id is not None
        else None
    )
    devig = devig_euro_odds(
        (row["euro_odds_h"], row["euro_odds_d"], row["euro_odds_a"])
    )
    # 实测份额缺位 → 投影 P0（JC had 隐含先验；有实测整场用实测不混装）
    projected = {} if shares_seq else projected_wdl_shares(conn, fixture_id, now)
    selection_views: list[PoolSelectionView] = []
    for position, (code, label, had) in enumerate(_POOL_TRIPLE):
        if model_prob is not None:
            prob, source = model_prob[had], "model"
        elif devig is not None:
            prob, source = devig[position], "euro_devig"
        else:
            prob, source = None, "none"
        share = shares_seq.get(code)
        if share is None:
            share = projected.get(code)
        share_source = (
            "measured"
            if code in shares_seq
            else DIAGNOSTIC_PROXY_SHARE
            if share is not None
            else "none"
        )
        is_proxy = share_source == DIAGNOSTIC_PROXY_SHARE and share is not None
        share_uncertainty = PROXY_SHARE_UNCERTAINTY if is_proxy else None
        share_low = (
            round(max(1e-6, share * (1.0 - PROXY_SHARE_UNCERTAINTY)), 4)
            if is_proxy
            else None
        )
        share_high = (
            round(min(1.0, share * (1.0 + PROXY_SHARE_UNCERTAINTY)), 4)
            if is_proxy
            else None
        )
        implied = parimutuel_odds(share) if share else None
        ev = (
            parimutuel_ev(prob, share)
            if prob is not None and share is not None
            else None
        )
        selection_views.append(
            PoolSelectionView(
                code=had,
                label=label,
                prob=round(prob, 4) if prob is not None else None,
                prob_source=source,
                share=round(share, 4) if share is not None else None,
                share_source=share_source,
                share_uncertainty=share_uncertainty,
                share_low=share_low,
                share_high=share_high,
                implied_odds=round(implied, 2) if implied else None,
                ev=round(ev, 4) if ev is not None else None,
            )
        )
    return selection_views


def _goals4_selection_views(
    conn: sqlite3.Connection,
    fixture_id: int | None,
    shares_seq: dict[str, float],
    now: str,
) -> list[PoolSelectionView]:
    """goals4 进球档（8 档/场）：概率只认 ML 档位边际，无三向兜底。"""
    bands = (
        model_goal_bands_for_fixture(conn, fixture_id, now)
        if fixture_id is not None
        else None
    )
    selection_views: list[PoolSelectionView] = []
    for side, side_label in (("h", "主"), ("a", "客")):
        for band in range(4):
            code = f"{side}{band}"
            prob = bands.get(code) if bands is not None else None
            source = "model" if prob is not None else "none"
            share = shares_seq.get(code)
            implied = parimutuel_odds(share) if share else None
            ev = (
                parimutuel_ev(prob, share)
                if prob is not None and share is not None
                else None
            )
            selection_views.append(
                PoolSelectionView(
                    code=code,
                    label=f"{side_label}{_GOALS4_BAND_LABELS[band]}",
                    prob=round(prob, 4) if prob is not None else None,
                    prob_source=source,
                    share=round(share, 4) if share is not None else None,
                    share_source="measured" if code in shares_seq else "none",
                    implied_odds=round(implied, 2) if implied else None,
                    ev=round(ev, 4) if ev is not None else None,
                )
            )
    return selection_views


def _htft6_selection_views(
    conn: sqlite3.Connection,
    fixture_id: int | None,
    shares_seq: dict[str, float],
    now: str,
) -> list[PoolSelectionView]:
    """htft6 六场半全场（9 态/场 hh..aa）：赛前比分矩阵 hafu() 边际（总和恒为 1.0）。"""
    hafu = (
        model_hafu_for_fixture(conn, fixture_id, now)
        if fixture_id is not None
        else None
    )
    rounded_probs = (
        _round_simplex_4dp([float(hafu[code]) for code, _ in _HTFT6_OPTIONS])
        if hafu is not None
        else None
    )
    selection_views: list[PoolSelectionView] = []
    for idx, (code, label) in enumerate(_HTFT6_OPTIONS):
        raw_prob = float(hafu[code]) if hafu is not None else None
        prob = rounded_probs[idx] if rounded_probs is not None else None
        source = "model" if prob is not None else "none"
        share = shares_seq.get(code)
        implied = parimutuel_odds(share) if share else None
        ev = (
            parimutuel_ev(raw_prob, share)
            if raw_prob is not None and share is not None
            else None
        )
        selection_views.append(
            PoolSelectionView(
                code=code,
                label=label,
                prob=prob,
                prob_source=source,
                share=round(share, 4) if share is not None else None,
                share_source="measured" if code in shares_seq else "none",
                implied_odds=round(implied, 2) if implied else None,
                ev=round(ev, 4) if ev is not None else None,
            )
        )
    return selection_views


def effective_presale_cutoff(now_iso: str, sales_deadline: str | None) -> str:
    """售前观测截止时刻 = min(now, sales_deadline)（无法解析时保守保留 now）。"""
    if sales_deadline is None:
        return now_iso
    now_dt = _parse_utc_dt(now_iso)
    dl_dt = _parse_utc_dt(sales_deadline)
    if now_dt is not None and dl_dt is not None and dl_dt < now_dt:
        return sales_deadline
    return now_iso


def match_views(
    conn: sqlite3.Connection, pool_period_id: int, now: str
) -> list[PoolMatchView]:
    """期次 → 选择档视图列表（ttt14 三向 / goals4 进球档；详情与生成器共用）。"""
    market_code = market_code_for_period(conn, pool_period_id)
    deadline = pool_period_deadline(conn, pool_period_id)
    cutoff_utc = effective_presale_cutoff(now, deadline)
    shares = latest_shares_for_period(conn, pool_period_id, cutoff_utc=cutoff_utc)
    views: list[PoolMatchView] = []
    for row, fixture_id in match_rows_with_fixture_ids(conn, pool_period_id):
        seq = int(row["match_seq"])
        shares_seq = shares.get(seq, {})
        goals4_joint: dict[str, dict[str, float]] | None = None
        if market_code == "goals4":
            selection_views = _goals4_selection_views(
                conn, fixture_id, shares_seq, cutoff_utc
            )
            if fixture_id is not None:
                joint = model_goals4_joint_for_fixture(conn, fixture_id, cutoff_utc)
                if joint is not None:
                    goals4_joint = {
                        h: {a: round(p, 6) for a, p in row.items()}
                        for h, row in joint.items()
                    }
        elif market_code == "htft6":
            selection_views = _htft6_selection_views(
                conn, fixture_id, shares_seq, cutoff_utc
            )
        else:
            selection_views = _wdl_selection_views(
                conn, row, fixture_id, shares_seq, cutoff_utc
            )
        views.append(
            PoolMatchView(
                match_seq=seq,
                source_match_id=row["source_match_id"],
                league=str(row["league"] or ""),
                kickoff_utc=str(row["kickoff_utc"]),
                home_team=str(row["home_team"]),
                away_team=str(row["away_team"]),
                fixture_id=fixture_id,
                selections=selection_views,
                goals4_joint=goals4_joint,
            )
        )
    return views


def _parse_utc_dt(raw: str | None) -> datetime | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def extract_bonus_yuan(prize_tiers_raw: object) -> float:
    """从 ``pool_states.prize_tiers`` JSON 中安全提取官方派奖金额（缺省 0）。"""
    if prize_tiers_raw is None:
        return 0.0
    data: object = prize_tiers_raw
    if isinstance(prize_tiers_raw, str):
        try:
            data = json.loads(prize_tiers_raw)
        except json.JSONDecodeError:
            return 0.0
    if isinstance(data, Mapping):
        val = data.get("bonus_yuan")
        if isinstance(val, int | float) and not isinstance(val, bool) and val >= 0:
            return float(val)
    return 0.0


def extract_bonus_split(prize_tiers_raw: object) -> dict[str, float | None]:
    """安全提取专项派奖的一/二等奖分拆金额与独立封顶。"""
    out: dict[str, float | None] = {
        "bonus_1": 0.0,
        "bonus_2": 0.0,
        "bonus_1_cap": None,
        "bonus_2_cap": None,
    }
    if prize_tiers_raw is None:
        return out
    data: object = prize_tiers_raw
    if isinstance(prize_tiers_raw, str):
        try:
            data = json.loads(prize_tiers_raw)
        except json.JSONDecodeError:
            return out
    if not isinstance(data, Mapping):
        return out
    for key, cap_key in (("bonus_1", "bonus_1_cap"), ("bonus_2", "bonus_2_cap")):
        val = data.get(key)
        if isinstance(val, int | float) and not isinstance(val, bool) and val >= 0:
            out[key] = float(val)
        cap_val = data.get(cap_key)
        if (
            isinstance(cap_val, int | float)
            and not isinstance(cap_val, bool)
            and cap_val > 0
        ):
            out[cap_key] = float(cap_val)
    if (out["bonus_1"] or 0.0) == 0.0 and (out["bonus_2"] or 0.0) == 0.0:
        total = data.get("bonus_yuan")
        if isinstance(total, int | float) and not isinstance(total, bool) and total > 0:
            out["bonus_1"] = float(total)
    return out


def public_share_snapshot_count(
    conn: sqlite3.Connection, pool_period_id: int, *, cutoff_utc: str | None = None
) -> int:
    """统计指定期次在截止时刻前（含）采集到的 ``public_shares`` 快照批次数。"""
    cutoff_dt = _parse_utc_dt(cutoff_utc) if cutoff_utc is not None else None
    rows = conn.execute(
        "SELECT DISTINCT captured_at FROM public_shares WHERE pool_period_id = ?",
        (pool_period_id,),
    ).fetchall()
    if cutoff_dt is None:
        return len(rows)
    seen: set[datetime] = set()
    for row in rows:
        obs_dt = _parse_utc_dt(str(row[0]))
        if obs_dt is not None and obs_dt <= cutoff_dt:
            seen.add(obs_dt)
    return len(seen)


def public_share_drift_by_match(
    conn: sqlite3.Connection, pool_period_id: int, *, cutoff_utc: str | None = None
) -> dict[int, dict[str, float]]:
    """
    计算赛前多时点 ``public_shares`` 热度漂移（``latest - earliest``，严格 PIT）。

    按 UTC-aware ``datetime`` 精确排序与截断（消除非零时区偏移与亚秒串序偏差）。
    仅在至少存在 2 个不同 ``captured_at`` 快照时返回漂移差值。
    """
    cutoff_dt = _parse_utc_dt(cutoff_utc) if cutoff_utc is not None else None
    rows = conn.execute(
        """
        SELECT match_seq, selection_code, share, captured_at
        FROM public_shares
        WHERE pool_period_id = ?
        """,
        (pool_period_id,),
    ).fetchall()
    series: dict[tuple[int, str], list[tuple[datetime, float]]] = {}
    for row in rows:
        obs_dt = _parse_utc_dt(str(row["captured_at"]))
        if obs_dt is None:
            continue
        if cutoff_dt is not None and obs_dt > cutoff_dt:
            continue
        code = str(row["selection_code"])
        had_key = _WDL_TO_HAD.get(code, code)
        key = (int(row["match_seq"]), had_key)
        series.setdefault(key, []).append((obs_dt, float(row["share"])))
    drift: dict[int, dict[str, float]] = {}
    for (seq, had_key), points in series.items():
        if len({ts for ts, _ in points}) < 2:  # noqa: PLR2004
            continue
        points.sort(key=lambda item: item[0])
        delta = round(points[-1][1] - points[0][1], 4)
        drift.setdefault(seq, {})[had_key] = delta
    return drift


PoolStatus = Literal["dormant", "active"]


def evaluate_pool_regime(
    sales_amount: float | None,
    rollover_in: float | None,
    *,
    bonus_yuan: float = 0.0,
    rollover_threshold: float = 5_000_000.0,
    base_ratio: float = 0.65,
) -> tuple[PoolStatus, float | None]:
    """单源判定传统足彩奖池状态（``dormant`` / ``active``）与有效返奖率。"""
    if sales_amount is None or not math.isfinite(sales_amount) or sales_amount <= 0.0:
        return "dormant", None
    rollover = float(rollover_in) if rollover_in is not None else 0.0
    bonus = float(bonus_yuan) if math.isfinite(bonus_yuan) else 0.0
    total_pool = sales_amount * base_ratio + rollover + bonus
    eff_return_ratio = total_pool / sales_amount
    rollover_hit = (
        rollover > 0.0 if rollover_threshold <= 0.0 else rollover >= rollover_threshold
    )
    is_active = (rollover_hit or bonus > 0.0) and eff_return_ratio > 1.0
    return ("active" if is_active else "dormant"), eff_return_ratio
