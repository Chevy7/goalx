"""
Polymarket 公开只读微观结构底座与合约结算语义隔离（Ticket 17 / Rule R6）。

合规与安全红线：
- **零密钥、零钱包 SDK、零签名、零网络写请求**；仅允许只读 ``GET`` 与公开
  WebSocket 订阅数据消费；
- 每条市场必须解析并固化 ``contract_semantics``（``90m_3way`` /
  ``to_advance`` / ``outright`` / ``ah_90m`` / ``ou_90m`` / ``unmapped_rule``）
  及 UMA 结算规则原文 SHA-256 哈希；
- 非 ``90m_3way`` 或 ``unmapped_rule`` 合约**硬性禁止**与常规 90 分钟
  ``ScoreMatrix.had()`` 直接计算跨场域价差；
- 影子回放严格按 ``T_decision + reaction_delay`` 之后首帧真实 L2 五档卖盘
  撮合 VWAP，严禁用失真中间价虚报利润，严守 PIT 防穿越。
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore

POLYMARKET_PROVIDER = "polymarket"
MARKETS_DATASET = "polymarket_markets"
ORDERBOOK_DATASET = "polymarket_orderbooks"
TRADES_DATASET = "polymarket_trades"
POLYMARKET_SILVER_VERSION = "polymarket_v1"

#: 标准化试算名义规模（USDC）
DEFAULT_NOTIONAL_LADDER: tuple[float, ...] = (100.0, 500.0, 2000.0)
MAX_L2_LEVELS = 5

ContractSemantics = Literal[
    "90m_3way",
    "to_advance",
    "outright",
    "ah_90m",
    "ou_90m",
    "unmapped_rule",
]

_POSTPONE_RE = re.compile(
    r"([^.]*(?:postponed|abandoned|cancelled|canceled|"
    r"48\s*hours|50[- ]?50|refund)[^.]*\.?)",
    re.IGNORECASE,
)

_OU_LINE_RE = re.compile(
    r"\b(?:over\s*/\s*under|o\s*/\s*u|total\s+goals|"
    r"(?:over|under)\s+\d+(?:\.\d+)?(?!\s*(?:hours?|hrs?|days?|minutes?|mins?|"
    r"seconds?|secs?|weeks?|%)))\b",
    re.IGNORECASE,
)

_NON_3WAY_PROPS = (
    "both teams to score",
    "btts",
    "draw no bet",
    "double chance",
    "exact score",
    "correct score",
    "clean sheet",
    "corner",
    "yellow card",
    "red card",
    "booking",
    "first goal",
    "last goal",
    "anytime goalscorer",
    "goalscorer",
    "half-time",
    "halftime",
    "first half",
    "second half",
)

_TO_ADVANCE_KWS = (
    "to advance",
    "qualify",
    "next round",
    "including extra time",
    "penalty shootout",
    "extra time and penalties count",
)

_OUTRIGHT_KWS = (
    "win the championship",
    "lift the trophy",
    "outright",
    "champion",
)

MarketOutcome = Literal["h", "d", "a"]


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def normalize_utc_iso(raw: str | datetime, label: str = "timestamp") -> str:
    """将带时区 ISO 字符串或 datetime 归一化为标准 UTC ISO-8601（拒绝 naive）。"""
    if isinstance(raw, datetime):
        return _require_aware_utc(raw, label).isoformat(timespec="microseconds")
    text = str(raw).strip()
    if not text:
        raise ValueError(f"{label} 不能为空")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return _require_aware_utc(parsed, label).isoformat(timespec="microseconds")


def classify_contract_semantics(title: str, rules_text: str) -> ContractSemantics:
    """
    依据合约标题与 UMA 结算规则原文确定性分类结算语义（白名单安全优先）。

    规则缺失、非三项衍生玩法（BTTS/DNB/角球/精确比分等）或语义含混时一律
    落 ``unmapped_rule``（硬禁自动估值比较）。
    """
    rules_clean = rules_text.strip()
    if not rules_clean:
        return "unmapped_rule"
    title_low = title.lower()
    rules_low = rules_clean.lower()
    combined = f"{title_low} {rules_low}"
    result: ContractSemantics = "unmapped_rule"

    # 1) 标题优先排除晋级/夺冠，防止规则脚注中的 "do not count" 误放行
    is_to_advance = any(kw in title_low for kw in _TO_ADVANCE_KWS) or (
        any(
            kw in rules_low
            for kw in (
                "to advance",
                "qualify",
                "including extra time",
                "penalty shootout",
            )
        )
        and "extra time and penalties do not count" not in rules_low
    )
    if is_to_advance:
        result = "to_advance"
    elif any(kw in title_low for kw in _OUTRIGHT_KWS) or any(
        kw in rules_low for kw in _OUTRIGHT_KWS
    ):
        result = "outright"
    elif not any(kw in combined for kw in _NON_3WAY_PROPS) and any(
        kw in combined
        for kw in (
            "90 minutes",
            "regular time",
            "stoppage time",
            "extra time and penalties do not count",
        )
    ):
        if any(kw in combined for kw in ("asian handicap", "handicap", "spread")):
            result = "ah_90m"
        elif _OU_LINE_RE.search(combined) is not None:
            result = "ou_90m"
        else:
            result = "90m_3way"
    return result


def extract_postponement_clause(rules_text: str) -> str | None:
    """提取推迟/中断/失效结算条款原文（标注与竞彩跨期退票规则的不对称性）。"""
    match = _POSTPONE_RE.search(rules_text)
    if match is None:
        return None
    return match.group(1).strip()[:280]


def rules_sha256(rules_text: str) -> str:
    """计算 UMA 结算规则原文内容哈希（不可变存证）。"""
    return hashlib.sha256(rules_text.strip().encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OrderbookLevel:
    """L2 单档挂单（价格 ∈ (0, 1]，规模为 USDC 名义额）。"""

    price: float
    size_usdc: float


@dataclass(frozen=True)
class PolymarketMarketRecord:
    """目录层规范化市场快照。"""

    market_id: str
    title: str
    rules_text: str
    rules_hash: str
    contract_semantics: ContractSemantics
    comparable_to_90m_had: bool
    postponement_clause: str | None
    observed_at: datetime
    tick_size: float = 0.01
    fee_bps: float = 0.0
    outcome: MarketOutcome | None = None


@dataclass(frozen=True)
class OrderbookSnapshot:
    """Top-5 L2 订单簿快照（只读录制）。"""

    market_id: str
    observed_at: datetime
    bids: tuple[OrderbookLevel, ...]
    asks: tuple[OrderbookLevel, ...]
    source_ts: datetime | None = None


@dataclass(frozen=True)
class VwapFillResult:
    """指定名义规模吃单 VWAP 滑点试算结果。"""

    notional_usdc: float
    filled_usdc: float
    unfilled_usdc: float
    vwap_price: float | None
    levels_consumed: int
    fully_filled: bool
    slippage_vs_top: float | None


@dataclass(frozen=True)
class SharpMoveSignal:
    """尖锐书商变盘信号（影子回放触发器）。"""

    fixture_key: str
    market_id: str
    triggered_at: datetime
    fair_prob_90m: float
    contract_semantics: ContractSemantics


@dataclass(frozen=True)
class ShadowReplayResult:
    """领先-滞后 + L2 滑点损耗影子回放输出。"""

    status: Literal[
        "simulated",
        "blocked_semantic_mismatch",
        "no_eligible_frame",
        "insufficient_liquidity",
    ]
    market_id: str
    contract_semantics: ContractSemantics
    lag_seconds: float | None
    vwap_price: float | None
    fee_cost: float
    net_edge: float | None
    filled_usdc: float
    unfilled_usdc: float
    note: str = ""


def build_market_record(
    *,
    market_id: str,
    title: str,
    rules_text: str,
    observed_at: datetime,
    tick_size: float = 0.01,
    fee_bps: float = 0.0,
    outcome: MarketOutcome | None = None,
) -> PolymarketMarketRecord:
    """构建带强制 ``contract_semantics`` 与规则哈希的不可变市场记录。"""
    obs_utc = _require_aware_utc(observed_at, "observed_at")
    semantics = classify_contract_semantics(title, rules_text)
    return PolymarketMarketRecord(
        market_id=market_id,
        title=title.strip(),
        rules_text=rules_text.strip(),
        rules_hash=rules_sha256(rules_text),
        contract_semantics=semantics,
        comparable_to_90m_had=semantics == "90m_3way",
        postponement_clause=extract_postponement_clause(rules_text),
        observed_at=obs_utc,
        tick_size=tick_size,
        fee_bps=fee_bps,
        outcome=outcome if semantics == "90m_3way" else None,
    )


def simulate_vwap_fill(
    asks: Sequence[OrderbookLevel],
    notional_usdc: float,
    *,
    max_levels: int = MAX_L2_LEVELS,
) -> VwapFillResult:
    """
    在 Top-N L2 卖盘阶梯上精确模拟吃单 VWAP（严禁用中间价冒充成交均价）。

    ``asks`` 自动按价格升序排列；非法/非正价量跳过。
    """
    if not math.isfinite(notional_usdc) or notional_usdc <= 0.0:
        raise ValueError(f"notional_usdc 须为正有限数，收到 {notional_usdc}")
    valid = sorted(
        (
            lv
            for lv in asks
            if math.isfinite(lv.price)
            and 0.0 < lv.price <= 1.0
            and math.isfinite(lv.size_usdc)
            and lv.size_usdc > 0.0
        ),
        key=lambda lv: lv.price,
    )[:max_levels]
    if not valid:
        return VwapFillResult(
            notional_usdc=notional_usdc,
            filled_usdc=0.0,
            unfilled_usdc=notional_usdc,
            vwap_price=None,
            levels_consumed=0,
            fully_filled=False,
            slippage_vs_top=None,
        )
    remaining = notional_usdc
    weighted_cost = 0.0
    consumed = 0
    for lv in valid:
        if remaining <= 1e-12:  # noqa: PLR2004
            break
        take = min(remaining, lv.size_usdc)
        weighted_cost += take * lv.price
        remaining -= take
        consumed += 1
    filled = notional_usdc - remaining
    vwap = (weighted_cost / filled) if filled > 0.0 else None
    slippage = (vwap - valid[0].price) if vwap is not None else None
    return VwapFillResult(
        notional_usdc=round(notional_usdc, 2),
        filled_usdc=round(filled, 2),
        unfilled_usdc=round(max(0.0, remaining), 2),
        vwap_price=round(vwap, 6) if vwap is not None else None,
        levels_consumed=consumed,
        fully_filled=remaining <= 1e-6,  # noqa: PLR2004
        slippage_vs_top=round(slippage, 6) if slippage is not None else None,
    )


def replay_lead_lag_shadow(
    signal: SharpMoveSignal,
    frames: Sequence[OrderbookSnapshot],
    *,
    reaction_delay_seconds: float = 3.0,
    notional_usdc: float = 500.0,
    fee_bps: float = 0.0,
    decision_cutoff: datetime | None = None,
) -> ShadowReplayResult:
    """
    在录制 L2 订单簿磁带上执行防穿越影子回放（Rule R6）。

    - 非 ``90m_3way`` 合约硬性拦截（``blocked_semantic_mismatch``）；
    - 若传入 ``decision_cutoff``，严格截断其后的全部订单簿帧；
    - 取 ``triggered_at + reaction_delay`` 之后首帧真实卖盘计算 VWAP 与净边际。
    """
    if signal.contract_semantics != "90m_3way":
        return ShadowReplayResult(
            status="blocked_semantic_mismatch",
            market_id=signal.market_id,
            contract_semantics=signal.contract_semantics,
            lag_seconds=None,
            vwap_price=None,
            fee_cost=0.0,
            net_edge=None,
            filled_usdc=0.0,
            unfilled_usdc=notional_usdc,
            note="非 90m_3way 合约严禁与常规 90 分钟胜率直接计算价差",
        )
    trig_utc = _require_aware_utc(signal.triggered_at, "triggered_at")
    earliest_fill = trig_utc + timedelta(seconds=max(0.0, reaction_delay_seconds))
    cutoff_utc = (
        _require_aware_utc(decision_cutoff, "decision_cutoff")
        if decision_cutoff is not None
        else None
    )
    eligible: list[OrderbookSnapshot] = []
    for frame in frames:
        if frame.market_id != signal.market_id:
            continue
        obs = _require_aware_utc(frame.observed_at, "frame.observed_at")
        if obs < earliest_fill:
            continue
        if cutoff_utc is not None and obs > cutoff_utc:
            continue
        eligible.append(frame)
    if not eligible:
        return ShadowReplayResult(
            status="no_eligible_frame",
            market_id=signal.market_id,
            contract_semantics=signal.contract_semantics,
            lag_seconds=None,
            vwap_price=None,
            fee_cost=0.0,
            net_edge=None,
            filled_usdc=0.0,
            unfilled_usdc=notional_usdc,
            note="反应延迟后无可用 L2 订单簿帧",
        )
    chosen = min(eligible, key=lambda f: _require_aware_utc(f.observed_at, "obs"))
    lag_s = (_require_aware_utc(chosen.observed_at, "obs") - trig_utc).total_seconds()
    fill = simulate_vwap_fill(chosen.asks, notional_usdc)
    if fill.vwap_price is None:
        return ShadowReplayResult(
            status="insufficient_liquidity",
            market_id=signal.market_id,
            contract_semantics=signal.contract_semantics,
            lag_seconds=round(lag_s, 3),
            vwap_price=None,
            fee_cost=0.0,
            net_edge=None,
            filled_usdc=0.0,
            unfilled_usdc=fill.unfilled_usdc,
            note="卖盘五档无有效挂单",
        )
    fee_rate = max(0.0, fee_bps) / 10_000.0
    effective_cost = fill.vwap_price + fee_rate
    net_edge = signal.fair_prob_90m - effective_cost
    return ShadowReplayResult(
        status="simulated" if fill.fully_filled else "insufficient_liquidity",
        market_id=signal.market_id,
        contract_semantics=signal.contract_semantics,
        lag_seconds=round(lag_s, 3),
        vwap_price=fill.vwap_price,
        fee_cost=round(fee_rate, 6),
        net_edge=round(net_edge, 6),
        filled_usdc=fill.filled_usdc,
        unfilled_usdc=fill.unfilled_usdc,
    )


def listed_polymarket_sids(
    active_links: Iterable[tuple[str, ContractSemantics]],
) -> frozenset[str]:
    """提取可进入当期班动态扩围的已关联 Polymarket 场次 sid 集合。"""
    return frozenset(
        sid.strip()
        for sid, sem in active_links
        if sid.strip() and sem != "unmapped_rule"
    )


@dataclass(frozen=True)
class PolymarketTradeRecord:
    """公开只读逐笔成交快照（不含任何私钥/账户地址）。"""

    market_id: str
    trade_id: str
    side: Literal["buy", "sell"]
    price: float
    size_usdc: float
    traded_at: datetime


_MARKETS_SCHEMA = pa.schema(
    [
        pa.field("market_id", pa.string()),
        pa.field("fixture_id", pa.int64()),
        pa.field("outcome", pa.string()),
        pa.field("title", pa.string()),
        pa.field("rules_text", pa.string()),
        pa.field("rules_hash", pa.string()),
        pa.field("contract_semantics", pa.string()),
        pa.field("comparable_to_90m_had", pa.bool_()),
        pa.field("postponement_clause", pa.string()),
        pa.field("tick_size", pa.float64()),
        pa.field("fee_bps", pa.float64()),
        pa.field("observed_at", pa.string()),
    ]
)

_ORDERBOOK_SCHEMA = pa.schema(
    [
        pa.field("market_id", pa.string()),
        pa.field("observed_at", pa.string()),
        pa.field("source_ts", pa.string()),
        pa.field("bids_json", pa.string()),
        pa.field("asks_json", pa.string()),
        pa.field("best_bid", pa.float64()),
        pa.field("best_ask", pa.float64()),
    ]
)

_TRADES_SCHEMA = pa.schema(
    [
        pa.field("market_id", pa.string()),
        pa.field("trade_id", pa.string()),
        pa.field("side", pa.string()),
        pa.field("price", pa.float64()),
        pa.field("size_usdc", pa.float64()),
        pa.field("traded_at", pa.string()),
    ]
)


_EPOCH_MS_THRESHOLD = 1e11


def _parse_numeric_epoch(raw: object) -> datetime | None:
    if isinstance(raw, bool):
        return None
    val: float | None = None
    if isinstance(raw, (int, float)):
        val = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if text and re.fullmatch(r"\d+(?:\.\d+)?", text):
            val = float(text)
    if val is None or not math.isfinite(val):
        return None
    sec = val / 1000.0 if val >= _EPOCH_MS_THRESHOLD else val
    try:
        return datetime.fromtimestamp(sec, tz=UTC)
    except (ValueError, OSError, OverflowError):
        return None


def _parse_iso_utc(raw: object, fallback: datetime) -> datetime:
    if isinstance(raw, datetime):
        return _require_aware_utc(raw, "timestamp")
    epoch_dt = _parse_numeric_epoch(raw)
    if epoch_dt is not None:
        return epoch_dt
    if isinstance(raw, str) and raw.strip():
        text = raw.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
            return _require_aware_utc(parsed, "timestamp")
        except ValueError:
            return _require_aware_utc(fallback, "fallback")
    return _require_aware_utc(fallback, "fallback")


def parse_gamma_market_payload(
    payload: Mapping[str, Any], *, observed_at: datetime
) -> PolymarketMarketRecord:
    """解析公开 Gamma GET 市场目录 JSON（零密钥只读）。"""
    market_id = str(payload.get("conditionId") or payload.get("id") or "").strip()
    if not market_id:
        raise ValueError("Polymarket market payload 缺少 conditionId/id")
    title = str(payload.get("question") or payload.get("title") or "").strip()
    rules_text = str(
        payload.get("description") or payload.get("resolutionRules") or ""
    ).strip()
    tick_raw = payload.get("orderPriceMinTickSize", payload.get("tick_size", 0.01))
    fee_raw = payload.get("takerBaseFee", payload.get("fee_bps", 0.0))
    outcome_raw = str(payload.get("outcome") or "").strip().lower()
    outcome: MarketOutcome | None = (
        "h"
        if outcome_raw in {"h", "home"}
        else "d"
        if outcome_raw in {"d", "draw"}
        else "a"
        if outcome_raw in {"a", "away"}
        else None
    )
    return build_market_record(
        market_id=market_id,
        title=title,
        rules_text=rules_text,
        observed_at=observed_at,
        tick_size=float(tick_raw) if tick_raw is not None else 0.01,
        fee_bps=float(fee_raw) if fee_raw is not None else 0.0,
        outcome=outcome,
    )


def _parse_book_levels(
    raw_levels: object, *, descending: bool
) -> tuple[OrderbookLevel, ...]:
    if not isinstance(raw_levels, Sequence) or isinstance(raw_levels, str | bytes):
        return ()
    parsed: list[OrderbookLevel] = []
    for entry in raw_levels:
        if isinstance(entry, Mapping):
            price_raw = entry.get("price")
            size_raw = entry.get("size")
        elif isinstance(entry, Sequence) and len(entry) >= 2:  # noqa: PLR2004
            price_raw, size_raw = entry[0], entry[1]
        else:
            continue
        try:
            price = float(price_raw)
            size = float(size_raw)
        except (TypeError, ValueError):
            continue
        if (
            math.isfinite(price)
            and 0.0 < price <= 1.0
            and math.isfinite(size)
            and size > 0.0
        ):
            parsed.append(OrderbookLevel(price=price, size_usdc=size))
    parsed.sort(key=lambda lv: lv.price, reverse=descending)
    return tuple(parsed[:MAX_L2_LEVELS])


def parse_clob_orderbook_payload(
    payload: Mapping[str, Any], *, observed_at: datetime
) -> OrderbookSnapshot:
    """解析公开 CLOB GET /book 或 WS L2 快照（仅保留 Top-5 买/卖档）。"""
    market_id = str(payload.get("market") or payload.get("asset_id") or "").strip()
    if not market_id:
        raise ValueError("Polymarket orderbook payload 缺少 market/asset_id")
    obs_utc = _require_aware_utc(observed_at, "observed_at")
    ts_raw = payload.get("timestamp")
    source_ts = (
        _parse_iso_utc(ts_raw, obs_utc) if isinstance(ts_raw, str) and ts_raw else None
    )
    bids = _parse_book_levels(payload.get("bids"), descending=True)
    asks = _parse_book_levels(payload.get("asks"), descending=False)
    return OrderbookSnapshot(
        market_id=market_id,
        observed_at=obs_utc,
        bids=bids,
        asks=asks,
        source_ts=source_ts,
    )


def parse_clob_trade_payload(
    payload: Mapping[str, Any], *, market_id: str, observed_at: datetime
) -> PolymarketTradeRecord:
    """解析公开逐笔成交流快照（零钱包/零私钥）。"""
    mid = str(payload.get("market") or market_id).strip()
    trade_id = str(payload.get("id") or payload.get("trade_id") or "").strip()
    if not mid or not trade_id:
        raise ValueError("Polymarket trade payload 缺少 market 或 id")
    side_raw = str(payload.get("side") or "").strip().lower()
    if side_raw not in {"buy", "sell"}:
        raise ValueError(f"非法成交方向 side={side_raw!r}")
    side: Literal["buy", "sell"] = "buy" if side_raw == "buy" else "sell"
    price = float(payload["price"])
    size = float(payload["size"])
    if not (math.isfinite(price) and 0.0 < price <= 1.0):
        raise ValueError(f"非法成交价 price={price}")
    if not (math.isfinite(size) and size > 0.0):
        raise ValueError(f"非法成交额 size={size}")
    traded_at = _parse_iso_utc(payload.get("timestamp"), observed_at)
    return PolymarketTradeRecord(
        market_id=mid,
        trade_id=trade_id,
        side=side,
        price=price,
        size_usdc=size,
        traded_at=traded_at,
    )


def _row_dedup_key(dataset: str, row: Mapping[str, Any]) -> tuple[str, ...]:
    if dataset == TRADES_DATASET:
        return (str(row.get("trade_id") or ""),)
    return (str(row.get("market_id") or ""), str(row.get("observed_at") or ""))


def _write_dataset(
    store: CorpusStore,
    dataset: str,
    rows: list[dict[str, Any]],
    schema: pa.Schema,
    *,
    observed_at_iso: str,
) -> None:
    if not rows:
        return
    bronze_rows: list[dict[str, object]] = [
        {
            "provider": POLYMARKET_PROVIDER,
            "dataset": dataset,
            "sid": str(r.get("trade_id") or r["market_id"]),
            "fetched_at": observed_at_iso,
            "parser_version": POLYMARKET_SILVER_VERSION,
            "raw_sha": hashlib.sha256(
                json.dumps(r, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest(),
            "payload": r,
        }
        for r in rows
    ]
    store.append_bronze(POLYMARKET_PROVIDER, dataset, bronze_rows)
    root = store.silver_path(POLYMARKET_PROVIDER, dataset)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".write.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            merged: dict[tuple[str, ...], dict[str, Any]] = {}
            existing_path = root / "data.parquet"
            if existing_path.is_file():
                for existing_row in pq.read_table(existing_path).to_pylist():
                    merged[_row_dedup_key(dataset, existing_row)] = existing_row
            for row in rows:
                key = _row_dedup_key(dataset, row)
                prev = merged.get(key)
                if prev is not None and dataset == MARKETS_DATASET:
                    # 防止重录时未传 fixture_id/outcome 意外清空既有绑定
                    merged_row = dict(row)
                    if merged_row.get("fixture_id") is None and (
                        prev.get("fixture_id") is not None
                    ):
                        merged_row["fixture_id"] = prev["fixture_id"]
                    if merged_row.get("outcome") is None and (
                        prev.get("outcome") is not None
                    ):
                        merged_row["outcome"] = prev["outcome"]
                    merged[key] = merged_row
                else:
                    merged[key] = row
            all_rows = [merged[k] for k in sorted(merged)]
            silver.write_dataset_file(root, all_rows, schema)
            silver.write_dataset_meta(
                root,
                {
                    "silver_version": POLYMARKET_SILVER_VERSION,
                    "rows": len(all_rows),
                    "built_at": observed_at_iso,
                },
            )
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def record_polymarket_snapshots(
    store: CorpusStore,
    *,
    markets: Sequence[PolymarketMarketRecord] = (),
    orderbooks: Sequence[OrderbookSnapshot] = (),
    trades: Sequence[PolymarketTradeRecord] = (),
    fixture_ids: Mapping[str, int] | None = None,
    observed_at: datetime | None = None,
) -> dict[str, int]:
    """将只读 Polymarket 目录/L2 五档/成交流快照落盘至 CorpusStore Bronze + Silver。"""
    obs_utc = _require_aware_utc(observed_at or datetime.now(UTC), "observed_at")
    obs_iso = obs_utc.isoformat(timespec="seconds")
    fmap = fixture_ids or {}

    market_rows = [
        {
            "market_id": m.market_id,
            "fixture_id": fmap.get(m.market_id),
            "outcome": m.outcome,
            "title": m.title,
            "rules_text": m.rules_text,
            "rules_hash": m.rules_hash,
            "contract_semantics": m.contract_semantics,
            "comparable_to_90m_had": m.contract_semantics == "90m_3way",
            "postponement_clause": m.postponement_clause,
            "tick_size": m.tick_size,
            "fee_bps": m.fee_bps,
            "observed_at": normalize_utc_iso(m.observed_at, "observed_at"),
        }
        for m in markets
    ]
    book_rows = [
        {
            "market_id": b.market_id,
            "observed_at": _require_aware_utc(b.observed_at, "observed_at").isoformat(
                timespec="seconds"
            ),
            "source_ts": (
                _require_aware_utc(b.source_ts, "source_ts").isoformat(
                    timespec="seconds"
                )
                if b.source_ts is not None
                else None
            ),
            "bids_json": json.dumps(
                [
                    {"price": lv.price, "size_usdc": lv.size_usdc}
                    for lv in b.bids[:MAX_L2_LEVELS]
                ],
                ensure_ascii=False,
            ),
            "asks_json": json.dumps(
                [
                    {"price": lv.price, "size_usdc": lv.size_usdc}
                    for lv in b.asks[:MAX_L2_LEVELS]
                ],
                ensure_ascii=False,
            ),
            "best_bid": b.bids[0].price if b.bids else None,
            "best_ask": b.asks[0].price if b.asks else None,
        }
        for b in orderbooks
    ]
    trade_rows = [
        {
            "market_id": t.market_id,
            "trade_id": t.trade_id,
            "side": t.side,
            "price": t.price,
            "size_usdc": t.size_usdc,
            "traded_at": _require_aware_utc(t.traded_at, "traded_at").isoformat(
                timespec="seconds"
            ),
        }
        for t in trades
    ]

    _write_dataset(
        store,
        MARKETS_DATASET,
        market_rows,
        _MARKETS_SCHEMA,
        observed_at_iso=obs_iso,
    )
    _write_dataset(
        store,
        ORDERBOOK_DATASET,
        book_rows,
        _ORDERBOOK_SCHEMA,
        observed_at_iso=obs_iso,
    )
    _write_dataset(
        store,
        TRADES_DATASET,
        trade_rows,
        _TRADES_SCHEMA,
        observed_at_iso=obs_iso,
    )
    return {
        "markets": len(market_rows),
        "orderbooks": len(book_rows),
        "trades": len(trade_rows),
    }


def ensure_empty_polymarket_silver(store: CorpusStore) -> None:
    """Create schema-valid empty Parquet files so DuckDB views register cleanly."""
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    for dataset, schema in (
        (MARKETS_DATASET, _MARKETS_SCHEMA),
        (ORDERBOOK_DATASET, _ORDERBOOK_SCHEMA),
        (TRADES_DATASET, _TRADES_SCHEMA),
    ):
        root = store.silver_path(POLYMARKET_PROVIDER, dataset)
        if (root / "data.parquet").is_file():
            continue
        silver.write_dataset_file(root, [], schema)
        silver.write_dataset_meta(
            root,
            {
                "silver_version": POLYMARKET_SILVER_VERSION,
                "rows": 0,
                "built_at": now_iso,
            },
        )


def _extract_first_clob_token(raw_item: Mapping[str, Any]) -> str | None:
    raw_tokens = raw_item.get("clobTokenIds")
    if isinstance(raw_tokens, str) and raw_tokens.startswith("["):
        try:
            decoded = json.loads(raw_tokens)
        except ValueError:
            return None
        return str(decoded[0]) if isinstance(decoded, list) and decoded else None
    if isinstance(raw_tokens, list) and raw_tokens:
        return str(raw_tokens[0])
    return None


def _parse_gamma_market_entry(
    raw_item: object,
    *,
    obs_utc: datetime,
    links: Mapping[str, tuple[int, MarketOutcome | None]],
) -> tuple[PolymarketMarketRecord, int | None, str | None] | None:
    if not isinstance(raw_item, Mapping):
        return None
    try:
        rec = parse_gamma_market_payload(raw_item, observed_at=obs_utc)
    except (TypeError, ValueError):
        return None
    link_entry = links.get(rec.market_id)
    fixture_id: int | None = None
    if link_entry is not None:
        fixture_id = link_entry[0]
        if link_entry[1] is not None and rec.outcome is None:
            rec = replace(rec, outcome=link_entry[1])
    return rec, fixture_id, _extract_first_clob_token(raw_item)


def _fetch_orderbook_snapshots(
    client: httpx.Client,
    clob_base: str,
    token_targets: Sequence[tuple[str, str]],
    *,
    obs_utc: datetime,
) -> tuple[list[OrderbookSnapshot], int]:
    orderbooks: list[OrderbookSnapshot] = []
    errors = 0
    for market_id, token_id in token_targets:
        try:
            book_resp = client.get(
                f"{clob_base}/book",
                params={"token_id": token_id},
                timeout=10.0,
            )
            book_resp.raise_for_status()
            book_payload = book_resp.json()
            if isinstance(book_payload, Mapping):
                anchored = dict(book_payload)
                anchored["market"] = market_id
                orderbooks.append(
                    parse_clob_orderbook_payload(anchored, observed_at=obs_utc)
                )
        except (httpx.HTTPError, ValueError):
            errors += 1
    return orderbooks, errors


def collect_public_polymarket_snapshots(
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    linked_markets: Mapping[str, tuple[int, MarketOutcome | None]] | None = None,
    limit: int = 30,
    observed_at: datetime | None = None,
) -> dict[str, object]:
    """Read-only public GET shadow recorder for Polymarket soccer markets & L2."""
    ensure_empty_polymarket_silver(store)
    if not settings.polymarket_enabled:
        return {"status": "disabled", "markets": 0, "orderbooks": 0, "trades": 0}
    obs_utc = _require_aware_utc(observed_at or datetime.now(UTC), "observed_at")
    gamma_base = settings.polymarket_gamma_url.rstrip("/")
    clob_base = settings.polymarket_clob_url.rstrip("/")
    try:
        resp = client.get(
            f"{gamma_base}/events",
            params={
                "active": "true",
                "closed": "false",
                "tag_slug": "soccer",
                "limit": str(limit),
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("polymarket gamma fetch degraded: {}", exc)
        return {
            "status": "degraded",
            "error": f"{type(exc).__name__}: {exc}"[:160],
            "markets": 0,
            "orderbooks": 0,
            "trades": 0,
        }
    raw_entries = payload if isinstance(payload, list) else []
    items: list[object] = []
    for entry in raw_entries:
        if isinstance(entry, Mapping) and isinstance(entry.get("markets"), list):
            items.extend(entry["markets"])
        else:
            items.append(entry)
        if len(items) >= limit:
            break
    items = items[:limit]
    links = linked_markets or {}
    markets: list[PolymarketMarketRecord] = []
    fixture_ids: dict[str, int] = {}
    token_targets: list[tuple[str, str]] = []
    for raw_item in items:
        parsed = _parse_gamma_market_entry(raw_item, obs_utc=obs_utc, links=links)
        if parsed is None:
            continue
        rec, fid, token_id = parsed
        markets.append(rec)
        if fid is not None:
            fixture_ids[rec.market_id] = fid
        if token_id is not None:
            token_targets.append((rec.market_id, token_id))
    orderbooks, err_count = _fetch_orderbook_snapshots(
        client, clob_base, token_targets[:limit], obs_utc=obs_utc
    )
    counts = record_polymarket_snapshots(
        store,
        markets=markets,
        orderbooks=orderbooks,
        trades=(),
        fixture_ids=fixture_ids,
        observed_at=obs_utc,
    )
    return {
        "status": "ok" if err_count == 0 else "partial",
        **counts,
        "book_errors": err_count,
    }


def _decode_levels(raw: object) -> tuple[OrderbookLevel, ...]:
    if not isinstance(raw, str) or not raw:
        return ()
    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    out: list[OrderbookLevel] = []
    if not isinstance(items, list):
        return ()
    for item in items:
        if isinstance(item, dict) and "price" in item and "size_usdc" in item:
            out.append(
                OrderbookLevel(
                    price=float(item["price"]), size_usdc=float(item["size_usdc"])
                )
            )
    return tuple(out[:MAX_L2_LEVELS])


def _load_latest_orderbooks(
    duck_con: duckdb.DuckDBPyConnection, *, as_of_utc: str | None
) -> dict[str, dict[str, Any]]:
    books_by_id: dict[str, dict[str, Any]] = {}
    try:
        b_where = (
            "WHERE TRY_CAST(observed_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)"
            if as_of_utc is not None
            else ""
        )
        b_params: list[object] = [as_of_utc] if as_of_utc is not None else []
        for row in duck_con.execute(
            f"""
            SELECT market_id, observed_at, bids_json, asks_json
            FROM polymarket_orderbooks
            {b_where}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY market_id
                ORDER BY TRY_CAST(observed_at AS TIMESTAMPTZ) DESC NULLS LAST
            ) = 1
            """,  # noqa: S608 literal view name with dynamic WHERE clause
            b_params,
        ).fetchall():
            books_by_id[str(row[0])] = {
                "observed_at": str(row[1]),
                "bids": _decode_levels(row[2]),
                "asks": _decode_levels(row[3]),
            }
    except duckdb.Error:
        return {}
    return books_by_id


def read_polymarket_shadow_rows(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    fixture_id: int | None = None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    """无锁读取最新 Polymarket 目录与 L2 五档快照（缺视图/文件时诚实返回空）。"""
    if duck_con is None:
        return []
    as_of_utc = normalize_utc_iso(as_of, "as_of") if as_of is not None else None
    try:
        existing = {
            row[0]
            for row in duck_con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main'"
            ).fetchall()
        }
        if MARKETS_DATASET not in existing:
            return []
        where_parts: list[str] = []
        params: list[object] = []
        if fixture_id is not None:
            where_parts.append("fixture_id = ?")
            params.append(fixture_id)
        if as_of_utc is not None:
            where_parts.append(
                "TRY_CAST(observed_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)"
            )
            params.append(as_of_utc)
        where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        market_rows = duck_con.execute(
            f"""
            SELECT market_id, fixture_id, outcome, title, rules_hash,
                   contract_semantics, postponement_clause, fee_bps, observed_at
            FROM polymarket_markets
            {where_sql}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY market_id
                ORDER BY TRY_CAST(observed_at AS TIMESTAMPTZ) DESC NULLS LAST
            ) = 1
            ORDER BY TRY_CAST(observed_at AS TIMESTAMPTZ) DESC NULLS LAST,
                     market_id ASC
            """,  # noqa: S608 literal view name with dynamic WHERE clause
            params,
        ).fetchall()
    except duckdb.Error:
        return []
    if not market_rows:
        return []

    books_by_id = (
        _load_latest_orderbooks(duck_con, as_of_utc=as_of_utc)
        if ORDERBOOK_DATASET in existing
        else {}
    )

    results: list[dict[str, Any]] = []
    for row in market_rows:
        mid = str(row[0])
        semantics = str(row[5] or "unmapped_rule")
        outcome = str(row[2]) if row[2] in {"h", "d", "a"} else None
        book = books_by_id.get(mid)
        bids = book["bids"] if book is not None else ()
        asks = book["asks"] if book is not None else ()
        results.append(
            {
                "market_id": mid,
                "fixture_id": int(row[1]) if row[1] is not None else None,
                "outcome": outcome if semantics == "90m_3way" else None,
                "title": str(row[3] or ""),
                "rules_hash": str(row[4] or ""),
                "contract_semantics": semantics,
                # 强制语义隔离：非 90m_3way 永远不可直比 90m HAD
                "comparable_to_90m_had": semantics == "90m_3way",
                "postponement_clause": str(row[6]) if row[6] is not None else None,
                "fee_bps": float(row[7] or 0.0),
                "observed_at": book["observed_at"] if book is not None else str(row[8]),
                "bids": bids,
                "asks": asks,
            }
        )
    return results
