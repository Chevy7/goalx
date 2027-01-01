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
- L2 VWAP 滑点模拟、领先-滞后影子回放与三向合成纯计算已归位至
  ``goalx_backend.evaluation.polymarket_replay``。
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import uuid
from collections.abc import AsyncIterable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq
from loguru import logger

from goalx_backend.config import Settings
from goalx_backend.data.corpus_store import CorpusStore

POLYMARKET_PROVIDER = "polymarket"
MARKETS_DATASET = "polymarket_markets"
ORDERBOOK_DATASET = "polymarket_orderbooks"
TRADES_DATASET = "polymarket_trades"
POLYMARKET_SILVER_VERSION = "polymarket_v2"
MIN_FREE_DISK_BYTES = 2 * 1024**3
DEFAULT_MAX_MARKETS = 500
DEFAULT_PAGE_SIZE = 100
BOOTSTRAP_PARTITION_DATE = "1970-01-01"
BOOTSTRAP_PART_NAME = "part-bootstrap.parquet"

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
    """Top-5 L2 订单簿快照（只读录制，含可选 Yes/No 双簿）。"""

    market_id: str
    observed_at: datetime
    bids: tuple[OrderbookLevel, ...]
    asks: tuple[OrderbookLevel, ...]
    source_ts: datetime | None = None
    no_bids: tuple[OrderbookLevel, ...] = ()
    no_asks: tuple[OrderbookLevel, ...] = ()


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
        pa.field("no_bids_json", pa.string()),
        pa.field("no_asks_json", pa.string()),
        pa.field("best_no_bid", pa.float64()),
        pa.field("best_no_ask", pa.float64()),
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
    """解析公开 CLOB GET /book 或 WS L2 快照（仅保留 Top-5 买/卖档，支持双簿）。"""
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
    no_bids = _parse_book_levels(payload.get("no_bids"), descending=True)
    no_asks = _parse_book_levels(payload.get("no_asks"), descending=False)
    return OrderbookSnapshot(
        market_id=market_id,
        observed_at=obs_utc,
        bids=bids,
        asks=asks,
        source_ts=source_ts,
        no_bids=no_bids,
        no_asks=no_asks,
    )


def parse_clob_trade_payload(
    payload: Mapping[str, Any], *, market_id: str, observed_at: datetime
) -> PolymarketTradeRecord:
    """解析公开逐笔成交流快照（零钱包/零私钥）。"""
    mid = str(payload.get("market") or market_id).strip()
    trade_id = str(
        payload.get("id")
        or payload.get("trade_id")
        or payload.get("transaction_hash")
        or ""
    ).strip()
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


def _default_disk_free_bytes(path: Path) -> int:
    probe = path if path.exists() else path.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def _has_free_disk_budget(
    root: Path, disk_free_fn: Callable[[Path], int] | None
) -> bool:
    checker = disk_free_fn if disk_free_fn is not None else _default_disk_free_bytes
    free_bytes = int(checker(root))
    if free_bytes < MIN_FREE_DISK_BYTES:
        logger.warning(
            "polymarket write skipped due to low disk: free={:.2f}GiB < {:.2f}GiB",
            free_bytes / float(1024**3),
            MIN_FREE_DISK_BYTES / float(1024**3),
        )
        return False
    return True


def _low_disk_degraded() -> dict[str, object]:
    return {
        "status": "degraded",
        "reason": "low_disk",
        "markets": 0,
        "orderbooks": 0,
        "trades": 0,
    }


