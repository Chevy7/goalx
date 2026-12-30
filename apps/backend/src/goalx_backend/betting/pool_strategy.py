"""
彩池搏冷策略（票 pool-v2/02、03；review-20260928 票 02 自 api/pool.py 下沉）。

归属（ADR-0008）：选注决策逻辑归 betting 域；纯函数、无表、无 SQL——
期次/份额取数与读模型装配（概率源策略）在 data/pool.py（含视图模型
PoolMatchView/PoolSelectionView，票 08 与装配同住所），api/pool.py 只留
路由与 HTTP 形状；本模块消费视图做纯决策。

口径（与期次详情页一致，单一正典在数据域）：
- 冷门阈值 COLD_SHARE_MAX、返奖率 POOL_RETURN_RATE 均自 data.pool 直引；
- 估计派彩赔率 = POOL_RETURN_RATE ÷ 各场份额连乘（单次抽水近似，
  未建模分彩与 price impact）；EV = 概率 × 赔率 − 1；
- 冷替换候选（票 06，E-22 修正）：按「对基础票单处替换后的整票 EV 增益 > 0」
  过滤，增益>0 ⟺ p_to/s_to > p_from/s_from——单腿自身 EV≤0 的弱优势选项可凭
  整票连乘入选；任一基础腿缺概率/份额 → 增益不可证 → 无候选（诚实降级）。
"""

from __future__ import annotations

import hashlib
import itertools
import math
import random
import sqlite3
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from goalx_backend.betting import decision
from goalx_backend.betting.store import PICK9_LEGS
from goalx_backend.betting.tax import (
    INCIDENTAL_TAX_RATE,
    TAX_FREE_THRESHOLD,
    tax_on_prize,
)
from goalx_backend.data import decision_supply, kernel_reads, pool
from goalx_backend.data.pit import utc_time
from goalx_backend.data.pool import (
    COLD_SHARE_MAX,
    DIAGNOSTIC_PROXY_SHARE,
    POOL_RETURN_RATE,
    PROXY_SHARE_UNCERTAINTY,
    PoolMatchView,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import solve_pricing_kernel

STAKE_PER_UNIT = 2.0  # 任9/14场 每注 ¥2
# 官方计提与分奖比例（传统足彩：64% 当期奖池 + 1% 调节基金）
POOL_CURRENT_PRIZE_RATE = 0.64
TTT14_TIER1_SHARE = 0.70  # 0.70 * 0.64 = 0.448
TTT14_TIER2_SHARE = 0.30  # 0.30 * 0.64 = 0.192
POOL_UNIT_BASE_CAP = 5_000_000.0  # 单注税前基本奖金封顶 ¥5,000,000
EXACT_COMBO_LIMIT = 5_000  # 超过该组合数切换确定性重要性采样
_IS_SAMPLES_PER_TIER = 1_000
_POISSON_EXACT_LIMIT = 200.0
_POISSON_CAP_EXACT_LIMIT = 5_000.0
_NEGBIN_EXACT_K_LIMIT = 25_000
_NEGBIN_EXACT_STD_LIMIT = 1_000.0
_LOG_UNDERFLOW = -700.0
# 15-point Gauss-Hermite nodes/weights for ∫ f(x) exp(-x^2) dx (Abramowitz & Stegun)
_GH15_NODES: tuple[float, ...] = (
    -4.4999907073093916,
    -3.6699503734044525,
    -2.9671669279056033,
    -2.3257324861738577,
    -1.7199925751864889,
    -1.1361155852109206,
    -0.5650695832555757,
    0.0,
    0.5650695832555757,
    1.1361155852109206,
    1.7199925751864889,
    2.3257324861738577,
    2.9671669279056033,
    3.6699503734044525,
    4.4999907073093916,
)
_GH15_WEIGHTS: tuple[float, ...] = (
    1.522475804253517e-9,
    1.059115547711067e-6,
    1.0000444123249987e-4,
    2.778068842912776e-3,
    3.078003387254608e-2,
    1.5848891579593575e-1,
    4.120286874988986e-1,
    5.641003087264175e-1,
    4.120286874988986e-1,
    1.5848891579593575e-1,
    3.078003387254608e-2,
    2.778068842912776e-3,
    1.0000444123249987e-4,
    1.059115547711067e-6,
    1.522475804253517e-9,
)
_INV_SQRT_PI = 1.0 / math.sqrt(math.pi)
_SQRT2 = math.sqrt(2.0)
_WDL_CODES: tuple[str, str, str] = ("h", "d", "a")
# 任9 固定腿数单源在 store（票 01：组合展开与选场决策同口径）
PICK9_COUNT = PICK9_LEGS

PoolGameCode = Literal["ttt14", "pick9"]
ShareSourceTag = Literal["measured", "diagnostic_proxy_share", "none"]
ValuationModelTag = Literal["actuarial", "legacy_heuristic"]
EstimationMethodTag = Literal["exact", "importance_sampling"]

COLD_CALIBER_TEXT = (
    "变体 = 基础票按「单处替换的整票 EV 增益」降序贪心替换 1..N 处"
    "（冷选项 = 份额 <25% 且替换后整票 EV 增益为正——单腿弱负 EV 可凭"
    "连乘转正，与整票 EV 列同口径；份额可为 JC 隐含投影 P0，"
    "冷判定随之带投影不确定性）；"
    "命中概率 = 各场概率连乘；估计派彩赔率 = 返奖率 65% ÷ 各场份额连乘"
    "（单次抽水近似，未建模分彩与 price impact）；EV = 概率 × 赔率 − 1。"
)

TARGET_CALIBER_TEXT = (
    "任9 选场 = 各场最高概率的前 9（log 概率和最大化贪心）；"
    "派彩不足目标时按「单处替换的整票 EV 增益」降序替换抬赔率"
    "（与生成器同口径；增益相对 14 场基础票口径——排序等价，"
    "9 腿票上绝对值按同比例缩放）；"
    "估计派彩 = 返奖率 65% ÷ 份额连乘 × ¥2/注（单次抽水近似）——"
    '实际派彩随最终池变，输出是"若命中估计得 X"，不承诺目标达成；'
    "份额可为 JC 隐含投影 P0（非实测），估计派彩不确定性随之放大。"
)


def market_views(
    conn: sqlite3.Connection, period_id: int, now: str
) -> list[PoolMatchView]:
    """Share identifiable probabilities. Keep pool payouts separate."""
    rows = pool.match_views(conn, period_id, now)
    at = datetime.fromisoformat(now)
    fids = {r.fixture_id for r in rows if r.fixture_id}
    pages = decision_supply.latest(conn, dict.fromkeys(fids, at))
    inputs = kernel_reads.from_pages(pages)
    for row in rows:
        fid = row.fixture_id
        if (
            not fid
            or fid not in inputs
            or {s.code for s in row.selections} != {"h", "d", "a"}
        ):
            continue
        kickoff = next(iter(pages[fid].values())).target.kickoff
        if (
            row.kickoff_utc != kickoff.isoformat()
            and utc_time(row.kickoff_utc) != kickoff
        ):
            continue
        k = solve_pricing_kernel(
            decision.build_market_bundle(
                str(fid), inputs[fid], decision_clock=at, kickoff_utc=kickoff
            )
        )
        if not k or not all(
            k.verdict("had", s.code).identifiable for s in row.selections
        ):
            continue
        identity = "|".join(p.model_dump_json() for _, p in sorted(pages[fid].items()))
        row.probability_version = (
            calibrated.MODEL + ":" + hashlib.sha256(identity.encode()).hexdigest()
        )
        row.probability_identified = True
        for option in row.selections:
            option.prob = k.matrix.had()[option.code]
            option.prob_source = "joint_market"
            option.ev = (
                pool.parimutuel_ev(option.prob, option.share) if option.share else None
            )
    return rows


class PoolActuarialParams(BaseModel):
    """传统足彩精算估值参数（售前可见或显式估计口径）。"""

    sales_amount: float = Field(gt=0.0)
    rollover_in: float = Field(default=0.0, ge=0.0)
    bonus_1: float = Field(default=0.0, ge=0.0)
    bonus_2: float = Field(default=0.0, ge=0.0)
    bonus_1_cap: float | None = Field(default=None, gt=0.0)
    bonus_2_cap: float | None = Field(default=None, gt=0.0)
    base_cap: float = Field(default=POOL_UNIT_BASE_CAP, gt=0.0)
    overdispersion_alpha: float = Field(default=0.0, ge=0.0)
    share_uncertainty: float = Field(default=PROXY_SHARE_UNCERTAINTY, ge=0.0, lt=1.0)

    @model_validator(mode="after")
    def _check_finite(self) -> PoolActuarialParams:
        for name in (
            "sales_amount",
            "rollover_in",
            "bonus_1",
            "bonus_2",
            "base_cap",
            "overdispersion_alpha",
        ):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"{name} 必须为有限数")
        return self


