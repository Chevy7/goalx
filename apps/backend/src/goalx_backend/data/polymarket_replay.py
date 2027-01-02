"""
Polymarket L2 VWAP 滑点模拟、领先-滞后影子回放与三向合成纯计算模块。

从 ``goalx_backend.data.ingest.polymarket`` 剥离至 ``evaluation`` 域：
- 采集层仅负责只读 HTTP/WS 拉取、UMA 规则边界解析与 Silver/Bronze 落盘；
- 本模块承载零 I/O 的 L2 吃单 VWAP 试算、防穿越影子回放、三向合成 Overround
  及尖锐书商变盘领先-滞后计算。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from goalx_backend.data.ingest import polymarket as pm

LagStatus = Literal["followed", "no_sharp_jump", "unfollowed", "semantic_isolated"]

_THREE_WAY_OUTCOME_COUNT = 3
_MIN_SHARP_POINTS_FOR_LAG = 2


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _require_positive_finite(value: float, label: str) -> float:
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{label} 必须 > 0 且为有限数，收到 {value}")
    return float(value)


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
    contract_semantics: pm.ContractSemantics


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
    contract_semantics: pm.ContractSemantics
    lag_seconds: float | None
    vwap_price: float | None
    fee_cost: float
    net_edge: float | None
    filled_usdc: float
    unfilled_usdc: float
    note: str = ""


@dataclass(frozen=True)
class ThreeWayOverroundBand:
    """三向买盘合成 Overround（单档名义规模，USDC）。"""

    notional_usdc: float
    overround: float | None
    sum_vwap: float | None
    partial_depth: bool
    missing_outcomes: tuple[str, ...] = ()
    merge_arb_edge: float | None = None


@dataclass(frozen=True)
class OutcomeEquivalenceQuote:
    """单向及双选方向上 ``Yes`` vs 互补 ``No`` 等价最优路径对比。"""

    outcome: pm.MarketOutcome
    yes_vwap_500: float | None
    yes_full_500: bool
    no_vwap_500: float | None
    no_full_500: bool
    split_others_vwap_500: float | None
    split_others_full_500: bool
    best_complement_route: str | None
    complement_savings_pp: float | None
    net_edge_500: float | None


@dataclass(frozen=True)
class ThreeWaySynthesisResult:
    """同场 ``90m_3way`` 合约组合成微观结构结果。"""

    comparable_to_90m_had: bool
    primary_semantics: str
    overround_ladder: tuple[ThreeWayOverroundBand, ...]
    outcomes: tuple[OutcomeEquivalenceQuote, ...]
    total_top5_depth_usdc: float
    best_outcome: pm.MarketOutcome | None
    best_side_label: str | None
    best_vwap_500: float | None
    best_net_edge_500: float | None


def simulate_vwap_fill(
    asks: Sequence[pm.OrderbookLevel],
    notional_usdc: float,
    *,
    max_levels: int = pm.MAX_L2_LEVELS,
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
    frames: Sequence[pm.OrderbookSnapshot],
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
    eligible: list[pm.OrderbookSnapshot] = []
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


def _bids_to_synthetic_no_asks(
    bids: Sequence[pm.OrderbookLevel],
) -> tuple[pm.OrderbookLevel, ...]:
    """在二元条件市场中，买互补 ``No`` 等价于 ``1 - Bid(Yes)`` 卖盘阶梯。"""
    levels: list[pm.OrderbookLevel] = []
    for lv in bids:
        if 0.0 < lv.price < 1.0 and lv.size_usdc > 0.0:
            levels.append(
                pm.OrderbookLevel(
                    price=round(1.0 - lv.price, 6), size_usdc=lv.size_usdc
                )
            )
    return tuple(sorted(levels, key=lambda x: x.price))


def synthesize_90m_3way_group(  # noqa: C901, PLR0912, PLR0915
    markets: Sequence[Mapping[str, Any]],
    *,
    fair_probs_90m: Mapping[str, float] | None = None,
    notional_ladder: Sequence[float] = pm.DEFAULT_NOTIONAL_LADDER,
) -> ThreeWaySynthesisResult:
    """
    聚合同一 ``fixture_id`` 关联市场的三向买盘合成 Overround 与 ``Yes/No`` 等价成本。

    凡主语义非 ``90m_3way`` 一律硬锁 ``comparable_to_90m_had=False``，
    且 ``net_edge=None``。
    """
    three_way = [
        m
        for m in markets
        if str(m.get("contract_semantics")) == "90m_3way"
        and str(m.get("outcome")) in {"h", "d", "a"}
    ]
    if not three_way:
        primary_sem = (
            str(markets[0].get("contract_semantics") or "unmapped_rule")
            if markets
            else "unmapped_rule"
        )
        return ThreeWaySynthesisResult(
            comparable_to_90m_had=False,
            primary_semantics=primary_sem,
            overround_ladder=(),
            outcomes=(),
            total_top5_depth_usdc=0.0,
            best_outcome=None,
            best_side_label=None,
            best_vwap_500=None,
            best_net_edge_500=None,
        )

    by_outcome: dict[pm.MarketOutcome, Mapping[str, Any]] = {}
    total_depth = 0.0
    for m in three_way:
        out_key = cast("pm.MarketOutcome", str(m["outcome"]))
        if out_key not in by_outcome:
            by_outcome[out_key] = m
        for lv in m.get("asks") or ():
            total_depth += max(0.0, float(lv.size_usdc))

    ladder: list[ThreeWayOverroundBand] = []
    for notional in notional_ladder:
        missing = tuple(o for o in ("h", "d", "a") if o not in by_outcome)
        vwaps: list[float] = []
        fee_rates: list[float] = []
        partial = bool(missing)
        for o in ("h", "d", "a"):
            entry = by_outcome.get(o)
            if entry is None:
                continue
            fee_rates.append(max(0.0, float(entry.get("fee_bps") or 0.0)) / 10_000.0)
            fill = simulate_vwap_fill(entry.get("asks") or (), notional)
            if not fill.fully_filled:
                partial = True
            if fill.vwap_price is not None:
                vwaps.append(fill.vwap_price)
            else:
                partial = True
        if len(vwaps) == _THREE_WAY_OUTCOME_COUNT:
            sum_vwap = round(sum(vwaps), 6)
            max_fee_rate = max(fee_rates) if fee_rates else 0.0
            merge_edge: float | None = None
            if not partial and sum_vwap < 1.0 - max_fee_rate:
                merge_edge = round((1.0 - max_fee_rate) - sum_vwap, 6)
            ladder.append(
                ThreeWayOverroundBand(
                    notional_usdc=float(notional),
                    overround=round(sum_vwap - 1.0, 6),
                    sum_vwap=sum_vwap,
                    partial_depth=partial,
                    missing_outcomes=missing,
                    merge_arb_edge=merge_edge,
                )
            )
        else:
            ladder.append(
                ThreeWayOverroundBand(
                    notional_usdc=float(notional),
                    overround=None,
                    sum_vwap=None,
                    partial_depth=True,
                    missing_outcomes=missing,
                    merge_arb_edge=None,
                )
            )

    ref_notional = 500.0
    label_map = {"h": "Home", "d": "Draw", "a": "Away"}
    outcome_quotes: list[OutcomeEquivalenceQuote] = []
    best_out: pm.MarketOutcome | None = None
    best_label: str | None = None
    best_vwap: float | None = None
    best_edge: float | None = None

    for o in ("h", "d", "a"):
        out_k = o
        entry = by_outcome.get(out_k)
        if entry is None:
            continue
        fee_rate = max(0.0, float(entry.get("fee_bps") or 0.0)) / 10_000.0
        yes_fill = simulate_vwap_fill(entry.get("asks") or (), ref_notional)
        recorded_no_asks = entry.get("no_asks") or ()
        no_asks = (
            recorded_no_asks
            if recorded_no_asks
            else _bids_to_synthetic_no_asks(entry.get("bids") or ())
        )
        no_fill = simulate_vwap_fill(no_asks, ref_notional)
        outcomes_tuple: tuple[pm.MarketOutcome, ...] = ("h", "d", "a")
        others: list[pm.MarketOutcome] = [x for x in outcomes_tuple if x != o]
        split_vwap: float | None = None
        split_full = False
        if all(x in by_outcome for x in others):
            f1 = simulate_vwap_fill(
                by_outcome[others[0]].get("asks") or (), ref_notional
            )
            f2 = simulate_vwap_fill(
                by_outcome[others[1]].get("asks") or (), ref_notional
            )
            if f1.vwap_price is not None and f2.vwap_price is not None:
                split_vwap = round(f1.vwap_price + f2.vwap_price, 6)
                split_full = f1.fully_filled and f2.fully_filled
        best_comp_route: str | None = None
        savings_pp: float | None = None
        if no_fill.vwap_price is not None and split_vwap is not None:
            no_eff = no_fill.vwap_price + fee_rate
            split_eff = split_vwap + 2.0 * fee_rate
            diff_pp = round((split_eff - no_eff) * 100.0, 2)
            if diff_pp > 0:
                best_comp_route = "buy_no"
                savings_pp = diff_pp
            elif diff_pp < 0:
                best_comp_route = "split"
                savings_pp = abs(diff_pp)
        fair_p = (
            float(fair_probs_90m[o])
            if fair_probs_90m is not None and o in fair_probs_90m
            else None
        )
        edge = (
            round(fair_p - (yes_fill.vwap_price + fee_rate), 6)
            if fair_p is not None
            and yes_fill.vwap_price is not None
            and yes_fill.fully_filled
            else None
        )
        no_edge = (
            round((1.0 - fair_p) - (no_fill.vwap_price + fee_rate), 6)
            if fair_p is not None
            and no_fill.vwap_price is not None
            and no_fill.fully_filled
            else None
        )
        outcome_quotes.append(
            OutcomeEquivalenceQuote(
                outcome=out_k,
                yes_vwap_500=yes_fill.vwap_price,
                yes_full_500=yes_fill.fully_filled,
                no_vwap_500=no_fill.vwap_price,
                no_full_500=no_fill.fully_filled,
                split_others_vwap_500=split_vwap,
                split_others_full_500=split_full,
                best_complement_route=best_comp_route,
                complement_savings_pp=savings_pp,
                net_edge_500=edge,
            )
        )
        # Pick highest fee-adjusted fully-filled side (Yes or complementary No).
        cand_side: tuple[float, str, float | None] | None = None
        if edge is not None:
            cand_side = (edge, f"{label_map[o]} Yes", yes_fill.vwap_price)
        if no_edge is not None and (cand_side is None or no_edge > cand_side[0]):
            cand_side = (no_edge, f"{label_map[o]} No", no_fill.vwap_price)
        if cand_side is not None and (best_edge is None or cand_side[0] > best_edge):
            best_edge = cand_side[0]
            best_out = out_k
            best_label = cand_side[1]
            best_vwap = cand_side[2]
        elif best_out is None and yes_fill.vwap_price is not None:
            best_out = out_k
            best_label = f"{label_map[o]} Yes"
            best_vwap = yes_fill.vwap_price

    return ThreeWaySynthesisResult(
        comparable_to_90m_had=True,
        primary_semantics="90m_3way",
        overround_ladder=tuple(ladder),
        outcomes=tuple(outcome_quotes),
        total_top5_depth_usdc=round(total_depth, 2),
        best_outcome=best_out,
        best_side_label=best_label,
        best_vwap_500=best_vwap,
        best_net_edge_500=best_edge,
    )


def compute_sharp_lead_lag(
    sharp_points: Sequence[tuple[datetime, float]],
    pm_points: Sequence[tuple[datetime, float]],
    *,
    as_of_utc: datetime,
    jump_threshold: float = 0.015,
    follow_ratio: float = 0.50,
    window_hours: float = 24.0,
) -> tuple[float | None, LagStatus]:
    """
    Measure Polymarket reaction lag (seconds) after the latest Pinnacle 1X2 jump.

    Strictly PIT-bounded to ``[as_of_utc - window_hours, as_of_utc]``.
    Distinguishes ``followed``, ``no_sharp_jump``, and ``unfollowed``.
    """
    cutoff = _require_aware_utc(as_of_utc, "as_of_utc")
    since = cutoff - timedelta(hours=window_hours)
    sharp_clean = sorted(
        (
            (_require_aware_utc(t, "sharp_t"), float(p))
            for t, p in sharp_points
            if since <= _require_aware_utc(t, "sharp_t") <= cutoff and math.isfinite(p)
        ),
        key=lambda item: item[0],
    )
    if len(sharp_clean) < _MIN_SHARP_POINTS_FOR_LAG:
        return None, "no_sharp_jump"

    latest_jump: tuple[datetime, float, float] | None = None
    for idx in range(1, len(sharp_clean)):
        t_cur, p_cur = sharp_clean[idx]
        _, p_prev = sharp_clean[idx - 1]
        delta = p_cur - p_prev
        if abs(delta) >= jump_threshold:
            latest_jump = (t_cur, p_prev, delta)
    if latest_jump is None:
        return None, "no_sharp_jump"

    t_sharp, _, delta = latest_jump
    target_move = abs(delta) * follow_ratio
    direction = 1.0 if delta > 0 else -1.0

    pm_clean = sorted(
        (
            (_require_aware_utc(t, "pm_t"), float(p))
            for t, p in pm_points
            if since <= _require_aware_utc(t, "pm_t") <= cutoff and math.isfinite(p)
        ),
        key=lambda item: item[0],
    )
    if not pm_clean:
        return None, "unfollowed"

    # Baseline PM price at or immediately before t_sharp (fallback earliest post-jump).
    pre_pts = [p for t, p in pm_clean if t <= t_sharp]
    baseline_pm = pre_pts[-1] if pre_pts else pm_clean[0][1]
    for t_pm, p_pm in pm_clean:
        if t_pm < t_sharp:
            continue
        if (p_pm - baseline_pm) * direction >= target_move - 1e-9:
            return round((t_pm - t_sharp).total_seconds(), 1), "followed"
    return None, "unfollowed"