def _atomic_write_parquet(
    path: Path, rows: list[dict[str, Any]], schema: pa.Schema
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.tmp"
    pq.write_table(
        pa.Table.from_pylist(rows, schema=schema), tmp_path, compression="zstd"
    )
    tmp_path.replace(path)


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.tmp"
    tmp_path.write_text(
        json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(path)


def _obs_date_utc(raw_ts: str) -> str:
    return _require_aware_utc(
        datetime.fromisoformat(raw_ts.replace("Z", "+00:00")), "timestamp"
    ).strftime("%Y-%m-%d")


def _encode_levels(levels: Sequence[OrderbookLevel]) -> str:
    return json.dumps(
        [
            {"price": lv.price, "size_usdc": lv.size_usdc}
            for lv in levels[:MAX_L2_LEVELS]
        ],
        ensure_ascii=False,
    )


def _write_dataset(
    store: CorpusStore,
    dataset: str,
    rows: list[dict[str, Any]],
    schema: pa.Schema,
    *,
    observed_at_utc: datetime,
) -> None:
    """Append immutable UTC-date partitioned Parquet shards without touching old days."""  # noqa: E501
    if not rows:
        return
    obs_iso = observed_at_utc.isoformat(timespec="seconds")
    bronze_rows: list[dict[str, object]] = [
        {
            "provider": POLYMARKET_PROVIDER,
            "dataset": dataset,
            "sid": str(r.get("trade_id") or r["market_id"]),
            "fetched_at": obs_iso,
            "parser_version": POLYMARKET_SILVER_VERSION,
            "raw_sha": hashlib.sha256(
                json.dumps(r, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest(),
            "payload": r,
        }
        for r in rows
    ]
    store.append_bronze(POLYMARKET_PROVIDER, dataset, bronze_rows, shard_monthly=True)

    ts_field = "traded_at" if dataset == TRADES_DATASET else "observed_at"
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        date_key = _obs_date_utc(str(row[ts_field]))
        grouped.setdefault(date_key, []).append(row)

    root = store.silver_path(POLYMARKET_PROVIDER, dataset)
    root.mkdir(parents=True, exist_ok=True)
    ts_ms = int(observed_at_utc.timestamp() * 1000)
    lock_path = root / ".write.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            for date_key in sorted(grouped):
                part_name = f"part-{ts_ms}-{uuid.uuid4().hex[:8]}.parquet"
                shard_path = root / f"obs_date={date_key}" / part_name
                _atomic_write_parquet(shard_path, grouped[date_key], schema)
            _atomic_write_json(
                root / "_meta.json",
                {
                    "silver_version": POLYMARKET_SILVER_VERSION,
                    "partitioned_by": "obs_date",
                    "last_appended_rows": len(rows),
                    "built_at": obs_iso,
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
    disk_free_fn: Callable[[Path], int] | None = None,
) -> dict[str, object]:
    """将只读 Polymarket 目录/L2 双簿/成交流快照追加落盘至 UTC 日分区 Parquet。"""
    if not _has_free_disk_budget(store.root, disk_free_fn):
        return _low_disk_degraded()
    obs_utc = _require_aware_utc(observed_at or datetime.now(UTC), "observed_at")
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
            "observed_at": normalize_utc_iso(b.observed_at, "observed_at"),
            "source_ts": (
                normalize_utc_iso(b.source_ts, "source_ts")
                if b.source_ts is not None
                else None
            ),
            "bids_json": _encode_levels(b.bids),
            "asks_json": _encode_levels(b.asks),
            "best_bid": b.bids[0].price if b.bids else None,
            "best_ask": b.asks[0].price if b.asks else None,
            "no_bids_json": _encode_levels(b.no_bids),
            "no_asks_json": _encode_levels(b.no_asks),
            "best_no_bid": b.no_bids[0].price if b.no_bids else None,
            "best_no_ask": b.no_asks[0].price if b.no_asks else None,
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
            "traded_at": normalize_utc_iso(t.traded_at, "traded_at"),
        }
        for t in trades
    ]

    _write_dataset(
        store,
        MARKETS_DATASET,
        market_rows,
        _MARKETS_SCHEMA,
        observed_at_utc=obs_utc,
    )
    _write_dataset(
        store,
        ORDERBOOK_DATASET,
        book_rows,
        _ORDERBOOK_SCHEMA,
        observed_at_utc=obs_utc,
    )
    _write_dataset(
        store,
        TRADES_DATASET,
        trade_rows,
        _TRADES_SCHEMA,
        observed_at_utc=obs_utc,
    )
    return {
        "markets": len(market_rows),
        "orderbooks": len(book_rows),
        "trades": len(trade_rows),
    }


def ensure_empty_polymarket_silver(store: CorpusStore) -> None:
    """Create schema-valid empty bootstrap Parquet shard if dataset is empty."""
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    for dataset, schema in (
        (MARKETS_DATASET, _MARKETS_SCHEMA),
        (ORDERBOOK_DATASET, _ORDERBOOK_SCHEMA),
        (TRADES_DATASET, _TRADES_SCHEMA),
    ):
        root = store.silver_path(POLYMARKET_PROVIDER, dataset)
        if root.exists() and any(root.rglob("*.parquet")):
            continue
        boot_path = root / f"obs_date={BOOTSTRAP_PARTITION_DATE}" / BOOTSTRAP_PART_NAME
        _atomic_write_parquet(boot_path, [], schema)
        _atomic_write_json(
            root / "_meta.json",
            {
                "silver_version": POLYMARKET_SILVER_VERSION,
                "partitioned_by": "obs_date",
                "rows": 0,
                "built_at": now_iso,
            },
        )


def _clean_token_id(raw: object) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def extract_clob_token_pair(
    raw_item: Mapping[str, Any],
) -> tuple[str | None, str | None]:
    """Extract ``(yes_token_id, no_token_id)`` from Gamma ``clobTokenIds``."""
    raw_tokens = raw_item.get("clobTokenIds")
    decoded: object = raw_tokens
    if isinstance(raw_tokens, str):
        text = raw_tokens.strip()
        if not text.startswith("["):
            return None, None
        try:
            decoded = json.loads(text)
        except ValueError:
            return None, None
    if not isinstance(decoded, (list, tuple)):
        return None, None
    yes_tok = _clean_token_id(decoded[0]) if len(decoded) >= 1 else None
    no_tok = _clean_token_id(decoded[1]) if len(decoded) >= 2 else None  # noqa: PLR2004
    return yes_tok, no_tok


def _parse_gamma_market_entry(
    raw_item: object,
    *,
    obs_utc: datetime,
    links: Mapping[str, tuple[int, MarketOutcome | None]],
) -> tuple[PolymarketMarketRecord, int | None, str | None, str | None] | None:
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
    yes_tok, no_tok = extract_clob_token_pair(raw_item)
    return rec, fixture_id, yes_tok, no_tok


def _extract_event_markets(
    raw_entries: Sequence[object],
) -> list[object]:
    items: list[object] = []
    for entry in raw_entries:
        if isinstance(entry, Mapping) and isinstance(entry.get("markets"), list):
            items.extend(entry["markets"])
        else:
            items.append(entry)
    return items


def _market_item_key(raw_item: object) -> str | None:
    if not isinstance(raw_item, Mapping):
        return None
    mid = str(raw_item.get("conditionId") or raw_item.get("id") or "").strip()
    return mid or None


def _parse_trade_list_payload(
    payload: object, *, market_id: str, obs_utc: datetime
) -> list[PolymarketTradeRecord]:
    raw_list: object = payload
    if isinstance(payload, Mapping) and isinstance(payload.get("data"), list):
        raw_list = payload["data"]
    if not isinstance(raw_list, list):
        return []
    out: list[PolymarketTradeRecord] = []
    for entry in raw_list:
        if not isinstance(entry, Mapping):
            continue
        try:
            out.append(
                parse_clob_trade_payload(
                    entry, market_id=market_id, observed_at=obs_utc
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _build_dual_book_snapshot(
    market_id: str,
    yes_payload: object,
    no_payload: object,
    *,
    obs_utc: datetime,
) -> OrderbookSnapshot | None:
    if not isinstance(yes_payload, Mapping):
        return None
    anchored = dict(yes_payload)
    anchored["market"] = market_id
    yes_snap = parse_clob_orderbook_payload(anchored, observed_at=obs_utc)
    no_bids: tuple[OrderbookLevel, ...] = ()
    no_asks: tuple[OrderbookLevel, ...] = ()
    if isinstance(no_payload, Mapping):
        no_bids = _parse_book_levels(no_payload.get("bids"), descending=True)
        no_asks = _parse_book_levels(no_payload.get("asks"), descending=False)
    return replace(yes_snap, no_bids=no_bids, no_asks=no_asks)


def _fetch_orderbook_snapshots(
    client: httpx.Client,
    clob_base: str,
    token_targets: Sequence[tuple[str, str, str | None]],
    *,
    obs_utc: datetime,
) -> tuple[list[OrderbookSnapshot], int]:
    orderbooks: list[OrderbookSnapshot] = []
    errors = 0
    for market_id, yes_token, no_token in token_targets:
        try:
            yes_resp = client.get(
                f"{clob_base}/book",
                params={"token_id": yes_token},
                timeout=10.0,
            )
            yes_resp.raise_for_status()
            yes_payload: object = yes_resp.json()
        except (httpx.HTTPError, ValueError):
            errors += 1
            continue
        no_payload: object = None
        if no_token is not None:
            try:
                no_resp = client.get(
                    f"{clob_base}/book",
                    params={"token_id": no_token},
                    timeout=10.0,
                )
                no_resp.raise_for_status()
                no_payload = no_resp.json()
            except (httpx.HTTPError, ValueError):
                errors += 1
        snap = _build_dual_book_snapshot(
            market_id, yes_payload, no_payload, obs_utc=obs_utc
        )
        if snap is not None:
            orderbooks.append(snap)
    return orderbooks, errors


def _fetch_public_trades(
    client: httpx.Client,
    clob_base: str,
    market_ids: Sequence[str],
    *,
    obs_utc: datetime,
) -> tuple[list[PolymarketTradeRecord], int]:
    trades: list[PolymarketTradeRecord] = []
    errors = 0
    seen: set[str] = set()
    for market_id in market_ids:
        if market_id in seen:
            continue
        seen.add(market_id)
        try:
            resp = client.get(
                f"{clob_base}/trades",
                params={"market": market_id},
                timeout=10.0,
            )
            resp.raise_for_status()
            payload: object = resp.json()
        except (httpx.HTTPError, ValueError):
            errors += 1
            continue
        trades.extend(
            _parse_trade_list_payload(payload, market_id=market_id, obs_utc=obs_utc)
        )
    return trades, errors


def _parse_gamma_batch(
    items: Sequence[object],
    *,
    obs_utc: datetime,
    links: Mapping[str, tuple[int, MarketOutcome | None]],
) -> tuple[
    list[PolymarketMarketRecord],
    dict[str, int],
    list[tuple[str, str, str | None]],
]:
    markets: list[PolymarketMarketRecord] = []
    fixture_ids: dict[str, int] = {}
    token_targets: list[tuple[str, str, str | None]] = []
    for raw_item in items:
        parsed = _parse_gamma_market_entry(raw_item, obs_utc=obs_utc, links=links)
        if parsed is None:
            continue
        rec, fid, yes_tok, no_tok = parsed
        markets.append(rec)
        if fid is not None:
            fixture_ids[rec.market_id] = fid
        if yes_tok is not None:
            token_targets.append((rec.market_id, yes_tok, no_tok))
    return markets, fixture_ids, token_targets


def _fetch_gamma_events_paginated(
    client: httpx.Client,
    gamma_base: str,
    *,
    effective_max: int,
    page_size: int,
) -> list[object]:
    eff_page = max(1, min(page_size, effective_max))
    offset = 0
    items: list[object] = []
    seen_keys: set[str] = set()
    while len(items) < effective_max:
        resp = client.get(
            f"{gamma_base}/events",
            params={
                "active": "true",
                "closed": "false",
                "tag_slug": "soccer",
                "limit": str(eff_page),
                "offset": str(offset),
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload: object = resp.json()
        raw_entries = payload if isinstance(payload, list) else []
        if not raw_entries:
            break
        batch = _extract_event_markets(raw_entries)
        added = 0
        for item in batch:
            key = _market_item_key(item)
            if key is not None:
                if key in seen_keys:
                    continue
                seen_keys.add(key)
            items.append(item)
            added += 1
            if len(items) >= effective_max:
                break
        if added == 0 or len(raw_entries) < eff_page:
            break
        offset += len(raw_entries)
    return items[:effective_max]


def collect_public_polymarket_snapshots(  # noqa: PLR0913
    store: CorpusStore,
    settings: Settings,
    client: httpx.Client,
    *,
    linked_markets: Mapping[str, tuple[int, MarketOutcome | None]] | None = None,
    limit: int | None = None,
    max_markets: int = DEFAULT_MAX_MARKETS,
    page_size: int = DEFAULT_PAGE_SIZE,
    fetch_trades: bool = True,
    observed_at: datetime | None = None,
    disk_free_fn: Callable[[Path], int] | None = None,
) -> dict[str, object]:
    """Read-only paginated GET recorder for Polymarket markets, dual L2, trades."""
    if not settings.polymarket_enabled:
        return {"status": "disabled", "markets": 0, "orderbooks": 0, "trades": 0}
    if not _has_free_disk_budget(store.root, disk_free_fn):
        return _low_disk_degraded()
    ensure_empty_polymarket_silver(store)
    obs_utc = _require_aware_utc(observed_at or datetime.now(UTC), "observed_at")
    effective_max = (
        max(1, min(limit, max_markets)) if limit is not None else max(1, max_markets)
    )
    gamma_base = settings.polymarket_gamma_url.rstrip("/")
    clob_base = settings.polymarket_clob_url.rstrip("/")
    try:
        items = _fetch_gamma_events_paginated(
            client,
            gamma_base,
            effective_max=effective_max,
            page_size=page_size,
        )
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("polymarket gamma fetch degraded: {}", exc)
        return {
            "status": "degraded",
            "reason": "upstream_error",
            "error": f"{type(exc).__name__}: {exc}"[:160],
            "markets": 0,
            "orderbooks": 0,
            "trades": 0,
        }
    markets, fixture_ids, token_targets = _parse_gamma_batch(
        items, obs_utc=obs_utc, links=linked_markets or {}
    )
    orderbooks, err_count = _fetch_orderbook_snapshots(
        client, clob_base, token_targets[:effective_max], obs_utc=obs_utc
    )
    trades: list[PolymarketTradeRecord] = []
    trade_errors = 0
    if fetch_trades:
        trades, trade_errors = _fetch_public_trades(
            client, clob_base, [m.market_id for m in markets], obs_utc=obs_utc
        )
    counts = record_polymarket_snapshots(
        store,
        markets=markets,
        orderbooks=orderbooks,
        trades=trades,
        fixture_ids=fixture_ids,
        observed_at=obs_utc,
        disk_free_fn=disk_free_fn,
    )
    if counts.get("status") == "degraded":
        return counts
    return {
        "status": "ok" if err_count == 0 else "partial",
        **counts,
        "book_errors": err_count,
        "trade_errors": trade_errors,
    }


def _apply_ws_frame(
    frame: Mapping[str, Any],
    *,
    obs_utc: datetime,
    books: dict[str, OrderbookSnapshot],
    trades: list[PolymarketTradeRecord],
) -> None:
    event_type = str(frame.get("event_type") or frame.get("type") or "").strip().lower()
    is_book = event_type == "book" or ("bids" in frame or "asks" in frame)
    is_trade = event_type in {"trade", "last_trade_price"} or (
        "side" in frame and "price" in frame and "size" in frame
    )
    if is_book:
        mid = str(frame.get("market") or frame.get("asset_id") or "").strip()
        if not mid:
            return
        side_tag = (
            str(frame.get("side") or frame.get("outcome_side") or "").strip().lower()
        )
        frame_obs = _parse_iso_utc(frame.get("timestamp"), obs_utc)
        existing = books.get(mid)
        if side_tag == "no":
            no_bids = _parse_book_levels(frame.get("bids"), descending=True)
            no_asks = _parse_book_levels(frame.get("asks"), descending=False)
            if existing is not None:
                books[mid] = replace(
                    existing, no_bids=no_bids, no_asks=no_asks, observed_at=frame_obs
                )
            else:
                books[mid] = OrderbookSnapshot(
                    market_id=mid,
                    observed_at=frame_obs,
                    bids=(),
                    asks=(),
                    no_bids=no_bids,
                    no_asks=no_asks,
                )
        else:
            snap = parse_clob_orderbook_payload(frame, observed_at=frame_obs)
            if existing is not None:
                books[mid] = replace(
                    snap,
                    no_bids=snap.no_bids or existing.no_bids,
                    no_asks=snap.no_asks or existing.no_asks,
                )
            else:
                books[mid] = snap
    elif is_trade:
        mid = str(frame.get("market") or frame.get("asset_id") or "").strip()
        if not mid:
            return
        try:
            trades.append(
                parse_clob_trade_payload(frame, market_id=mid, observed_at=obs_utc)
            )
        except (KeyError, TypeError, ValueError):
            return


async def _fetch_gamma_events_paginated_async(
    client: httpx.AsyncClient,
    gamma_base: str,
    *,
    effective_max: int,
    page_size: int,
) -> list[object]:
    eff_page = max(1, min(page_size, effective_max))
    offset = 0
    items: list[object] = []
    seen_keys: set[str] = set()
    while len(items) < effective_max:
        resp = await client.get(
            f"{gamma_base}/events",
            params={
                "active": "true",
                "closed": "false",
                "tag_slug": "soccer",
                "limit": str(eff_page),
                "offset": str(offset),
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        payload: object = resp.json()
        raw_entries = payload if isinstance(payload, list) else []
        if not raw_entries:
            break
        added = 0
        for item in _extract_event_markets(raw_entries):
            key = _market_item_key(item)
            if key is not None:
                if key in seen_keys:
                    continue
                seen_keys.add(key)
            items.append(item)
            added += 1
            if len(items) >= effective_max:
                break
        if added == 0 or len(raw_entries) < eff_page:
            break
        offset += len(raw_entries)
    return items[:effective_max]


async def _fetch_orderbook_snapshots_async(
    client: httpx.AsyncClient,
    clob_base: str,
    token_targets: Sequence[tuple[str, str, str | None]],
    *,
    obs_utc: datetime,
) -> tuple[list[OrderbookSnapshot], int]:
    orderbooks: list[OrderbookSnapshot] = []
    errors = 0
    for market_id, yes_tok, no_tok in token_targets:
        try:
            y_resp = await client.get(
                f"{clob_base}/book", params={"token_id": yes_tok}, timeout=10.0
            )
            y_resp.raise_for_status()
            y_payload: object = y_resp.json()
        except (httpx.HTTPError, TimeoutError, ValueError):
            errors += 1
            continue
        n_payload: object = None
        if no_tok is not None:
            try:
                n_resp = await client.get(
                    f"{clob_base}/book", params={"token_id": no_tok}, timeout=10.0
                )
                n_resp.raise_for_status()
                n_payload = n_resp.json()
            except (httpx.HTTPError, TimeoutError, ValueError):
                errors += 1
        snap = _build_dual_book_snapshot(
            market_id, y_payload, n_payload, obs_utc=obs_utc
        )
        if snap is not None:
            orderbooks.append(snap)
    return orderbooks, errors


async def _fetch_public_trades_async(
    client: httpx.AsyncClient,
    clob_base: str,
    market_ids: Sequence[str],
    *,
    obs_utc: datetime,
) -> tuple[list[PolymarketTradeRecord], int]:
    trades: list[PolymarketTradeRecord] = []
    errors = 0
    for market_id in dict.fromkeys(market_ids):
        try:
            t_resp = await client.get(
                f"{clob_base}/trades", params={"market": market_id}, timeout=10.0
            )
            t_resp.raise_for_status()
            trades.extend(
                _parse_trade_list_payload(
                    t_resp.json(), market_id=market_id, obs_utc=obs_utc
                )
            )
        except (httpx.HTTPError, TimeoutError, ValueError):
            errors += 1
    return trades, errors


async def _poll_public_async(  # noqa: PLR0913
    store: CorpusStore,
    settings: Settings,
    client: httpx.AsyncClient,
    *,
    linked_markets: Mapping[str, tuple[int, MarketOutcome | None]] | None,
    max_markets: int,
    page_size: int,
    obs_utc: datetime,
    disk_free_fn: Callable[[Path], int] | None,
    mode: str,
) -> dict[str, object]:
    gamma_base = settings.polymarket_gamma_url.rstrip("/")
    clob_base = settings.polymarket_clob_url.rstrip("/")
    effective_max = max(1, max_markets)
    try:
        items = await _fetch_gamma_events_paginated_async(
            client, gamma_base, effective_max=effective_max, page_size=page_size
        )
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        logger.warning("polymarket async gamma fetch degraded: {}", exc)
        return {
            "status": "degraded",
            "mode": mode,
            "reason": "upstream_error",
            "error": f"{type(exc).__name__}: {exc}"[:160],
            "markets": 0,
            "orderbooks": 0,
            "trades": 0,
        }
    markets, fixture_ids, token_targets = _parse_gamma_batch(
        items, obs_utc=obs_utc, links=linked_markets or {}
    )
    orderbooks, book_errors = await _fetch_orderbook_snapshots_async(
        client, clob_base, token_targets[:effective_max], obs_utc=obs_utc
    )
    trades, trade_errors = await _fetch_public_trades_async(
        client, clob_base, [m.market_id for m in markets], obs_utc=obs_utc
    )
    counts = record_polymarket_snapshots(
        store,
        markets=markets,
        orderbooks=orderbooks,
        trades=trades,
        fixture_ids=fixture_ids,
        observed_at=obs_utc,
        disk_free_fn=disk_free_fn,
    )
    if counts.get("status") == "degraded":
        return counts
    return {
        "status": "ok" if book_errors == 0 else "partial",
        "mode": mode,
        **counts,
        "book_errors": book_errors,
        "trade_errors": trade_errors,
    }


async def _consume_ws_stream(
    ws_frames: AsyncIterable[str | Mapping[str, Any]],
    *,
    obs_utc: datetime,
    max_ws_frames: int,
) -> tuple[list[OrderbookSnapshot], list[PolymarketTradeRecord]]:
    books: dict[str, OrderbookSnapshot] = {}
    trades: list[PolymarketTradeRecord] = []
    frame_count = 0
    async for raw in ws_frames:
        if frame_count >= max_ws_frames:
            break
        frame_count += 1
        parsed: object = json.loads(raw) if isinstance(raw, str) else raw
        if isinstance(parsed, Mapping):
            _apply_ws_frame(parsed, obs_utc=obs_utc, books=books, trades=trades)
    return list(books.values()), trades


async def collect_public_polymarket_stream_or_poll(  # noqa: PLR0913
    store: CorpusStore,
    settings: Settings,
    *,
    ws_frames: AsyncIterable[str | Mapping[str, Any]] | None = None,
    async_client: httpx.AsyncClient | None = None,
    linked_markets: Mapping[str, tuple[int, MarketOutcome | None]] | None = None,
    max_markets: int = DEFAULT_MAX_MARKETS,
    page_size: int = DEFAULT_PAGE_SIZE,
    observed_at: datetime | None = None,
    disk_free_fn: Callable[[Path], int] | None = None,
    max_ws_frames: int = 1000,
) -> dict[str, object]:
    """Read-only async WS frame consumer with automatic HTTP batch poll fallback."""
    if not settings.polymarket_enabled:
        return {"status": "disabled", "markets": 0, "orderbooks": 0, "trades": 0}
    if not _has_free_disk_budget(store.root, disk_free_fn):
        return _low_disk_degraded()
    ensure_empty_polymarket_silver(store)
    obs_utc = _require_aware_utc(observed_at or datetime.now(UTC), "observed_at")

    if ws_frames is not None:
        try:
            books, trades = await _consume_ws_stream(
                ws_frames, obs_utc=obs_utc, max_ws_frames=max_ws_frames
            )
            counts = record_polymarket_snapshots(
                store,
                orderbooks=books,
                trades=trades,
                observed_at=obs_utc,
                disk_free_fn=disk_free_fn,
            )
            return (
                counts
                if counts.get("status") == "degraded"
                else {"status": "ok", "mode": "ws", **counts}
            )
        except (
            TimeoutError,
            OSError,
            httpx.HTTPError,
            RuntimeError,
            ValueError,
        ) as exc:
            logger.warning("polymarket ws degraded, attempting fallback: {}", exc)
            if async_client is None:
                return {
                    "status": "degraded",
                    "mode": "ws",
                    "reason": "ws_error",
                    "error": f"{type(exc).__name__}: {exc}"[:160],
                    "markets": 0,
                    "orderbooks": 0,
                    "trades": 0,
                }
            poll_mode = "http_fallback"
    else:
        poll_mode = "http_poll"

    if async_client is not None:
        return await _poll_public_async(
            store,
            settings,
            async_client,
            linked_markets=linked_markets,
            max_markets=max_markets,
            page_size=page_size,
            obs_utc=obs_utc,
            disk_free_fn=disk_free_fn,
            mode=poll_mode,
        )
    async with httpx.AsyncClient(timeout=15.0) as owned_client:
        return await _poll_public_async(
            store,
            settings,
            owned_client,
            linked_markets=linked_markets,
            max_markets=max_markets,
            page_size=page_size,
            obs_utc=obs_utc,
            disk_free_fn=disk_free_fn,
            mode=poll_mode,
        )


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


def _table_columns(duck_con: duckdb.DuckDBPyConnection, table_name: str) -> set[str]:
    try:
        rows = duck_con.execute(f"DESCRIBE {table_name}").fetchall()
    except duckdb.Error:
        return set()
    return {str(r[0]) for r in rows}


def _load_latest_orderbooks(
    duck_con: duckdb.DuckDBPyConnection,
    *,
    as_of_utc: str | None,
    market_ids: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    if market_ids is not None and len(market_ids) == 0:
        return {}
    cols = _table_columns(duck_con, ORDERBOOK_DATASET)
    has_dual = "no_bids_json" in cols and "no_asks_json" in cols
    books_by_id: dict[str, dict[str, Any]] = {}
    try:
        where_parts: list[str] = []
        b_params: list[object] = []
        if market_ids is not None:
            unique_mids = sorted({str(m) for m in market_ids})
            placeholders = ", ".join("?" for _ in unique_mids)
            where_parts.append(f"market_id IN ({placeholders})")
            b_params.extend(unique_mids)
        if as_of_utc is not None:
            where_parts.append(
                "TRY_CAST(observed_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)"
            )
            b_params.append(as_of_utc)
        b_where = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
        select_cols = (
            "market_id, observed_at, bids_json, asks_json, no_bids_json, no_asks_json"
            if has_dual
            else "market_id, observed_at, bids_json, asks_json"
        )
        for row in duck_con.execute(
            f"""
            SELECT {select_cols}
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
                "no_bids": _decode_levels(row[4]) if has_dual else (),
                "no_asks": _decode_levels(row[5]) if has_dual else (),
            }
    except duckdb.Error:
        return {}
    return books_by_id


def read_polymarket_shadow_rows(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    fixture_id: int | None = None,
    fixture_ids: Sequence[int] | None = None,
    as_of: str | None = None,
) -> list[dict[str, Any]]:
    """无锁读取最新 Polymarket 目录与 L2 双簿快照（缺视图/文件时诚实返回空）。"""
    if duck_con is None:
        return []
    if fixture_ids is not None and len(fixture_ids) == 0:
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
        base_parts: list[str] = []
        base_params: list[object] = []
        fixture_parts: list[str] = []
        fixture_params: list[object] = []
        if fixture_id is not None:
            base_parts.append(
                "market_id IN (SELECT DISTINCT market_id FROM polymarket_markets "
                "WHERE fixture_id = ?)"
            )
            base_params.append(fixture_id)
            fixture_parts.append("fixture_id = ?")
            fixture_params.append(fixture_id)
        if fixture_ids is not None:
            unique_fids = sorted({int(fid) for fid in fixture_ids})
            placeholders = ", ".join("?" for _ in unique_fids)
            mid_subq = (
                "market_id IN (SELECT DISTINCT market_id FROM polymarket_markets "  # noqa: S608
                f"WHERE fixture_id IN ({placeholders}))"
            )
            base_parts.append(mid_subq)
            base_params.extend(unique_fids)
            fixture_parts.append(f"fixture_id IN ({placeholders})")
            fixture_params.extend(unique_fids)
        if as_of_utc is not None:
            base_parts.append(
                "TRY_CAST(observed_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)"
            )
            base_params.append(as_of_utc)
        base_where = f"WHERE {' AND '.join(base_parts)}" if base_parts else ""
        fixture_where = f"WHERE {' AND '.join(fixture_parts)}" if fixture_parts else ""
        market_cols = _table_columns(duck_con, MARKETS_DATASET)
        has_rules_text = "rules_text" in market_cols
        rules_select = "rules_text" if has_rules_text else "NULL AS rules_text"
        rules_latest = "b.rules_text" if has_rules_text else "NULL AS rules_text"
        market_rows = duck_con.execute(
            f"""
            WITH base AS (
                SELECT market_id, fixture_id, outcome, title, rules_hash,
                       contract_semantics, postponement_clause, fee_bps, observed_at,
                       {rules_select},
                       TRY_CAST(observed_at AS TIMESTAMPTZ) AS obs_ts
                FROM polymarket_markets
                {base_where}
            ),
            bindings AS (
                SELECT market_id,
                       arg_max(
                           fixture_id,
                           COALESCE(obs_ts, TIMESTAMPTZ '1970-01-01T00:00:00Z')
                       ) FILTER (WHERE fixture_id IS NOT NULL) AS eff_fixture_id,
                       arg_max(
                           outcome,
                           COALESCE(obs_ts, TIMESTAMPTZ '1970-01-01T00:00:00Z')
                       ) FILTER (WHERE outcome IS NOT NULL) AS eff_outcome
                FROM base
                GROUP BY market_id
            ),
            latest AS (
                SELECT b.market_id,
                       COALESCE(b.fixture_id, bn.eff_fixture_id) AS fixture_id,
                       COALESCE(b.outcome, bn.eff_outcome) AS outcome,
                       b.title,
                       b.rules_hash,
                       b.contract_semantics,
                       b.postponement_clause,
                       b.fee_bps,
                       b.observed_at,
                       {rules_latest},
                       b.obs_ts
                FROM base b
                JOIN bindings bn ON bn.market_id = b.market_id
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY b.market_id
                    ORDER BY b.obs_ts DESC NULLS LAST,
                             (b.fixture_id IS NOT NULL) DESC,
                             (b.outcome IS NOT NULL) DESC
                ) = 1
            )
            SELECT market_id, fixture_id, outcome, title, rules_hash,
                   contract_semantics, postponement_clause, fee_bps, observed_at,
                   rules_text
            FROM latest
            {fixture_where}
            ORDER BY obs_ts DESC NULLS LAST, market_id ASC
            """,  # noqa: S608 literal view name with dynamic WHERE clause
            [*base_params, *fixture_params],
        ).fetchall()
    except duckdb.Error:
        return []
    if not market_rows:
        return []

    matched_market_ids = [str(row[0]) for row in market_rows]
    books_by_id = (
        _load_latest_orderbooks(
            duck_con, as_of_utc=as_of_utc, market_ids=matched_market_ids
        )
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
        no_bids = book["no_bids"] if book is not None else ()
        no_asks = book["no_asks"] if book is not None else ()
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
                "rules_text": str(row[9] or "") if row[9] is not None else "",
                "bids": bids,
                "asks": asks,
                "no_bids": no_bids,
                "no_asks": no_asks,
            }
        )
    return results


def _build_trades_where(
    *,
    market_ids: Sequence[str] | None,
    as_of_iso: str | None,
    since_iso: str | None,
) -> tuple[str, list[object]] | None:
    where_parts: list[str] = []
    params: list[object] = []
    if market_ids is not None:
        unique_ids = sorted({str(m) for m in market_ids if str(m).strip()})
        if not unique_ids:
            return None
        placeholders = ", ".join("?" for _ in unique_ids)
        where_parts.append(f"market_id IN ({placeholders})")
        params.extend(unique_ids)
    if as_of_iso is not None:
        where_parts.append(
            "TRY_CAST(traded_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)"
        )
        params.append(as_of_iso)
    if since_iso is not None:
        where_parts.append(
            "TRY_CAST(traded_at AS TIMESTAMPTZ) >= CAST(? AS TIMESTAMPTZ)"
        )
        params.append(since_iso)
    return (f"WHERE {' AND '.join(where_parts)}" if where_parts else ""), params


def _decode_trade_row(row: Sequence[Any]) -> PolymarketTradeRecord | None:
    side_raw = str(row[2] or "").strip().lower()
    if side_raw not in {"buy", "sell"}:
        return None
    side: Literal["buy", "sell"] = "buy" if side_raw == "buy" else "sell"
    try:
        traded_dt = datetime.fromisoformat(normalize_utc_iso(str(row[5]), "traded"))
    except ValueError:
        return None
    return PolymarketTradeRecord(
        market_id=str(row[0]),
        trade_id=str(row[1]),
        side=side,
        price=float(row[3]),
        size_usdc=float(row[4]),
        traded_at=traded_dt,
    )


def read_polymarket_trades(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    market_ids: Sequence[str] | None = None,
    as_of: str | None = None,
    since_utc: str | None = None,
) -> list[PolymarketTradeRecord]:
    """Read PIT-filtered Polymarket public trades deduplicated by ``trade_id``."""
    if duck_con is None or (market_ids is not None and len(market_ids) == 0):
        return []
    as_of_iso = normalize_utc_iso(as_of, "as_of") if as_of is not None else None
    since_iso = normalize_utc_iso(since_utc, "since_utc") if since_utc else None
    built = _build_trades_where(
        market_ids=market_ids, as_of_iso=as_of_iso, since_iso=since_iso
    )
    if built is None:
        return []
    where_sql, params = built
    try:
        existing = {
            row[0]
            for row in duck_con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main'"
            ).fetchall()
        }
        if TRADES_DATASET not in existing:
            return []
        rows = duck_con.execute(
            f"""
            SELECT market_id, trade_id, side, price, size_usdc, traded_at
            FROM polymarket_trades
            {where_sql}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY trade_id
                ORDER BY TRY_CAST(traded_at AS TIMESTAMPTZ) ASC NULLS LAST
            ) = 1
            ORDER BY TRY_CAST(traded_at AS TIMESTAMPTZ) ASC NULLS LAST, trade_id ASC
            """,  # noqa: S608 literal view name with dynamic WHERE clause
            params,
        ).fetchall()
    except duckdb.Error:
        return []
    return [rec for row in rows if (rec := _decode_trade_row(row)) is not None]


def read_polymarket_orderbook_history(
    duck_con: duckdb.DuckDBPyConnection | None,
    *,
    market_ids: Sequence[str],
    as_of: str,
    since_utc: str | None = None,
) -> dict[str, list[OrderbookSnapshot]]:
    """Read PIT-filtered historical L2 orderbook snapshots for timeline & lag."""
    if duck_con is None or not market_ids:
        return {}
    as_of_iso = normalize_utc_iso(as_of, "as_of")
    since_iso = normalize_utc_iso(since_utc, "since_utc") if since_utc else None
    unique_ids = sorted({str(m) for m in market_ids if str(m).strip()})
    if not unique_ids:
        return {}
    try:
        existing = {
            row[0]
            for row in duck_con.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'main'"
            ).fetchall()
        }
        if ORDERBOOK_DATASET not in existing:
            return {}
        params: list[object] = [unique_ids, as_of_iso]
        since_clause = ""
        if since_iso is not None:
            since_clause = (
                " AND TRY_CAST(observed_at AS TIMESTAMPTZ) >= CAST(? AS TIMESTAMPTZ)"
            )
            params.append(since_iso)
        cols = _table_columns(duck_con, ORDERBOOK_DATASET)
        has_dual = "no_bids_json" in cols and "no_asks_json" in cols
        select_cols = (
            "market_id, observed_at, bids_json, asks_json, no_bids_json, no_asks_json"
            if has_dual
            else "market_id, observed_at, bids_json, asks_json"
        )
        rows = duck_con.execute(
            f"""
            SELECT {select_cols}
            FROM polymarket_orderbooks
            WHERE market_id IN (SELECT unnest(?))
              AND TRY_CAST(observed_at AS TIMESTAMPTZ) <= CAST(? AS TIMESTAMPTZ)
              {since_clause}
            ORDER BY market_id ASC, TRY_CAST(observed_at AS TIMESTAMPTZ) ASC
            """,  # noqa: S608
            params,
        ).fetchall()
    except duckdb.Error:
        return {}
    out: dict[str, list[OrderbookSnapshot]] = {}
    for row in rows:
        mid = str(row[0])
        try:
            obs_dt = datetime.fromisoformat(normalize_utc_iso(str(row[1]), "obs"))
        except ValueError:
            continue
        out.setdefault(mid, []).append(
            OrderbookSnapshot(
                market_id=mid,
                observed_at=obs_dt,
                bids=_decode_levels(row[2]),
                asks=_decode_levels(row[3]),
                no_bids=_decode_levels(row[4]) if has_dual else (),
                no_asks=_decode_levels(row[5]) if has_dual else (),
            )
        )
    return out