class PoolActuarialValuation(BaseModel):
    """单式/复式传统足彩整票精算估值结果。"""

    game: PoolGameCode
    valuation_model: ValuationModelTag = "actuarial"
    estimation_method: EstimationMethodTag = "exact"
    share_source: ShareSourceTag = "none"
    combination_count: int
    multiple: int
    stake: float
    fund_1_base: float
    fund_1_bonus: float
    fund_2_base: float
    fund_2_bonus: float
    tier1_hit_prob: float
    tier2_only_hit_prob: float
    tier1_expected_payout: float
    tier2_expected_payout: float
    expected_pre_tax_return: float
    expected_tax_withheld: float
    expected_after_tax_return: float
    roi: float
    downside_quantiles: dict[str, float]
    ev_sensitivity_low: float | None = None
    ev_sensitivity_high: float | None = None
    tier1_states_evaluated: int = 0
    tier2_states_evaluated: int = 0


def _tax_incremental(
    gross_self: float, existing_group_gross: float
) -> tuple[float, float]:
    """返回（本次新增税额, 归属本票的税后净收入）。"""
    if gross_self <= 0.0:
        return 0.0, 0.0
    tax_before, net_before = tax_on_prize(existing_group_gross)
    tax_after, net_after = tax_on_prize(existing_group_gross + gross_self)
    return tax_after - tax_before, net_after - net_before


def _tier_gross_payout(
    denom: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
) -> float:
    base_unit = min(cap_base, fund_base / denom) if fund_base > 0.0 else 0.0
    if fund_bonus > 0.0:
        bonus_unit = (
            min(cap_bonus, fund_bonus / denom)
            if cap_bonus is not None
            else fund_bonus / denom
        )
    else:
        bonus_unit = 0.0
    return n_self * (base_unit + bonus_unit)


def _eval_point(  # noqa: PLR0913
    k: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
    existing_group_gross: float,
    apply_tax: bool,
) -> tuple[float, float, float]:
    """返回 (gross_self, val_out, tax_inc)。"""
    gross = _tier_gross_payout(
        n_self + k, n_self, fund_base, cap_base, fund_bonus, cap_bonus
    )
    if not apply_tax:
        return gross, gross, 0.0
    tax_inc, net_inc = _tax_incremental(gross, existing_group_gross)
    return gross, net_inc, tax_inc


def _poisson_expectation_triple(  # noqa: PLR0913
    lam_others: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
    existing_group_gross: float,
    apply_tax: bool,
) -> tuple[float, float, float]:
    """返回 (E[gross_pre_tax], E[payout_out], E[tax_inc])，单遍无 Jensen 偏差。"""
    if n_self <= 0 or (fund_base <= 0.0 and fund_bonus <= 0.0):
        return 0.0, 0.0, 0.0
    if lam_others <= 0.0:
        return _eval_point(
            0.0,
            n_self,
            fund_base,
            cap_base,
            fund_bonus,
            cap_bonus,
            existing_group_gross,
            apply_tax,
        )
    sd = math.sqrt(lam_others)
    # When the cap can bind in the lower tail or crosses ¥10k tax cliff, use exact PMF
    min_denom = max(float(n_self), n_self + lam_others - 8.0 * sd)
    cap_binds = (fund_base / min_denom >= cap_base) or (
        fund_bonus > 0.0
        and cap_bonus is not None
        and fund_bonus / min_denom >= cap_bonus
    )
    max_gross = _tier_gross_payout(
        min_denom, n_self, fund_base, cap_base, fund_bonus, cap_bonus
    )
    min_gross = _tier_gross_payout(
        n_self + lam_others + 8.0 * sd,
        n_self,
        fund_base,
        cap_base,
        fund_bonus,
        cap_bonus,
    )
    cliff_straddle = apply_tax and (
        min_gross + existing_group_gross
        <= TAX_FREE_THRESHOLD
        <= max_gross + existing_group_gross
    )
    limit = (
        _POISSON_CAP_EXACT_LIMIT
        if (cap_binds or cliff_straddle)
        else _POISSON_EXACT_LIMIT
    )
    if lam_others <= limit:
        lo = max(0, int(lam_others - 10.0 * sd))
        hi = max(80, math.ceil(lam_others + 10.0 * sd))
        log_lam = math.log(lam_others)
        w_sum = 0.0
        gross_sum = 0.0
        val_sum = 0.0
        tax_sum = 0.0
        for k in range(lo, hi + 1):
            lp = -lam_others + k * log_lam - math.lgamma(k + 1)
            if lp < _LOG_UNDERFLOW:
                continue
            w = math.exp(lp)
            gross, val, tax_inc = _eval_point(
                float(k),
                n_self,
                fund_base,
                cap_base,
                fund_bonus,
                cap_bonus,
                existing_group_gross,
                apply_tax,
            )
            w_sum += w
            gross_sum += w * gross
            val_sum += w * val
            tax_sum += w * tax_inc
        if w_sum > 0.0:
            return gross_sum / w_sum, val_sum / w_sum, tax_sum / w_sum
    # Large lambda: 15-point Gauss-Hermite quadrature on Normal approximation
    gross_sum = 0.0
    val_sum = 0.0
    tax_sum = 0.0
    for node, weight in zip(_GH15_NODES, _GH15_WEIGHTS, strict=True):
        k = max(0.0, lam_others + _SQRT2 * sd * node)
        gross, val, tax_inc = _eval_point(
            k,
            n_self,
            fund_base,
            cap_base,
            fund_bonus,
            cap_bonus,
            existing_group_gross,
            apply_tax,
        )
        w = weight * _INV_SQRT_PI
        gross_sum += w * gross
        val_sum += w * val
        tax_sum += w * tax_inc
    return gross_sum, val_sum, tax_sum


def _negbin_expectation_triple(  # noqa: PLR0913
    lam_others: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
    overdispersion_alpha: float,
    existing_group_gross: float,
    apply_tax: bool,
) -> tuple[float, float, float]:
    """Gamma-Poisson NegBin 分奖期望：返回 (E[gross], E[payout_out], E[tax_inc])。"""
    if lam_others <= 0.0 or overdispersion_alpha <= 0.0:
        return _poisson_expectation_triple(
            lam_others,
            n_self,
            fund_base,
            cap_base,
            fund_bonus,
            cap_bonus,
            existing_group_gross,
            apply_tax,
        )
    r = 1.0 / overdispersion_alpha
    sd = math.sqrt(lam_others + overdispersion_alpha * lam_others * lam_others)
    hi_est = max(80, math.ceil(lam_others + 14.0 * sd))
    if sd <= _NEGBIN_EXACT_STD_LIMIT and hi_est <= _NEGBIN_EXACT_K_LIMIT:
        p = r / (r + lam_others)
        log_p = math.log(p)
        log_q = math.log1p(-p)
        lg_r = math.lgamma(r)
        lo = max(0, int(lam_others - 10.0 * sd))
        w_sum = 0.0
        gross_sum = 0.0
        val_sum = 0.0
        tax_sum = 0.0
        for k in range(lo, hi_est + 1):
            lp = math.lgamma(k + r) - lg_r - math.lgamma(k + 1) + r * log_p + k * log_q
            if lp < _LOG_UNDERFLOW:
                continue
            w = math.exp(lp)
            gross, val, tax_inc = _eval_point(
                float(k),
                n_self,
                fund_base,
                cap_base,
                fund_bonus,
                cap_bonus,
                existing_group_gross,
                apply_tax,
            )
            w_sum += w
            gross_sum += w * gross
            val_sum += w * val
            tax_sum += w * tax_inc
        if w_sum > 0.0:
            return gross_sum / w_sum, val_sum / w_sum, tax_sum / w_sum
    # Large variance: log-normal quadrature over Gamma latent multiplier xi
    sigma = math.sqrt(math.log1p(overdispersion_alpha))
    mu = -0.5 * sigma * sigma
    gross_sum = 0.0
    val_sum = 0.0
    tax_sum = 0.0
    for node, weight in zip(_GH15_NODES, _GH15_WEIGHTS, strict=True):
        xi = math.exp(mu + _SQRT2 * sigma * node)
        gross, val, tax_inc = _poisson_expectation_triple(
            lam_others * xi,
            n_self,
            fund_base,
            cap_base,
            fund_bonus,
            cap_bonus,
            existing_group_gross,
            apply_tax,
        )
        w = weight * _INV_SQRT_PI
        gross_sum += w * gross
        val_sum += w * val
        tax_sum += w * tax_inc
    return gross_sum, val_sum, tax_sum


