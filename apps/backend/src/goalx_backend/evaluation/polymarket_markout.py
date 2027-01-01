"""
Polymarket 被动挂单（Maker）防狙击撤单与 Taker 吃单因果回放器（Ticket 10）。

合规与反作弊红线：
- **零私钥、零钱包 SDK、零网络写请求**：纯只读研究回放；
- **严禁零延迟逃单作弊**：``cancel_latency_seconds`` 与 ``reaction_delay_seconds``
  均必须严格为正有限数（``> 0``），否则抛出 ``ValueError``；
- 撤单发出后至 ``T_cancel + cancel_latency_seconds`` 生效前，已挂限价单仍暴露在
  真实公开成交流中；延迟窗内被砸穿的成交诚实计入账本并标记 ``sniped=True``；
- ``+10s / +60s`` Markout 严格取 ``(t_fill, t_fill + Δ]`` 内最新 L2 帧中间价，绝不
  读取 ``t_fill + Δ`` 之后的未来帧。
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.evaluation import polymarket_replay as pmr

AutoPullReason = Literal["lineup_window_auto_pull", "sharp_velocity_auto_pull"]
ReplayMode = Literal["maker", "taker"]
FillSide = Literal["buy", "sell"]
ReplayStatus = Literal["simulated", "insufficient_tape"]

_EPS = 1e-12
_SIZE_EPS = 1e-9
_MARKOUT_HORIZON_SHORT_S = 10.0
_MARKOUT_HORIZON_LONG_S = 60.0


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _require_positive_finite(value: float, label: str) -> float:
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{label} 必须 > 0 且为有限数，收到 {value}")
    return float(value)


def _floor_tick(price: float, tick_size: float) -> float:
    steps = math.floor((price + _EPS) / tick_size)
    rounded = round(steps * tick_size, 6)
    return min(max(rounded, tick_size), round(1.0 - tick_size, 6))


def _ceil_tick(price: float, tick_size: float) -> float:
    steps = math.ceil((price - _EPS) / tick_size)
    rounded = round(steps * tick_size, 6)
    return min(max(rounded, tick_size), round(1.0 - tick_size, 6))


def _frame_mid(frame: pm.OrderbookSnapshot) -> float | None:
    if not frame.bids or not frame.asks:
        return None
    best_bid = max(lv.price for lv in frame.bids)
    best_ask = min(lv.price for lv in frame.asks)
    if not (
        math.isfinite(best_bid)
        and math.isfinite(best_ask)
        and 0.0 < best_bid <= best_ask <= 1.0
    ):
        return None
    return round(0.5 * (best_bid + best_ask), 6)


def _mid_after_horizon(
    frames: Sequence[pm.OrderbookSnapshot],
    frame_times: Sequence[datetime],
    fill_dt: datetime,
    horizon_seconds: float,
) -> float | None:
    """Strictly return mid of latest L2 frame in ``(fill_dt, fill_dt + horizon]``."""
    deadline = fill_dt + timedelta(seconds=horizon_seconds)
    idx = bisect_right(frame_times, deadline) - 1
    while idx >= 0 and frame_times[idx] > fill_dt:
        mid = _frame_mid(frames[idx])
        if mid is not None:
            return mid
        idx -= 1
    return None


@dataclass(frozen=True)
class SharpTimelinePoint:
    """因果尖锐书商潜变量公允概率与动量快照（来源 Ticket 02 Nowcaster）。"""

    observed_at: datetime
    fair_prob: float
    sharp_velocity_pp_per_15m: float = 0.0
    synchronous_sharp_count: int = 0


@dataclass(frozen=True)
class MakerTakerReplayConfig:
    """Maker / Taker 双模因果磁带回放参数（延迟必须显式 > 0）。"""

    cancel_latency_seconds: float = 2.0
    reaction_delay_seconds: float = 2.0
    lineup_pull_window_minutes: tuple[float, float] = (80.0, 55.0)
    velocity_pull_threshold_pp_per_15m: float = 1.5
    taker_velocity_threshold_pp_per_15m: float = 2.0
    taker_min_synchronous_sharp_count: int = 2
    maker_edge_buffer: float = 0.015
    inventory_skew_per_1000_usdc: float = 0.005
    order_size_usdc: float = 100.0
    taker_notional_usdc: float = 500.0
    tick_size: float = 0.01
    taker_fee_bps: float = 0.0
    quote_both_sides: bool = False
    closing_fair_prob: float | None = None

    def validate(self) -> None:
        """校验回放延迟与数值边界（延迟 <= 0 强制拒绝）。"""
        _require_positive_finite(self.cancel_latency_seconds, "cancel_latency_seconds")
        _require_positive_finite(self.reaction_delay_seconds, "reaction_delay_seconds")
        _require_positive_finite(self.order_size_usdc, "order_size_usdc")
        _require_positive_finite(self.taker_notional_usdc, "taker_notional_usdc")
        _require_positive_finite(
            self.velocity_pull_threshold_pp_per_15m,
            "velocity_pull_threshold_pp_per_15m",
        )
        _require_positive_finite(
            self.taker_velocity_threshold_pp_per_15m,
            "taker_velocity_threshold_pp_per_15m",
        )
        if not (math.isfinite(self.tick_size) and 0.0 < self.tick_size < 0.5):  # noqa: PLR2004
            raise ValueError(f"tick_size 须在 (0, 0.5) 内，收到 {self.tick_size}")
        if not math.isfinite(self.maker_edge_buffer) or self.maker_edge_buffer < 0.0:
            raise ValueError(
                f"maker_edge_buffer 须为非负有限数，收到 {self.maker_edge_buffer}"
            )
        if not math.isfinite(self.taker_fee_bps) or self.taker_fee_bps < 0.0:
            raise ValueError(f"taker_fee_bps 须为非负有限数，收到 {self.taker_fee_bps}")
        start_m, end_m = self.lineup_pull_window_minutes
        if not (
            math.isfinite(start_m) and math.isfinite(end_m) and start_m >= end_m >= 0.0
        ):
            raise ValueError(
                "lineup_pull_window_minutes 须满足 start >= end >= 0，"
                f"收到 {self.lineup_pull_window_minutes}"
            )
        if self.closing_fair_prob is not None and not (
            math.isfinite(self.closing_fair_prob)
            and 0.0 <= self.closing_fair_prob <= 1.0
        ):
            raise ValueError(
                f"closing_fair_prob 须在 [0, 1] 内，收到 {self.closing_fair_prob}"
            )


@dataclass(frozen=True)
class AutoPullEvent:
    """一次防狙击自动撤单事件（显式记录触发时刻与延迟生效时刻）。"""

    triggered_at: datetime
    effective_at: datetime
    reason: AutoPullReason
    velocity_pp_per_15m: float


@dataclass(frozen=True)
class MarkoutFillEvent:
    """单笔成交及其因果 +10s / +60s / ClosingLine Markout 净边际。"""

    mode: ReplayMode
    market_id: str
    side: FillSide
    filled_at: datetime
    fill_price: float
    size_usdc: float
    fee_cost: float
    mid_10s: float | None
    mid_60s: float | None
    closing_fair_prob: float | None
    markout_10s: float | None
    markout_60s: float | None
    markout_close: float | None
    sniped: bool
    trigger_reason: str
    trade_id: str | None = None


@dataclass(frozen=True)
class ModeMarkoutSummary:
    """单个模式（Maker 或 Taker）聚合统计。"""

    mode: ReplayMode
    fill_count: int
    sniped_fills: int
    turnover_usdc: float
    mean_markout_10s: float | None
    cumulative_markout_10s_usdc: float
    mean_markout_60s: float | None
    cumulative_markout_60s_usdc: float
    mean_markout_close: float | None
    cumulative_markout_close_usdc: float


@dataclass(frozen=True)
class DualModeReplaySummary:
    """Maker vs Taker 并排磁带回放汇总报告。"""

    status: ReplayStatus
    market_id: str
    cancel_latency_seconds: float
    reaction_delay_seconds: float
    maker: ModeMarkoutSummary
    taker: ModeMarkoutSummary
    auto_pulls: tuple[AutoPullEvent, ...] = ()
    auto_pull_counts: dict[str, int] = field(default_factory=dict)
    fills: tuple[MarkoutFillEvent, ...] = ()
    note: str = ""


def _compute_markout(
    side: FillSide,
    fill_price: float,
    ref_price: float | None,
    fee_cost: float,
) -> float | None:
    if ref_price is None:
        return None
    gross = (ref_price - fill_price) if side == "buy" else (fill_price - ref_price)
    return round(gross - fee_cost, 6)


def _summarize_mode(
    mode: ReplayMode, fills: Sequence[MarkoutFillEvent]
) -> ModeMarkoutSummary:
    if not fills:
        return ModeMarkoutSummary(
            mode=mode,
            fill_count=0,
            sniped_fills=0,
            turnover_usdc=0.0,
            mean_markout_10s=None,
            cumulative_markout_10s_usdc=0.0,
            mean_markout_60s=None,
            cumulative_markout_60s_usdc=0.0,
            mean_markout_close=None,
            cumulative_markout_close_usdc=0.0,
        )
    turnover = sum(f.size_usdc for f in fills)
    sniped = sum(1 for f in fills if f.sniped)

    def _agg(
        attr: Literal["markout_10s", "markout_60s", "markout_close"],
    ) -> tuple[float | None, float]:
        vals = [
            (float(v), f.size_usdc)
            for f in fills
            if (v := getattr(f, attr)) is not None
        ]
        if not vals:
            return None, 0.0
        total_sz = sum(sz for _, sz in vals)
        cum_usdc = sum(v * sz for v, sz in vals)
        mean_val = cum_usdc / total_sz if total_sz > 0.0 else None
        return (round(mean_val, 6) if mean_val is not None else None), round(
            cum_usdc, 4
        )

    mean_10, cum_10 = _agg("markout_10s")
    mean_60, cum_60 = _agg("markout_60s")
    mean_close, cum_close = _agg("markout_close")
    return ModeMarkoutSummary(
        mode=mode,
        fill_count=len(fills),
        sniped_fills=sniped,
        turnover_usdc=round(turnover, 2),
        mean_markout_10s=mean_10,
        cumulative_markout_10s_usdc=cum_10,
        mean_markout_60s=mean_60,
        cumulative_markout_60s_usdc=cum_60,
        mean_markout_close=mean_close,
        cumulative_markout_close_usdc=cum_close,
    )


@dataclass(frozen=True)
class _FillContext:
    market_id: str
    frames: Sequence[pm.OrderbookSnapshot]
    frame_times: Sequence[datetime]
    closing_fair_prob: float | None


def _build_fill_event(  # noqa: PLR0913
    ctx: _FillContext,
    *,
    mode: ReplayMode,
    side: FillSide,
    filled_at: datetime,
    fill_price: float,
    size_usdc: float,
    fee_cost: float,
    sniped: bool,
    trigger_reason: str,
    trade_id: str | None = None,
) -> MarkoutFillEvent:
    mid_10 = _mid_after_horizon(
        ctx.frames, ctx.frame_times, filled_at, _MARKOUT_HORIZON_SHORT_S
    )
    mid_60 = _mid_after_horizon(
        ctx.frames, ctx.frame_times, filled_at, _MARKOUT_HORIZON_LONG_S
    )
    close_fair = ctx.closing_fair_prob
    return MarkoutFillEvent(
        mode=mode,
        market_id=ctx.market_id,
        side=side,
        filled_at=filled_at,
        fill_price=round(fill_price, 6),
        size_usdc=round(size_usdc, 2),
        fee_cost=round(fee_cost, 6),
        mid_10s=mid_10,
        mid_60s=mid_60,
        closing_fair_prob=(round(close_fair, 6) if close_fair is not None else None),
        markout_10s=_compute_markout(side, fill_price, mid_10, fee_cost),
        markout_60s=_compute_markout(side, fill_price, mid_60, fee_cost),
        markout_close=_compute_markout(side, fill_price, close_fair, fee_cost),
        sniped=sniped,
        trigger_reason=trigger_reason,
        trade_id=trade_id,
    )


@dataclass
class _MakerState:
    cfg: MakerTakerReplayConfig
    mode: Literal["silent", "resting", "cancelling"] = "silent"
    resting_bid: float | None = None
    resting_ask: float | None = None
    remaining_bid_usdc: float = 0.0
    remaining_ask_usdc: float = 0.0
    cancel_effective_at: datetime | None = None
    inventory_usdc: float = 0.0
    latest_fair: float | None = None
    latest_velocity: float = 0.0
    in_lineup_window: bool = False

    def clear_quotes(self) -> None:
        self.resting_bid = None
        self.resting_ask = None
        self.remaining_bid_usdc = 0.0
        self.remaining_ask_usdc = 0.0

    def post_quotes(self) -> None:
        if self.latest_fair is None:
            return
        skew = (self.inventory_usdc / 1000.0) * self.cfg.inventory_skew_per_1000_usdc
        self.resting_bid = _floor_tick(
            self.latest_fair - self.cfg.maker_edge_buffer - skew, self.cfg.tick_size
        )
        self.remaining_bid_usdc = self.cfg.order_size_usdc
        if self.cfg.quote_both_sides:
            self.resting_ask = _ceil_tick(
                self.latest_fair + self.cfg.maker_edge_buffer - skew, self.cfg.tick_size
            )
            self.remaining_ask_usdc = self.cfg.order_size_usdc
        else:
            self.resting_ask = None
            self.remaining_ask_usdc = 0.0
        self.mode = "resting"

    def can_quote(self) -> bool:
        return (
            not self.in_lineup_window
            and self.latest_fair is not None
            and abs(self.latest_velocity) < self.cfg.velocity_pull_threshold_pp_per_15m
        )

    def flush_cancel(self, now_dt: datetime) -> None:
        if (
            self.mode == "cancelling"
            and self.cancel_effective_at is not None
            and now_dt >= self.cancel_effective_at
        ):
            self.clear_quotes()
            self.cancel_effective_at = None
            self.mode = "silent"
            if self.can_quote():
                self.post_quotes()

    def trigger_pull(
        self,
        now_dt: datetime,
        reason: AutoPullReason,
        auto_pulls: list[AutoPullEvent],
    ) -> None:
        if self.mode != "resting":
            return
        effective_at = now_dt + timedelta(seconds=self.cfg.cancel_latency_seconds)
        self.mode = "cancelling"
        self.cancel_effective_at = effective_at
        auto_pulls.append(
            AutoPullEvent(
                triggered_at=now_dt,
                effective_at=effective_at,
                reason=reason,
                velocity_pp_per_15m=round(self.latest_velocity, 4),
            )
        )


def _handle_maker_trade(
    state: _MakerState,
    trade: pm.PolymarketTradeRecord,
    ctx: _FillContext,
) -> MarkoutFillEvent | None:
    if state.mode not in {"resting", "cancelling"}:
        return None
    sniped = state.mode == "cancelling"
    if (
        trade.side == "sell"
        and state.resting_bid is not None
        and state.remaining_bid_usdc > _SIZE_EPS
        and trade.price <= state.resting_bid + _EPS
    ):
        fill_sz = min(state.remaining_bid_usdc, trade.size_usdc)
        fill_px = state.resting_bid
        state.remaining_bid_usdc -= fill_sz
        state.inventory_usdc += fill_sz
        if state.remaining_bid_usdc <= _SIZE_EPS:
            state.resting_bid = None
        return _build_fill_event(
            ctx,
            mode="maker",
            side="buy",
            filled_at=trade.traded_at,
            fill_price=fill_px,
            size_usdc=fill_sz,
            fee_cost=0.0,
            sniped=sniped,
            trigger_reason="sniped_during_cancel_latency" if sniped else "passive_bid",
            trade_id=trade.trade_id,
        )
    if (
        trade.side == "buy"
        and state.resting_ask is not None
        and state.remaining_ask_usdc > _SIZE_EPS
        and trade.price >= state.resting_ask - _EPS
    ):
        fill_sz = min(state.remaining_ask_usdc, trade.size_usdc)
        fill_px = state.resting_ask
        state.remaining_ask_usdc -= fill_sz
        state.inventory_usdc -= fill_sz
        if state.remaining_ask_usdc <= _SIZE_EPS:
            state.resting_ask = None
        return _build_fill_event(
            ctx,
            mode="maker",
            side="sell",
            filled_at=trade.traded_at,
            fill_price=fill_px,
            size_usdc=fill_sz,
            fee_cost=0.0,
            sniped=sniped,
            trigger_reason="sniped_during_cancel_latency" if sniped else "passive_ask",
            trade_id=trade.trade_id,
        )
    return None


def _apply_sharp_event(
    state: _MakerState,
    ev_dt: datetime,
    point: SharpTimelinePoint,
    auto_pulls: list[AutoPullEvent],
) -> None:
    state.latest_fair = point.fair_prob
    state.latest_velocity = point.sharp_velocity_pp_per_15m
    if state.in_lineup_window:
        state.trigger_pull(ev_dt, "lineup_window_auto_pull", auto_pulls)
    elif (
        abs(point.sharp_velocity_pp_per_15m)
        >= state.cfg.velocity_pull_threshold_pp_per_15m
    ):
        state.trigger_pull(ev_dt, "sharp_velocity_auto_pull", auto_pulls)
    elif state.mode in {"silent", "resting"}:
        state.post_quotes()


def _run_maker_replay(
    ctx: _FillContext,
    *,
    kickoff_utc: datetime,
    trades: Sequence[pm.PolymarketTradeRecord],
    sharp_points: Sequence[SharpTimelinePoint],
    cfg: MakerTakerReplayConfig,
) -> tuple[list[MarkoutFillEvent], list[AutoPullEvent]]:
    pull_start_dt = kickoff_utc - timedelta(minutes=cfg.lineup_pull_window_minutes[0])
    pull_end_dt = kickoff_utc - timedelta(minutes=cfg.lineup_pull_window_minutes[1])

    # Event tuple: (timestamp, priority, kind, payload)
    events: list[tuple[datetime, int, str, object]] = [
        (pull_start_dt, 1, "lineup_start", None),
        (pull_end_dt, 2, "lineup_end", None),
        *((sp.observed_at, 3, "sharp", sp) for sp in sharp_points),
        *((tr.traded_at, 4, "trade", tr) for tr in trades),
    ]
    events.sort(key=lambda item: (item[0], item[1]))

    state = _MakerState(cfg=cfg)
    fills: list[MarkoutFillEvent] = []
    auto_pulls: list[AutoPullEvent] = []

    for ev_dt, _, kind, payload in events:
        state.flush_cancel(ev_dt)
        if kind == "lineup_start":
            state.in_lineup_window = True
            state.trigger_pull(ev_dt, "lineup_window_auto_pull", auto_pulls)
        elif kind == "lineup_end":
            state.in_lineup_window = False
            if state.mode == "silent" and state.can_quote():
                state.post_quotes()
        elif kind == "sharp" and isinstance(payload, SharpTimelinePoint):
            _apply_sharp_event(state, ev_dt, payload, auto_pulls)
        elif kind == "trade" and isinstance(payload, pm.PolymarketTradeRecord):
            fill = _handle_maker_trade(state, payload, ctx)
            if fill is not None:
                fills.append(fill)
    return fills, auto_pulls


def _run_taker_replay(
    ctx: _FillContext,
    *,
    sharp_points: Sequence[SharpTimelinePoint],
    cfg: MakerTakerReplayConfig,
) -> list[MarkoutFillEvent]:
    if not ctx.frames:
        return []
    taker_fee_rate = cfg.taker_fee_bps / 10_000.0
    fills: list[MarkoutFillEvent] = []
    last_signal_at: datetime | None = None
    last_signal_side: FillSide | None = None
    min_gap = timedelta(seconds=cfg.reaction_delay_seconds)

    for sp in sharp_points:
        vel = sp.sharp_velocity_pp_per_15m
        if abs(vel) < _EPS:
            continue
        qualifies = (
            abs(vel) >= cfg.taker_velocity_threshold_pp_per_15m
            or sp.synchronous_sharp_count >= cfg.taker_min_synchronous_sharp_count
        )
        if not qualifies:
            continue
        side: FillSide = "buy" if vel > 0.0 else "sell"
        if (
            last_signal_at is not None
            and last_signal_side == side
            and (sp.observed_at - last_signal_at) < min_gap
        ):
            continue
        last_signal_at = sp.observed_at
        last_signal_side = side

        exec_earliest = sp.observed_at + min_gap
        idx = bisect_left(ctx.frame_times, exec_earliest)
        if idx >= len(ctx.frames):
            continue
        chosen = ctx.frames[idx]
        if side == "buy":
            vwap = pmr.simulate_vwap_fill(chosen.asks, cfg.taker_notional_usdc)
            fill_px = vwap.vwap_price
        else:
            synthetic_no_asks = tuple(
                sorted(
                    (
                        pm.OrderbookLevel(
                            price=round(1.0 - lv.price, 6), size_usdc=lv.size_usdc
                        )
                        for lv in chosen.bids
                        if 0.0 < lv.price < 1.0 and lv.size_usdc > 0.0
                    ),
                    key=lambda lv: lv.price,
                )
            )
            vwap = pmr.simulate_vwap_fill(synthetic_no_asks, cfg.taker_notional_usdc)
            fill_px = (
                round(1.0 - vwap.vwap_price, 6) if vwap.vwap_price is not None else None
            )
        if fill_px is None or vwap.filled_usdc <= 0.0:
            continue
        fills.append(
            _build_fill_event(
                ctx,
                mode="taker",
                side=side,
                filled_at=chosen.observed_at,
                fill_price=fill_px,
                size_usdc=vwap.filled_usdc,
                fee_cost=taker_fee_rate,
                sniped=False,
                trigger_reason="sharp_steam_taker",
            )
        )
    return fills


def replay_maker_taker_markout(
    *,
    market_id: str,
    kickoff_utc: datetime,
    frames: Sequence[pm.OrderbookSnapshot],
    trades: Sequence[pm.PolymarketTradeRecord],
    sharp_timeline: Sequence[SharpTimelinePoint],
    config: MakerTakerReplayConfig | None = None,
) -> DualModeReplaySummary:
    """
    在录制 L2 + ``trades`` 磁带上并排执行因果 Maker / Taker Markout 回放。

    ``cancel_latency_seconds <= 0`` 或 ``reaction_delay_seconds <= 0`` 强制抛
    ``ValueError``；无有效磁带或缺少尖锐序列时诚实返回 ``insufficient_tape``。
    """
    cfg = config if config is not None else MakerTakerReplayConfig()
    cfg.validate()
    ko_utc = _require_aware_utc(kickoff_utc, "kickoff_utc")

    clean_frames = sorted(
        (
            pm.OrderbookSnapshot(
                market_id=f.market_id,
                observed_at=_require_aware_utc(f.observed_at, "frame.observed_at"),
                bids=f.bids,
                asks=f.asks,
                source_ts=f.source_ts,
                no_bids=f.no_bids,
                no_asks=f.no_asks,
            )
            for f in frames
            if f.market_id == market_id
        ),
        key=lambda f: f.observed_at,
    )
    clean_trades = sorted(
        (
            pm.PolymarketTradeRecord(
                market_id=t.market_id,
                trade_id=t.trade_id,
                side=t.side,
                price=t.price,
                size_usdc=t.size_usdc,
                traded_at=_require_aware_utc(t.traded_at, "trade.traded_at"),
            )
            for t in trades
            if t.market_id == market_id
        ),
        key=lambda t: (t.traded_at, t.trade_id),
    )
    clean_sharp = sorted(
        (
            SharpTimelinePoint(
                observed_at=_require_aware_utc(s.observed_at, "sharp.observed_at"),
                fair_prob=float(s.fair_prob),
                sharp_velocity_pp_per_15m=float(s.sharp_velocity_pp_per_15m),
                synchronous_sharp_count=int(s.synchronous_sharp_count),
            )
            for s in sharp_timeline
            if math.isfinite(s.fair_prob) and 0.0 < s.fair_prob < 1.0
        ),
        key=lambda s: s.observed_at,
    )

    if not clean_sharp or (not clean_frames and not clean_trades):
        empty_maker = _summarize_mode("maker", ())
        empty_taker = _summarize_mode("taker", ())
        note = (
            "缺少尖锐书商因果序列，无法执行诚实 Maker/Taker Markout 回放"
            if not clean_sharp
            else "尚无已录制 L2 订单簿或逐笔成交流快照"
        )
        return DualModeReplaySummary(
            status="insufficient_tape",
            market_id=market_id,
            cancel_latency_seconds=cfg.cancel_latency_seconds,
            reaction_delay_seconds=cfg.reaction_delay_seconds,
            maker=empty_maker,
            taker=empty_taker,
            auto_pulls=(),
            auto_pull_counts={
                "lineup_window_auto_pull": 0,
                "sharp_velocity_auto_pull": 0,
            },
            fills=(),
            note=note,
        )

    pre_ko_sharp = [sp for sp in clean_sharp if sp.observed_at <= ko_utc]
    closing_fair = (
        cfg.closing_fair_prob
        if cfg.closing_fair_prob is not None
        else (pre_ko_sharp[-1].fair_prob if pre_ko_sharp else None)
    )
    frame_times = [f.observed_at for f in clean_frames]
    ctx = _FillContext(
        market_id=market_id,
        frames=clean_frames,
        frame_times=frame_times,
        closing_fair_prob=closing_fair,
    )

    maker_fills, auto_pulls = _run_maker_replay(
        ctx,
        kickoff_utc=ko_utc,
        trades=clean_trades,
        sharp_points=pre_ko_sharp,
        cfg=cfg,
    )
    taker_fills = _run_taker_replay(
        ctx,
        sharp_points=pre_ko_sharp,
        cfg=cfg,
    )
    all_fills = sorted(
        [*maker_fills, *taker_fills],
        key=lambda f: (f.filled_at, 0 if f.mode == "maker" else 1),
    )
    pull_counts = {
        "lineup_window_auto_pull": sum(
            1 for p in auto_pulls if p.reason == "lineup_window_auto_pull"
        ),
        "sharp_velocity_auto_pull": sum(
            1 for p in auto_pulls if p.reason == "sharp_velocity_auto_pull"
        ),
    }
    return DualModeReplaySummary(
        status="simulated",
        market_id=market_id,
        cancel_latency_seconds=cfg.cancel_latency_seconds,
        reaction_delay_seconds=cfg.reaction_delay_seconds,
        maker=_summarize_mode("maker", maker_fills),
        taker=_summarize_mode("taker", taker_fills),
        auto_pulls=tuple(auto_pulls),
        auto_pull_counts=pull_counts,
        fills=tuple(all_fills),
    )