def expected_diluted_tier_payout(  # noqa: PLR0913
    lam_others: float,
    n_self: int,
    fund_base: float,
    cap_base: float = POOL_UNIT_BASE_CAP,
    *,
    fund_bonus: float = 0.0,
    cap_bonus: float | None = None,
    overdispersion_alpha: float = 0.0,
    existing_group_gross: float = 0.0,
    apply_tax: bool = False,
) -> float:
    """精确计算泊松/负二项稀释与单注封顶下的条件期望分奖（无 Jensen 偏差）。"""
    _, val, _ = _negbin_expectation_triple(
        lam_others,
        n_self,
        fund_base,
        cap_base,
        fund_bonus,
        cap_bonus,
        overdispersion_alpha,
        existing_group_gross,
        apply_tax,
    )
    return val


def _second_tier_share(shares: Sequence[float]) -> float:
    """
    计算状态 ω 下公众二等奖份额（无除零风险）：

    ``s_2(ω) = s_1(ω) * sum_k ((1 - s_{k,ω_k}) / s_{k,ω_k})``
    等价于 ``sum_k ((1 - s_{k,ω_k}) * prod_{j!=k} s_{j,ω_j})``。
    """
    n = len(shares)
    prefix = [1.0] * n
    for i in range(1, n):
        prefix[i] = prefix[i - 1] * shares[i - 1]
    suffix = 1.0
    total = 0.0
    for i in range(n - 1, -1, -1):
        total += (1.0 - shares[i]) * prefix[i] * suffix
        suffix *= shares[i]
    return total


def _pool_funds(
    game: PoolGameCode, params: PoolActuarialParams
) -> tuple[float, float, float, float]:
    if game == "ttt14":
        return (
            TTT14_TIER1_SHARE * POOL_CURRENT_PRIZE_RATE * params.sales_amount
            + params.rollover_in,
            params.bonus_1,
            TTT14_TIER2_SHARE * POOL_CURRENT_PRIZE_RATE * params.sales_amount,
            params.bonus_2,
        )
    return (
        POOL_CURRENT_PRIZE_RATE * params.sales_amount + params.rollover_in,
        params.bonus_1,
        0.0,
        0.0,
    )


def _normalize_picks_map(
    picks: Mapping[int, str | Sequence[str]],
) -> dict[int, tuple[str, ...]]:
    out: dict[int, tuple[str, ...]] = {}
    for seq in sorted(picks):
        raw = picks[seq]
        if isinstance(raw, str):
            codes = (raw,)
        else:
            seen: list[str] = []
            for item in raw:
                if item not in seen:
                    seen.append(item)
            codes = tuple(seen)
        if not codes:
            raise ValueError(f"match_seq={seq} 缺少选项")
        out[int(seq)] = codes
    return out


def _extract_match_dists(
    views: list[PoolMatchView],
    seqs: list[int],
    *,
    share_scale: float = 1.0,
) -> tuple[
    dict[int, dict[str, float]],
    dict[int, dict[str, float]],
    ShareSourceTag,
]:
    by_seq = {v.match_seq: v for v in views}
    probs: dict[int, dict[str, float]] = {}
    shares: dict[int, dict[str, float]] = {}
    has_proxy = False
    has_measured = False
    for seq in seqs:
        view = by_seq.get(seq)
        if view is None:
            raise ValueError(f"未找到场次 match_seq={seq}")
        p_map: dict[str, float] = {}
        s_map: dict[str, float] = {}
        for sel in view.selections:
            if sel.code not in _WDL_CODES:
                continue
            if sel.prob is None or sel.share is None or sel.share <= 0.0:
                raise ValueError(f"场次 {seq} 选项 {sel.code} 缺少有效概率或份额")
            p_map[sel.code] = float(sel.prob)
            scaled = min(1.0, max(1e-6, float(sel.share) * share_scale))
            s_map[sel.code] = scaled
            if sel.share_source == DIAGNOSTIC_PROXY_SHARE:
                has_proxy = True
            elif sel.share_source == "measured":
                has_measured = True
        if set(p_map) != set(_WDL_CODES):
            raise ValueError(f"场次 {seq} 缺少完整胜平负三向分布")
        probs[seq] = p_map
        shares[seq] = s_map
    source_tag: ShareSourceTag = (
        "diagnostic_proxy_share"
        if has_proxy
        else "measured"
        if has_measured
        else "none"
    )
    return probs, shares, source_tag


def _weighted_quantiles(
    atoms: list[tuple[float, float]],
) -> dict[str, float]:
    total_w = sum(w for _, w in atoms)
    if total_w < 1.0:
        atoms = [*atoms, (0.0, 1.0 - total_w)]
    elif total_w > 1.0 + 1e-12:
        atoms = [(v, w / total_w) for v, w in atoms]
    atoms.sort(key=lambda item: item[0])
    targets = (
        ("p05", 0.05),
        ("p25", 0.25),
        ("p50", 0.50),
        ("p75", 0.75),
        ("p95", 0.95),
    )
    result: dict[str, float] = {}
    cum = 0.0
    idx = 0
    for name, q in targets:
        while idx < len(atoms) - 1 and cum + atoms[idx][1] < q - 1e-15:
            cum += atoms[idx][1]
            idx += 1
        result[name] = round(atoms[idx][0], 2)
    return result


def _poisson_dist_points(
    lam_others: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
) -> list[tuple[float, float]]:
    """返回归一化 `(weight, gross_pre_tax)` 泊松稀释离散分布点。"""
    if n_self <= 0 or (fund_base <= 0.0 and fund_bonus <= 0.0):
        return [(1.0, 0.0)]
    if lam_others <= 0.0:
        return [
            (
                1.0,
                _tier_gross_payout(
                    float(n_self), n_self, fund_base, cap_base, fund_bonus, cap_bonus
                ),
            )
        ]
    sd = math.sqrt(lam_others)
    min_denom = max(float(n_self), n_self + lam_others - 8.0 * sd)
    cap_binds = (fund_base / min_denom >= cap_base) or (
        fund_bonus > 0.0
        and cap_bonus is not None
        and fund_bonus / min_denom >= cap_bonus
    )
    max_gross = _tier_gross_payout(
        min_denom, n_self, fund_base, cap_base, fund_bonus, cap_bonus
    )
    min_gross = _tier_gross_payout(
        n_self + lam_others + 8.0 * sd,
        n_self,
        fund_base,
        cap_base,
        fund_bonus,
        cap_bonus,
    )
    cliff_straddle = min_gross <= TAX_FREE_THRESHOLD <= max_gross
    limit = (
        _POISSON_CAP_EXACT_LIMIT
        if (cap_binds or cliff_straddle)
        else _POISSON_EXACT_LIMIT
    )
    if lam_others <= limit:
        lo = max(0, int(lam_others - 10.0 * sd))
        hi = max(80, math.ceil(lam_others + 10.0 * sd))
        log_lam = math.log(lam_others)
        pts: list[tuple[float, float]] = []
        w_sum = 0.0
        for k in range(lo, hi + 1):
            lp = -lam_others + k * log_lam - math.lgamma(k + 1)
            if lp < _LOG_UNDERFLOW:
                continue
            w = math.exp(lp)
            g = _tier_gross_payout(
                n_self + k, n_self, fund_base, cap_base, fund_bonus, cap_bonus
            )
            pts.append((w, g))
            w_sum += w
        if w_sum > 0.0:
            return [(w / w_sum, g) for w, g in pts]
    pts_gh: list[tuple[float, float]] = []
    for node, weight in zip(_GH15_NODES, _GH15_WEIGHTS, strict=True):
        k = max(0.0, lam_others + _SQRT2 * sd * node)
        g = _tier_gross_payout(
            n_self + k, n_self, fund_base, cap_base, fund_bonus, cap_bonus
        )
        pts_gh.append((weight * _INV_SQRT_PI, g))
    return pts_gh


def _negbin_dist_points(
    lam_others: float,
    n_self: int,
    fund_base: float,
    cap_base: float,
    fund_bonus: float,
    cap_bonus: float | None,
    overdispersion_alpha: float,
) -> list[tuple[float, float]]:
    """返回归一化 `(weight, gross_pre_tax)` 负二项稀释离散分布点。"""
    if lam_others <= 0.0 or overdispersion_alpha <= 0.0:
        return _poisson_dist_points(
            lam_others, n_self, fund_base, cap_base, fund_bonus, cap_bonus
        )
    r = 1.0 / overdispersion_alpha
    sd = math.sqrt(lam_others + overdispersion_alpha * lam_others * lam_others)
    hi_est = max(80, math.ceil(lam_others + 14.0 * sd))
    if sd <= _NEGBIN_EXACT_STD_LIMIT and hi_est <= _NEGBIN_EXACT_K_LIMIT:
        p = r / (r + lam_others)
        log_p = math.log(p)
        log_q = math.log1p(-p)
        lg_r = math.lgamma(r)
        lo = max(0, int(lam_others - 10.0 * sd))
        pts: list[tuple[float, float]] = []
        w_sum = 0.0
        for k in range(lo, hi_est + 1):
            lp = math.lgamma(k + r) - lg_r - math.lgamma(k + 1) + r * log_p + k * log_q
            if lp < _LOG_UNDERFLOW:
                continue
            w = math.exp(lp)
            g = _tier_gross_payout(
                n_self + k, n_self, fund_base, cap_base, fund_bonus, cap_bonus
            )
            pts.append((w, g))
            w_sum += w
        if w_sum > 0.0:
            return [(w / w_sum, g) for w, g in pts]
    sigma = math.sqrt(math.log1p(overdispersion_alpha))
    mu = -0.5 * sigma * sigma
    merged: list[tuple[float, float]] = []
    for node, weight in zip(_GH15_NODES, _GH15_WEIGHTS, strict=True):
        xi = math.exp(mu + _SQRT2 * sigma * node)
        mix_w = weight * _INV_SQRT_PI
        for wp, gp in _poisson_dist_points(
            lam_others * xi, n_self, fund_base, cap_base, fund_bonus, cap_bonus
        ):
            merged.append((mix_w * wp, gp))
    return merged


def _eval_simultaneous_tier1_tier2(
    t1_pts: list[tuple[float, float]],
    t2_pts: list[tuple[float, float]],
    existing_group_gross: float,
) -> tuple[float, float, float, float]:
    """
    在 `(K_1, K_2)` 联合分布上精确积分 20% 偶然所得税悬崖（零 Jensen 偏差）。

    利用二等奖按金额排序的后缀和，单次复杂度 `O(N1 * log N2)`。
    """
    t2_sorted = sorted(t2_pts, key=lambda item: item[1])
    g2_vals = [g for _, g in t2_sorted]
    n2 = len(t2_sorted)
    tail_w = [0.0] * (n2 + 1)
    tail_wg = [0.0] * (n2 + 1)
    for i in range(n2 - 1, -1, -1):
        w2, g2 = t2_sorted[i]
        tail_w[i] = tail_w[i + 1] + w2
        tail_wg[i] = tail_wg[i + 1] + w2 * g2
    e_t1_pre = sum(w1 * g1 for w1, g1 in t1_pts)
    e_t2_pre = tail_wg[0]
    tax_before, _ = tax_on_prize(existing_group_gross)
    cond_tax = 0.0
    for w1, g1 in t1_pts:
        base = existing_group_gross + g1
        if base > TAX_FREE_THRESHOLD:
            tax_1 = INCIDENTAL_TAX_RATE * base - tax_before
            cond_tax += w1 * (tax_1 + INCIDENTAL_TAX_RATE * e_t2_pre)
        else:
            cutoff = TAX_FREE_THRESHOLD - base
            idx = bisect_right(g2_vals, cutoff)
            # base <= TAX_FREE_THRESHOLD => tax_before == 0.0
            t2_tax_and_base = INCIDENTAL_TAX_RATE * (base * tail_w[idx] + tail_wg[idx])
            cond_tax += w1 * t2_tax_and_base
    cond_after = e_t1_pre + e_t2_pre - cond_tax
    return e_t1_pre, e_t2_pre, cond_tax, cond_after


def _eval_state_combined(  # noqa: PLR0913
    *,
    p_state: float,
    lam_1: float,
    lam_2: float,
    n_self_1: int,
    n_self_2: int,
    funds: tuple[float, float, float, float],
    params: PoolActuarialParams,
    existing_group_gross: float,
) -> tuple[float, float, float, float, float]:
    """返回 (e_t1_pre, e_t2_pre, e_tax, e_after_inc, cond_after_inc)。"""
    f1b, f1x, f2b, f2x = funds
    e_t1_pre = 0.0
    e_t2_pre = 0.0
    if n_self_1 > 0 and n_self_2 == 0:
        e_t1_pre, cond_after, cond_tax = _negbin_expectation_triple(
            lam_1,
            n_self_1,
            f1b,
            params.base_cap,
            f1x,
            params.bonus_1_cap,
            params.overdispersion_alpha,
            existing_group_gross,
            apply_tax=True,
        )
    elif n_self_1 == 0 and n_self_2 > 0:
        e_t2_pre, cond_after, cond_tax = _negbin_expectation_triple(
            lam_2,
            n_self_2,
            f2b,
            params.base_cap,
            f2x,
            params.bonus_2_cap,
            params.overdispersion_alpha,
            existing_group_gross,
            apply_tax=True,
        )
    else:
        t1_pts = _negbin_dist_points(
            lam_1,
            n_self_1,
            f1b,
            params.base_cap,
            f1x,
            params.bonus_1_cap,
            params.overdispersion_alpha,
        )
        t2_pts = _negbin_dist_points(
            lam_2,
            n_self_2,
            f2b,
            params.base_cap,
            f2x,
            params.bonus_2_cap,
            params.overdispersion_alpha,
        )
        e_t1_pre, e_t2_pre, cond_tax, cond_after = _eval_simultaneous_tier1_tier2(
            t1_pts, t2_pts, existing_group_gross
        )
    return (
        p_state * e_t1_pre,
        p_state * e_t2_pre,
        p_state * cond_tax,
        p_state * cond_after,
        cond_after,
    )


def _sample_code(
    rng: random.Random, codes: Sequence[str], weights: Mapping[str, float]
) -> str:
    total = sum(weights[c] for c in codes)
    draw = rng.random() * total
    acc = 0.0
    for c in codes:
        acc += weights[c]
        if draw <= acc:
            return c
    return codes[-1]


def _run_ttt14_actuarial(  # noqa: C901, PLR0912, PLR0913, PLR0915
    picks_norm: dict[int, tuple[str, ...]],
    seqs: list[int],
    probs: dict[int, dict[str, float]],
    shares: dict[int, dict[str, float]],
    params: PoolActuarialParams,
    multiple: int,
    existing_group_gross: float,
    seed: int,
) -> tuple[
    float,
    float,
    float,
    float,
    float,
    float,
    list[tuple[float, float]],
    int,
    int,
    EstimationMethodTag,
]:
    funds = _pool_funds("ttt14", params)
    m_total = params.sales_amount / STAKE_PER_UNIT
    combos = math.prod(len(picks_norm[s]) for s in seqs)
    p_ak = [sum(probs[s][c] for c in picks_norm[s]) for s in seqs]
    p_t1_total = math.prod(p_ak)
    miss_probs = [
        (1.0 - p_ak[k]) * math.prod(p_ak[j] for j in range(14) if j != k)
        for k in range(14)
    ]
    p_t2_total = sum(miss_probs)
    simul_n2 = multiple * sum(len(picks_norm[s]) - 1 for s in seqs)

    t1_pre = 0.0
    t2_pre = 0.0
    tax_exp = 0.0
    after_exp = 0.0
    atoms: list[tuple[float, float]] = []
    n_t1_eval = 0
    n_t2_eval = 0

    def _accumulate(p_w: float, outcome: list[str], n1: int, n2: int) -> None:
        nonlocal t1_pre, t2_pre, tax_exp, after_exp
        s_vec = [shares[seqs[i]][outcome[i]] for i in range(14)]
        s1 = math.prod(s_vec)
        s2 = _second_tier_share(s_vec)
        d1, d2, dt, da, cond_a = _eval_state_combined(
            p_state=p_w,
            lam_1=m_total * s1,
            lam_2=m_total * s2,
            n_self_1=n1,
            n_self_2=n2,
            funds=funds,
            params=params,
            existing_group_gross=existing_group_gross,
        )
        t1_pre += d1
        t2_pre += d2
        tax_exp += dt
        after_exp += da
        atoms.append((cond_a, p_w))

    if combos <= EXACT_COMBO_LIMIT:
        method: EstimationMethodTag = "exact"
        for combo in itertools.product(*(picks_norm[s] for s in seqs)):
            p_w = math.prod(probs[seqs[i]][combo[i]] for i in range(14))
            _accumulate(p_w, list(combo), multiple, simul_n2)
            n_t1_eval += 1
        for k in range(14):
            s_k = seqs[k]
            miss_codes = [c for c in _WDL_CODES if c not in picks_norm[s_k]]
            if not miss_codes:
                continue
            d_k = len(picks_norm[s_k])
            other_choices = [
                picks_norm[seqs[j]] if j != k else tuple(miss_codes) for j in range(14)
            ]
            for outcome in itertools.product(*other_choices):
                p_w = math.prod(probs[seqs[i]][outcome[i]] for i in range(14))
                _accumulate(p_w, list(outcome), 0, multiple * d_k)
                n_t2_eval += 1
    else:
        method = "importance_sampling"
        rng = random.Random(seed)  # noqa: S311 - 确定性蒙特卡洛采样
        if p_t1_total > 0.0:
            w_each = p_t1_total / _IS_SAMPLES_PER_TIER
            for _ in range(_IS_SAMPLES_PER_TIER):
                outcome = [_sample_code(rng, picks_norm[s], probs[s]) for s in seqs]
                _accumulate(w_each, outcome, multiple, simul_n2)
                n_t1_eval += 1
        if p_t2_total > 0.0:
            k_indices = [k for k in range(14) if miss_probs[k] > 0.0]
            k_weights = {str(k): miss_probs[k] for k in k_indices}
            w_each = p_t2_total / _IS_SAMPLES_PER_TIER
            for _ in range(_IS_SAMPLES_PER_TIER):
                k = int(_sample_code(rng, [str(i) for i in k_indices], k_weights))
                outcome = []
                for j in range(14):
                    if j == k:
                        miss_codes = [
                            c for c in _WDL_CODES if c not in picks_norm[seqs[j]]
                        ]
                        outcome.append(_sample_code(rng, miss_codes, probs[seqs[j]]))
                    else:
                        outcome.append(
                            _sample_code(rng, picks_norm[seqs[j]], probs[seqs[j]])
                        )
                _accumulate(w_each, outcome, 0, multiple * len(picks_norm[seqs[k]]))
                n_t2_eval += 1

    return (
        p_t1_total,
        p_t2_total,
        t1_pre,
        t2_pre,
        tax_exp,
        after_exp,
        atoms,
        n_t1_eval,
        n_t2_eval,
        method,
    )


_PICK9_MAX_EXACT_SUBSETS_PER_STATE = 250


def _pick9_win_dp(p_nb: Sequence[float], need: int) -> list[list[float]]:
    """Backward DP: `dp[i][r]` = prob that >= r of `p_nb[i:]` hit."""
    u = len(p_nb)
    dp = [[0.0] * (need + 1) for _ in range(u + 1)]
    for i in range(u + 1):
        dp[i][0] = 1.0
    for i in range(u - 1, -1, -1):
        pi = p_nb[i]
        for r in range(1, need + 1):
            dp[i][r] = pi * dp[i + 1][r - 1] + (1.0 - pi) * dp[i + 1][r]
    return dp


def _count_pick9_win_states(
    picks_norm: dict[int, tuple[str, ...]],
    banker_set: Sequence[int],
    non_bankers: Sequence[int],
    need: int,
) -> int:
    u = len(non_bankers)
    b_mult = math.prod(len(picks_norm[b]) for b in banker_set) if banker_set else 1
    dp = [0] * (u + 1)
    dp[0] = 1
    for s in non_bankers:
        deg = len(picks_norm[s])
        for c in range(u, 0, -1):
            dp[c] += dp[c - 1] * deg
    return b_mult * sum(dp[need:])


def _sample_pick9_hit_indices(
    rng: random.Random,
    p_nb: Sequence[float],
    dp: list[list[float]],
    need: int,
) -> list[int]:
    """Sample a non-banker hit subset conditioned on at least `need` hits."""
    hits: list[int] = []
    rem = need
    u = len(p_nb)
    for i in range(u):
        total = dp[i][rem]
        p_hit_branch = p_nb[i] * dp[i + 1][max(0, rem - 1)]
        if total <= 0.0:
            break
        if rng.random() * total <= p_hit_branch:
            hits.append(i)
            rem = max(0, rem - 1)
    return hits


def _run_pick9_actuarial(  # noqa: C901, PLR0912, PLR0913, PLR0915
    picks_norm: dict[int, tuple[str, ...]],
    seqs: list[int],
    probs: dict[int, dict[str, float]],
    shares: dict[int, dict[str, float]],
    params: PoolActuarialParams,
    multiple: int,
    bankers: Sequence[int] | None,
    existing_group_gross: float,
    seed: int,
) -> tuple[
    float,
    float,
    float,
    float,
    float,
    float,
    list[tuple[float, float]],
    int,
    int,
    EstimationMethodTag,
]:
    banker_set = sorted(set(bankers or ()))
    non_bankers = [s for s in seqs if s not in banker_set]
    need = PICK9_COUNT - len(banker_set)
    if need < 0 or need > len(non_bankers):
        raise ValueError("任9 胆码数量非法")
    subsets = [
        sorted([*banker_set, *comb])
        for comb in itertools.combinations(non_bankers, need)
    ]
    total_combos = sum(math.prod(len(picks_norm[s]) for s in sub) for sub in subsets)
    funds = _pool_funds("pick9", params)
    f1b, f1x, _, _ = funds
    m_total = params.sales_amount / STAKE_PER_UNIT
    t1_pre = 0.0
    tax_exp = 0.0
    after_exp = 0.0
    hit_prob = 0.0
    atoms: list[tuple[float, float]] = []
    n_t1_eval = 0

    def _accum_sub(p_w: float, sub: list[int], outcome: Sequence[str], n1: int) -> None:
        nonlocal t1_pre, tax_exp, after_exp
        s1 = math.prod(shares[sub[i]][outcome[i]] for i in range(len(sub)))
        d1, _, dt, da, cond_a = _eval_state_combined(
            p_state=p_w,
            lam_1=m_total * s1,
            lam_2=0.0,
            n_self_1=n1,
            n_self_2=0,
            funds=funds,
            params=params,
            existing_group_gross=existing_group_gross,
        )
        t1_pre += d1
        tax_exp += dt
        after_exp += da
        atoms.append((cond_a, p_w))

    def _accum_joint_state(
        p_w: float,
        outcome_map: dict[int, str],
        hit_nb_seqs: Sequence[int],
        rng_opt: random.Random | None,
    ) -> None:
        nonlocal t1_pre, tax_exp, after_exp
        n_win_subs = math.comb(len(hit_nb_seqs), need)
        if n_win_subs == 1:
            sub = sorted([*banker_set, *hit_nb_seqs])
            _accum_sub(p_w, sub, [outcome_map[s] for s in sub], multiple)
            return
        if rng_opt is not None and n_win_subs > _PICK9_MAX_EXACT_SUBSETS_PER_STATE:
            chosen_combs = [
                tuple(sorted(rng_opt.sample(list(hit_nb_seqs), need)))
                for _ in range(_PICK9_MAX_EXACT_SUBSETS_PER_STATE)
            ]
            scale = n_win_subs / float(_PICK9_MAX_EXACT_SUBSETS_PER_STATE)
        else:
            chosen_combs = list(itertools.combinations(hit_nb_seqs, need))
            scale = 1.0
        b_share = (
            math.prod(shares[b][outcome_map[b]] for b in banker_set)
            if banker_set
            else 1.0
        )
        total_gross = 0.0
        for comb in chosen_combs:
            s1 = b_share * math.prod(shares[s][outcome_map[s]] for s in comb)
            g_sub, _, _ = _negbin_expectation_triple(
                m_total * s1,
                multiple,
                f1b,
                params.base_cap,
                f1x,
                params.bonus_1_cap,
                params.overdispersion_alpha,
                existing_group_gross,
                apply_tax=False,
            )
            total_gross += g_sub
        total_gross *= scale
        cond_tax, cond_after = _tax_incremental(total_gross, existing_group_gross)
        t1_pre += p_w * total_gross
        tax_exp += p_w * cond_tax
        after_exp += p_w * cond_after
        atoms.append((cond_after, p_w))

    if len(subsets) == 1:
        sub = subsets[0]
        hit_prob = math.prod(sum(probs[s][c] for c in picks_norm[s]) for s in sub)
        if total_combos <= EXACT_COMBO_LIMIT:
            method: EstimationMethodTag = "exact"
            for combo in itertools.product(*(picks_norm[s] for s in sub)):
                p_w = math.prod(probs[sub[i]][combo[i]] for i in range(9))
                _accum_sub(p_w, sub, combo, multiple)
                n_t1_eval += 1
        else:
            method = "importance_sampling"
            rng = random.Random(seed)  # noqa: S311 - 确定性蒙特卡洛采样
            w_each = hit_prob / _IS_SAMPLES_PER_TIER
            for _ in range(_IS_SAMPLES_PER_TIER):
                outcome = [_sample_code(rng, picks_norm[s], probs[s]) for s in sub]
                _accum_sub(w_each, sub, outcome, multiple)
                n_t1_eval += 1
    else:
        # Exact disjoint state partition across compound pick9 (no double-counted
        # hit probability or independent tax-free thresholds per winning subset).
        p_bankers = (
            math.prod(sum(probs[b][c] for c in picks_norm[b]) for b in banker_set)
            if banker_set
            else 1.0
        )
        p_nb = [sum(probs[s][c] for c in picks_norm[s]) for s in non_bankers]
        dp = _pick9_win_dp(p_nb, need)
        hit_prob = p_bankers * dp[0][need]
        u = len(non_bankers)
        total_win_states = _count_pick9_win_states(
            picks_norm, banker_set, non_bankers, need
        )
        if total_win_states <= EXACT_COMBO_LIMIT and hit_prob > 0.0:
            method = "exact"
            banker_products = (
                list(itertools.product(*(picks_norm[b] for b in banker_set)))
                if banker_set
                else [()]
            )
            for b_combo in banker_products:
                p_bc = (
                    math.prod(
                        probs[b][code]
                        for b, code in zip(banker_set, b_combo, strict=True)
                    )
                    if banker_set
                    else 1.0
                )
                base_map = dict(zip(banker_set, b_combo, strict=True))
                for r in range(need, u + 1):
                    for hit_idxs in itertools.combinations(range(u), r):
                        hit_set = set(hit_idxs)
                        p_miss = math.prod(
                            1.0 - p_nb[j] for j in range(u) if j not in hit_set
                        )
                        if p_miss <= 0.0 and any(j not in hit_set for j in range(u)):
                            continue
                        hit_nb_seqs = [non_bankers[i] for i in hit_idxs]
                        for nb_combo in itertools.product(
                            *(picks_norm[s] for s in hit_nb_seqs)
                        ):
                            p_w = (
                                p_bc
                                * p_miss
                                * math.prod(
                                    probs[s][code]
                                    for s, code in zip(
                                        hit_nb_seqs, nb_combo, strict=True
                                    )
                                )
                            )
                            outcome_map = {
                                **base_map,
                                **dict(zip(hit_nb_seqs, nb_combo, strict=True)),
                            }
                            _accum_joint_state(p_w, outcome_map, hit_nb_seqs, None)
                            n_t1_eval += 1
        elif hit_prob > 0.0:
            method = "importance_sampling"
            rng = random.Random(seed)  # noqa: S311 - 确定性蒙特卡洛采样
            w_each = hit_prob / _IS_SAMPLES_PER_TIER
            for _ in range(_IS_SAMPLES_PER_TIER):
                outcome_map = {
                    b: _sample_code(rng, picks_norm[b], probs[b]) for b in banker_set
                }
                hit_idxs = _sample_pick9_hit_indices(rng, p_nb, dp, need)
                hit_nb_seqs = [non_bankers[i] for i in hit_idxs]
                for s in hit_nb_seqs:
                    outcome_map[s] = _sample_code(rng, picks_norm[s], probs[s])
                _accum_joint_state(w_each, outcome_map, hit_nb_seqs, rng)
                n_t1_eval += 1
        else:
            method = "exact"

    return (
        hit_prob,
        0.0,
        t1_pre,
        0.0,
        tax_exp,
        after_exp,
        atoms,
        n_t1_eval,
        0,
        method,
    )


def _count_pick9_combos(
    picks_norm: dict[int, tuple[str, ...]],
    seqs: list[int],
    bankers: Sequence[int] | None,
) -> int:
    banker_set = sorted(set(bankers or ()))
    if any(b not in picks_norm for b in banker_set):
        raise ValueError("胆码必须包含在已选场次中")
    non_bankers = [s for s in seqs if s not in banker_set]
    need = PICK9_COUNT - len(banker_set)
    if need < 0 or need > len(non_bankers):
        raise ValueError("任9 胆码或选场数量非法")
    return sum(
        math.prod(len(picks_norm[s]) for s in (*banker_set, *comb))
        for comb in itertools.combinations(non_bankers, need)
    )


def evaluate_pool_slip_actuarial(  # noqa: PLR0913
    picks: Mapping[int, str | Sequence[str]],
    views: list[PoolMatchView],
    *,
    game: PoolGameCode,
    params: PoolActuarialParams,
    multiple: int = 1,
    bankers: Sequence[int] | None = None,
    existing_group_gross: float = 0.0,
    seed: int = 20261230,
) -> PoolActuarialValuation:
    """
    传统足彩单式/复式整票精算估值引擎（``ttt14`` / ``pick9``）。

    包含滚存转入、专项派奖（独立封顶）、泊松/负二项分奖稀释、单注 ``¥5,000,000``
    基本奖金封顶、``ttt14`` 精确二等奖与复式自稀释、以及同 ``(game, period_no)``
    ``计税组`` ``20%`` 偶然所得税。
    """
    if multiple < 1 or not isinstance(multiple, int):
        raise ValueError("multiple 必须为 >= 1 的整数")
    picks_norm = _normalize_picks_map(picks)
    seqs = sorted(picks_norm)
    if game == "ttt14":
        if len(seqs) != 14:  # noqa: PLR2004
            raise ValueError(f"ttt14 需要 14 场，收到 {len(seqs)}")
        if bankers:
            raise ValueError("ttt14 不支持设胆")
        combos = math.prod(len(picks_norm[s]) for s in seqs)
    else:
        if len(seqs) < PICK9_COUNT:
            raise ValueError(f"pick9 至少需要 {PICK9_COUNT} 场，收到 {len(seqs)}")
        combos = _count_pick9_combos(picks_norm, seqs, bankers)

    probs, shares, share_source = _extract_match_dists(views, seqs)
    funds = _pool_funds(game, params)
    stake = float(combos * multiple) * STAKE_PER_UNIT

    if game == "ttt14":
        (
            p_t1,
            p_t2,
            t1_pre,
            t2_pre,
            tax_exp,
            after_exp,
            atoms,
            n_t1_eval,
            n_t2_eval,
            method,
        ) = _run_ttt14_actuarial(
            picks_norm,
            seqs,
            probs,
            shares,
            params,
            multiple,
            existing_group_gross,
            seed,
        )
    else:
        (
            p_t1,
            p_t2,
            t1_pre,
            t2_pre,
            tax_exp,
            after_exp,
            atoms,
            n_t1_eval,
            n_t2_eval,
            method,
        ) = _run_pick9_actuarial(
            picks_norm,
            seqs,
            probs,
            shares,
            params,
            multiple,
            bankers,
            existing_group_gross,
            seed,
        )

    pre_tax = t1_pre + t2_pre
    roi = (after_exp - stake) / stake if stake > 0.0 else 0.0
    quantiles = _weighted_quantiles(atoms)

    ev_sens_low: float | None = None
    ev_sens_high: float | None = None
    if share_source == DIAGNOSTIC_PROXY_SHARE and params.share_uncertainty > 0.0:
        u = params.share_uncertainty
        sens_vals = [roi]
        for scale in (1.0 - u, 1.0 + u):
            _, s_scaled, _ = _extract_match_dists(views, seqs, share_scale=scale)
            if game == "ttt14":
                res_s = _run_ttt14_actuarial(
                    picks_norm,
                    seqs,
                    probs,
                    s_scaled,
                    params,
                    multiple,
                    existing_group_gross,
                    seed,
                )
            else:
                res_s = _run_pick9_actuarial(
                    picks_norm,
                    seqs,
                    probs,
                    s_scaled,
                    params,
                    multiple,
                    bankers,
                    existing_group_gross,
                    seed,
                )
            sens_vals.append((res_s[5] - stake) / stake if stake > 0.0 else 0.0)
        ev_sens_low = round(min(sens_vals), 6)
        ev_sens_high = round(max(sens_vals), 6)

    return PoolActuarialValuation(
        game=game,
        valuation_model="actuarial",
        estimation_method=method,
        share_source=share_source,
        combination_count=combos,
        multiple=multiple,
        stake=round(stake, 2),
        fund_1_base=round(funds[0], 2),
        fund_1_bonus=round(funds[1], 2),
        fund_2_base=round(funds[2], 2),
        fund_2_bonus=round(funds[3], 2),
        tier1_hit_prob=round(p_t1, 12),
        tier2_only_hit_prob=round(p_t2, 12),
        tier1_expected_payout=round(t1_pre, 6),
        tier2_expected_payout=round(t2_pre, 6),
        expected_pre_tax_return=round(pre_tax, 6),
        expected_tax_withheld=round(tax_exp, 6),
        expected_after_tax_return=round(after_exp, 6),
        roi=round(roi, 6),
        downside_quantiles=quantiles,
        ev_sensitivity_low=ev_sens_low,
        ev_sensitivity_high=ev_sens_high,
        tier1_states_evaluated=n_t1_eval,
        tier2_states_evaluated=n_t2_eval,
    )


def _share_source_for_picks(
    picks: Mapping[int, str], views: list[PoolMatchView]
) -> ShareSourceTag:
    by_seq = {v.match_seq: v for v in views}
    has_proxy = False
    has_measured = False
    for seq, code in picks.items():
        view = by_seq.get(seq)
        if view is None:
            continue
        sel = next((s for s in view.selections if s.code == code), None)
        if sel is None:
            continue
        if sel.share_source == DIAGNOSTIC_PROXY_SHARE:
            has_proxy = True
        elif sel.share_source == "measured":
            has_measured = True
    if has_proxy:
        return "diagnostic_proxy_share"
    if has_measured:
        return "measured"
    return "none"


class ColdSwapView(BaseModel):
    """一处冷门替换。"""

    match_seq: int
    from_code: str
    to_code: str
    ev_gain: float  # 对基础票单处替换后的整票 EV 增益（票 06 口径）


class ColdTicketView(BaseModel):
    """一张票的估值：命中概率 / 估计派彩赔率 / EV（精算或旧启发式显式标明）。"""

    picks: dict[str, str]  # str(seq) → h/d/a
    swaps: list[ColdSwapView] = []
    hit_prob: float | None = None  # ∏p；任一场缺概率 → None
    est_odds: float | None = None  # 精算=期望税前派彩/本金；旧口径=R/∏share
    ev: float | None = None  # 精算=税后 ROI；旧口径=hit_prob × est_odds − 1
    share_source: ShareSourceTag = "none"
    valuation_model: ValuationModelTag = "legacy_heuristic"
    actuarial: PoolActuarialValuation | None = None


def ticket_view(
    picks: dict[int, str],
    views: list[PoolMatchView],
    swaps: list[ColdSwapView] | None = None,
    *,
    game: PoolGameCode | None = None,
    pool_params: PoolActuarialParams | None = None,
    multiple: int = 1,
    existing_group_gross: float = 0.0,
) -> ColdTicketView:
    """
    票面 → 估值视图（传入 ``pool_params`` 时走完整精算模型）。

    任一场缺概率/份额或份额 ≤0 时估值 None，picks 照返。
    """
    share_source = _share_source_for_picks(picks, views)
    effective_game: PoolGameCode | None = game
    if effective_game is None and pool_params is not None:
        effective_game = "ttt14" if len(picks) == 14 else "pick9"  # noqa: PLR2004

    if pool_params is not None and effective_game is not None:
        try:
            act = evaluate_pool_slip_actuarial(
                picks,
                views,
                game=effective_game,
                params=pool_params,
                multiple=multiple,
                existing_group_gross=existing_group_gross,
            )
        except ValueError:
            return ColdTicketView(
                picks={str(seq): code for seq, code in sorted(picks.items())},
                swaps=swaps or [],
                share_source=share_source,
                valuation_model="actuarial",
            )
        est_odds = act.expected_pre_tax_return / act.stake if act.stake > 0.0 else None
        return ColdTicketView(
            picks={str(seq): code for seq, code in sorted(picks.items())},
            swaps=swaps or [],
            hit_prob=round(act.tier1_hit_prob, 6),
            est_odds=round(est_odds, 2) if est_odds is not None else None,
            ev=round(act.roi, 4),
            share_source=act.share_source,
            valuation_model="actuarial",
            actuarial=act,
        )

    by_seq = {v.match_seq: v for v in views}
    hit_prob: float | None = 1.0
    est_odds = None
    share_prod = 1.0
    for seq, code in sorted(picks.items()):
        sel = next((s for s in by_seq[seq].selections if s.code == code), None)
        # share ≤0（实测 0.0 可流入，与 cold_candidates 同护栏）与缺数据同路：
        # 否则 POOL_RETURN_RATE/share_prod 会 ZeroDivision
        if sel is None or sel.prob is None or sel.share is None or sel.share <= 0:
            hit_prob, est_odds = None, None
            break
        hit_prob *= sel.prob
        share_prod *= sel.share
    if hit_prob is not None:
        est_odds = POOL_RETURN_RATE / share_prod
    ev = (
        hit_prob * est_odds - 1
        if (hit_prob is not None and est_odds is not None)
        else None
    )
    return ColdTicketView(
        picks={str(seq): code for seq, code in sorted(picks.items())},
        swaps=swaps or [],
        hit_prob=round(hit_prob, 6) if hit_prob is not None else None,
        est_odds=round(est_odds, 2) if est_odds is not None else None,
        ev=round(ev, 4) if ev is not None else None,
        share_source=share_source,
        valuation_model="legacy_heuristic",
    )


def default_base_picks(views: list[PoolMatchView]) -> dict[int, str]:
    """基础票缺省：各场最高概率向（无概率的场跳过）。"""
    picks: dict[int, str] = {}
    for view in views:
        prob_sel = max(
            (s for s in view.selections if s.prob is not None),
            key=lambda s: s.prob or 0,
            default=None,
        )
        if prob_sel is not None:
            picks[view.match_seq] = prob_sel.code
    return picks


def default_pick9_base_picks(views: list[PoolMatchView]) -> dict[int, str]:
    """任9 基础票缺省：按各场最高概率降序取前 9 场（与 target_plan 同口径）。"""
    base = default_base_picks(views)
    if len(base) < PICK9_COUNT:
        return {}
    top9 = sorted(
        base,
        key=lambda seq: (
            -max(s.prob or 0 for v in views if v.match_seq == seq for s in v.selections)
        ),
    )[:PICK9_COUNT]
    return {seq: base[seq] for seq in top9}


def cold_candidates(
    views: list[PoolMatchView], base_picks: dict[int, str]
) -> list[tuple[float, int, str, str]]:
    """
    冷替换候选（gain, seq, from, to），整票 EV 增益降序；与 ticket_view 整票口径一致。

    候选 gain = 对基础票做该单处替换后的整票 EV 增益
    = POOL_RETURN_RATE × ∏p/∏s × (r_to/r_from − 1)，r = p/s（其余腿不动）；
    增益 > 0 ⟺ r_to > r_from——单腿自身 EV≤0 的弱优势选项可凭整票
    连乘入选（票 06，E-22 修正：旧「候选自身单腿 EV>0 且高于被替换向」口径下
    乘积票型候选恒为空集）。任一基础腿缺概率/份额 → 整票增益不可证 → 无候选
    （诚实降级，不退回单腿口径排序）。
    """
    by_seq = {v.match_seq: v for v in views}
    base_legs: dict[int, tuple[float, float]] = {}
    for seq, from_code in base_picks.items():
        sel = next((s for s in by_seq[seq].selections if s.code == from_code), None)
        if sel is None or sel.prob is None or sel.share is None or sel.share <= 0:
            return []
        base_legs[seq] = (sel.prob, sel.share)
    prob_prod = math.prod(prob for prob, _ in base_legs.values())
    share_prod = math.prod(share for _, share in base_legs.values())
    candidates: list[tuple[float, int, str, str]] = []
    for seq, from_code in base_picks.items():
        from_prob, from_share = base_legs[seq]
        from_ratio = from_prob / from_share
        for sel in by_seq[seq].selections:
            if (
                sel.code == from_code
                or sel.share is None
                or sel.share <= 0
                or sel.share >= COLD_SHARE_MAX
                or sel.prob is None
            ):
                continue
            ratio_gain = sel.prob / sel.share - from_ratio
            if ratio_gain <= 0:
                continue
            gain = POOL_RETURN_RATE * prob_prod / share_prod * ratio_gain / from_ratio
            candidates.append((round(gain, 6), seq, from_code, sel.code))
    candidates.sort(reverse=True)
    return candidates


def cold_variants(
    views: list[PoolMatchView],
    base_picks: dict[int, str],
    coldness: int,
    *,
    game: PoolGameCode | None = None,
    pool_params: PoolActuarialParams | None = None,
    multiple: int = 1,
    existing_group_gross: float = 0.0,
) -> tuple[ColdTicketView, list[ColdTicketView]]:
    """贪心：全局按整票 EV 增益降序候选，各场至多一处替换，输出冷度 1..N 变体。"""
    base = ticket_view(
        base_picks,
        views,
        game=game,
        pool_params=pool_params,
        multiple=multiple,
        existing_group_gross=existing_group_gross,
    )
    candidates = cold_candidates(views, base_picks)
    variants: list[ColdTicketView] = []
    taken: dict[int, tuple[str, str, float]] = {}
    for ev_gain, seq, from_code, to_code in candidates:
        if len(taken) >= coldness:
            break
        if seq in taken:
            continue
        taken[seq] = (from_code, to_code, ev_gain)
        picks = dict(base_picks)
        swaps: list[ColdSwapView] = []
        for swap_seq, (swap_from, swap_to, swap_gain) in taken.items():
            picks[swap_seq] = swap_to
            swaps.append(
                ColdSwapView(
                    match_seq=swap_seq,
                    from_code=swap_from,
                    to_code=swap_to,
                    ev_gain=round(swap_gain, 4),
                )
            )
        variants.append(
            ticket_view(
                picks,
                views,
                swaps,
                game=game,
                pool_params=pool_params,
                multiple=multiple,
                existing_group_gross=existing_group_gross,
            )
        )
    return base, variants


def _solve_units_with_self_dilution(
    picks: dict[int, str],
    views: list[PoolMatchView],
    *,
    game: PoolGameCode,
    target_amount: float,
    pool_params: PoolActuarialParams,
    existing_group_gross: float = 0.0,
) -> tuple[float | None, int, bool]:
    """考虑自稀释与单注 ¥5M 封顶求解命中时达到目标净额的最少注数。"""
    by_seq = {v.match_seq: v for v in views}
    _, shares, _ = _extract_match_dists(views, sorted(picks))
    del by_seq
    funds = _pool_funds(game, pool_params)
    m_total = pool_params.sales_amount / STAKE_PER_UNIT
    seqs = sorted(picks)
    s1 = math.prod(shares[s][picks[s]] for s in seqs)
    lam_1 = m_total * s1
    unit_1 = expected_diluted_tier_payout(
        lam_1,
        1,
        funds[0],
        pool_params.base_cap,
        fund_bonus=funds[1],
        cap_bonus=pool_params.bonus_1_cap,
        overdispersion_alpha=pool_params.overdispersion_alpha,
        existing_group_gross=existing_group_gross,
        apply_tax=True,
    )
    if unit_1 <= 0.0:
        return None, 0, False
    if unit_1 >= target_amount:
        return unit_1, 1, True

    # Solve m: E[after_tax(m * unit_payout(m))] >= target_amount via binary search
    def _payout_at(m: int) -> float:
        return expected_diluted_tier_payout(
            lam_1,
            m,
            funds[0],
            pool_params.base_cap,
            fund_bonus=funds[1],
            cap_bonus=pool_params.bonus_1_cap,
            overdispersion_alpha=pool_params.overdispersion_alpha,
            existing_group_gross=existing_group_gross,
            apply_tax=True,
        )

    hi = max(2, math.ceil(target_amount / unit_1))
    cap_hi = 100_000
    while hi < cap_hi and _payout_at(hi) < target_amount:
        hi = min(cap_hi, hi * 2)
    if _payout_at(hi) < target_amount:
        return unit_1, hi, False
    lo = 1
    while lo < hi:
        mid = (lo + hi) // 2
        if _payout_at(mid) >= target_amount:
            hi = mid
        else:
            lo = mid + 1
    return unit_1, lo, False


def target_plan(
    views: list[PoolMatchView],
    *,
    target_amount: float,
    risk: Literal["steady", "balanced", "bold"],
    pool_params: PoolActuarialParams | None = None,
    existing_group_gross: float = 0.0,
) -> tuple[ColdTicketView, float | None, int, bool, str]:
    """
    目标金额反推（任9 贪心 + 冷替换抬派彩）：返回票面/每注派彩/注数/达标/说明。

    传入 ``pool_params`` 时计入滚存、加奖、泊松稀释、自稀释、¥5M 封顶与 20% 扣税。

    Raises:
            ValueError: 期次可用概率场次数不足任9。

    """
    base_picks = default_base_picks(views)
    if len(base_picks) < PICK9_COUNT:
        raise ValueError("期次可用概率场次数不足任9")

    if risk == "steady":
        picks, swaps = dict(base_picks), []
        effective_game: PoolGameCode = "ttt14" if len(picks) == 14 else "pick9"  # noqa: PLR2004
        note = "稳档：14 场全稳票，不做冷替换（派彩不足目标时如实告知）。"
    else:
        effective_game = "pick9"
        # 任9：按各场最高概率排序取前 9（log 概率和最大化的贪心近似）
        top9 = sorted(
            base_picks,
            key=lambda seq: (
                -max(
                    s.prob or 0
                    for v in views
                    if v.match_seq == seq
                    for s in v.selections
                )
            ),
        )[:PICK9_COUNT]
        picks = {seq: base_picks[seq] for seq in top9}
        max_swaps = 1 if risk == "balanced" else 3
        swaps: list[ColdSwapView] = []
        candidates = cold_candidates(views, base_picks)
        for ev_gain, seq, from_code, to_code in candidates:
            if len(swaps) >= max_swaps or seq not in picks:
                if len(swaps) >= max_swaps:
                    break
                continue
            picks[seq] = to_code
            swaps.append(
                ColdSwapView(
                    match_seq=seq,
                    from_code=from_code,
                    to_code=to_code,
                    ev_gain=round(ev_gain, 4),
                )
            )
        note = (
            f"{'中' if risk == 'balanced' else '搏'}档：任9 贪心选场"
            + (f" + {len(swaps)} 处冷替换抬派彩" if swaps else "（无整票增益冷门可换）")
            + "。"
        )

    ticket = ticket_view(
        picks,
        views,
        swaps,
        game=effective_game,
        pool_params=pool_params,
        existing_group_gross=existing_group_gross,
    )
    if pool_params is not None and ticket.actuarial is not None:
        per_unit, units, reached = _solve_units_with_self_dilution(
            picks,
            views,
            game=effective_game,
            target_amount=target_amount,
            pool_params=pool_params,
            existing_group_gross=existing_group_gross,
        )
        note += "精算口径已纳入滚存加奖、泊松分奖与自稀释、¥5M 封顶及 20% 偶然所得税。"
    else:
        per_unit = (
            ticket.est_odds * STAKE_PER_UNIT if ticket.est_odds is not None else None
        )
        units = math.ceil(target_amount / per_unit) if per_unit else 0
        reached = per_unit is not None and per_unit >= target_amount
    if per_unit is None:
        note += "所选场次有缺份额/概率数据，估计派彩不可得——注数建议为 0（诚实降级）。"
    elif not reached:
        note += (
            f"单注估计派彩 ¥{per_unit:,.0f} 未达目标——"
            f"注数补金额（{units} 注），赔率本身不够。"
        )
    return ticket, per_unit, units, reached, note
