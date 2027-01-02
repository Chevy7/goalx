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
import time
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, model_validator

from goalx_backend.betting import decision
from goalx_backend.betting.store import PICK9_LEGS
from goalx_backend.betting.tax import (
    INCIDENTAL_TAX_RATE,
    TAX_FREE_THRESHOLD,
    tax_on_prize,
)
from goalx_backend.data import decision_supply, fixtures, kernel_reads, pool
from goalx_backend.data.pit import utc_time
from goalx_backend.data.pool import (
    COLD_SHARE_MAX,
    DIAGNOSTIC_PROXY_SHARE,
    MEASURED_SHARE_SOURCE,
    POOL_RETURN_RATE,
    PROXY_SHARE_UNCERTAINTY,
    STRUCTURAL_P1_SHARE_SOURCE,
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
ShareSourceTag = Literal["measured", "structural_p1", "diagnostic_proxy_share", "none"]
AntiDrawVerdict = Literal["anti_draw_split_30", "anti_draw_shield", "neutral"]
ValuationModelTag = Literal["actuarial", "legacy_heuristic"]
EstimationMethodTag = Literal["exact", "importance_sampling"]

NEGATIVE_EV_WARNING = "本期税后负期望（仅限探针/观望）"
ANTI_DRAW_MAX_PD = 0.26
ANTI_DRAW_MIN_OVERBUY = 0.04
ANTI_DRAW_MAX_RD = 0.85
SHIELD_MAX_TOTAL_GOALS = 2.15
SHIELD_MIN_PD_NO_TAU = 0.31
SHIELD_MIN_RD = 1.05
GHOST_MIN_SELECTION_PROB = 0.78
GHOST_MIN_FAV_SHARE = 0.75
GHOST_MAX_VALUE_RATIO = 0.88
_PAIR_COUNT = 2
_MAX_PAIR_PRODUCT_POINTS = 1_600
_MAX_OVERLAP_FRONTIER = 2_000
_INT_TOL = 1e-9
_PICK9_SUBSETS_INDICES: tuple[tuple[int, ...], ...] = tuple(
    itertools.combinations(range(14), PICK9_COUNT)
)
_PICK9_SUBSETS_ARRAY: np.ndarray = np.array(_PICK9_SUBSETS_INDICES, dtype=np.int32)
_HAD_TO_DIGIT: dict[str, str] = {"h": "3", "d": "1", "a": "0"}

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
        detail = fixtures.fixture_detail(conn, fid)
        league = (
            str(detail["competition_name"] or "") if detail is not None else ""
        ) or row.league
        k = solve_pricing_kernel(
            decision.build_market_bundle(
                str(fid),
                inputs[fid],
                decision_clock=at,
                kickoff_utc=kickoff,
                league=league,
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
    has_structural_p1 = False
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
            elif sel.share_source == STRUCTURAL_P1_SHARE_SOURCE:
                has_structural_p1 = True
            elif sel.share_source == MEASURED_SHARE_SOURCE:
                has_measured = True
        if set(p_map) != set(_WDL_CODES):
            raise ValueError(f"场次 {seq} 缺少完整胜平负三向分布")
        probs[seq] = p_map
        shares[seq] = s_map
    source_tag: ShareSourceTag = (
        "diagnostic_proxy_share"
        if has_proxy
        else "structural_p1"
        if has_structural_p1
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
    has_structural_p1 = False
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
        elif sel.share_source == STRUCTURAL_P1_SHARE_SOURCE:
            has_structural_p1 = True
        elif sel.share_source == MEASURED_SHARE_SOURCE:
            has_measured = True
    if has_proxy:
        return "diagnostic_proxy_share"
    if has_structural_p1:
        return "structural_p1"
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


# ==============================================================================
# Ticket 07 / Ex-E7: Quantified Anti-Draw "30", pick9 2,002 Anti-Crowding
# Scorer, Joint Wheel Actuarial Evaluator & After-Tax Log-Utility Wheel Optimizer
# ==============================================================================


class MatchTacticalAnnotation(BaseModel):
    """单场彩池量化博弈标注（排平 30 / 反排平护盾 / 虚热豪门鬼场）。"""

    match_seq: int
    verdict: AntiDrawVerdict
    recommended_double_codes: tuple[str, ...] | None = None
    recommended_digit_code: str | None = None
    p_h: float
    p_d: float
    p_a: float
    s_h: float
    s_d: float
    s_a: float
    r_h: float
    r_d: float
    r_a: float
    draw_overbuy_pp: float
    expected_total_goals: float | None = None
    is_ghost_favorite: bool = False
    selection_prob: float | None = None
    reason: str


class Pick9CandidateSummary(BaseModel):
    """任九 2,002 子集评分前列骨架摘要。"""

    match_seqs: list[int]
    picks: dict[str, str]
    hit_prob: float
    value_ratio: float
    crowding_score: float


class Pick9OffensiveSkeleton(BaseModel):
    """可选单场反杀虚热豪门冷门进攻骨架（仅在 r_cold > 1.25 时输出）。"""

    upset_match_seq: int
    upset_code: str
    upset_value_ratio: float
    match_seqs: list[int]
    picks: dict[str, str]
    hit_prob: float
    value_ratio: float


class Pick9SubsetSkeletonView(BaseModel):
    """任选九 C(14, 9) = 2,002 反拥挤穷举评分结果。"""

    evaluated_subsets: int
    elapsed_ms: float
    ghost_favorite_seqs: list[int]
    steady_match_seqs: list[int]
    steady_picks: dict[str, str]
    steady_hit_prob: float
    steady_value_ratio: float
    steady_crowding_score: float
    top_candidates: list[Pick9CandidateSummary]
    offensive_skeleton: Pick9OffensiveSkeleton | None = None


class WheelTicketView(BaseModel):
    """缩水旋转票包内的单张票面摘要。"""

    picks: dict[str, str]
    multiple: int = 1
    stake: float
    hit_prob: float
    expected_unit_pre_tax_payout: float


class WheelJointEvaluation(BaseModel):
    """整组票包在同 (game, period_no) 计税组联合计税下的精确精算结果。"""

    game: PoolGameCode
    total_units: int
    total_stake: float
    expected_pre_tax_return: float
    expected_tax_withheld: float
    expected_after_tax_return: float
    roi: float
    expected_log_utility: float
    bankroll_reference: float
    estimation_method: EstimationMethodTag = "exact"


class ActuarialWheelPlanView(BaseModel):
    """税后负二项对数效用缩水票包优化方案。"""

    game: PoolGameCode
    budget_yuan: float
    total_units: int
    total_stake: float
    min_hamming_constraint: int
    min_pairwise_hamming: int
    hotpot_min_pre_tax_multiple: float
    hotpot_filtered_count: int
    tickets: list[WheelTicketView]
    expected_pre_tax_return: float
    expected_tax_withheld: float
    expected_after_tax_return: float
    roi: float
    expected_log_utility: float
    baseline_compound_log_utility: float
    baseline_compound_after_tax_return: float
    baseline_compound_stake: float
    log_utility_gain_vs_compound: float
    positive_ev: bool
    advisory_only_warning: str | None = None
    share_source: ShareSourceTag = "none"
    estimation_method: EstimationMethodTag = "exact"
    skeleton_match_seqs: list[int]


def _validate_three_way_map(raw: Mapping[str, float], label: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for code in _WDL_CODES:
        if code not in raw:
            raise ValueError(f"{label} 缺少选项 {code}")
        val = float(raw[code])
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"{label}[{code}] 必须为非负有限数")
        out[code] = val
    return out


def classify_anti_draw_split(
    probs: Mapping[str, float],
    shares: Mapping[str, float],
    *,
    match_seq: int = 0,
    expected_total_goals: float | None = None,
    selection_prob: float | None = None,
) -> MatchTacticalAnnotation:
    """
    量化“排平走两头（30）”与“反排平护盾”判据（零伪科学过滤）。

    - 触发 ``anti_draw_split_30``（双选 ``("h", "a")``，代码 ``"30"``）：
      ``p_d <= 0.26``、``s_d - p_d >= 0.04``、``r_d < 0.85`` 且两头均高于 ``r_d``。
    - 触发 ``anti_draw_shield``（保留 ``"d"``）：
      ``expected_total_goals <= 2.15 and r_d >= 1.05``
      或 ``expected_total_goals is None and p_d >= 0.31 and r_d >= 1.05``。
    - 虚热鬼场标记：
      ``((selection_prob >= 0.78) or (s_fav >= 0.75)) and (p_fav / s_fav < 0.88)``。
    """
    p = _validate_three_way_map(probs, "probs")
    s = _validate_three_way_map(shares, "shares")
    r_h = p["h"] / max(s["h"], 1e-6)
    r_d = p["d"] / max(s["d"], 1e-6)
    r_a = p["a"] / max(s["a"], 1e-6)
    draw_overbuy = s["d"] - p["d"]

    fav_code = max(("h", "a"), key=lambda c: (s[c], p[c]))
    p_fav = p[fav_code]
    s_fav = s[fav_code]
    r_fav = p_fav / max(s_fav, 1e-6)
    is_ghost = (
        (selection_prob is not None and selection_prob >= GHOST_MIN_SELECTION_PROB)
        or s_fav >= GHOST_MIN_FAV_SHARE
    ) and r_fav < GHOST_MAX_VALUE_RATIO

    if (
        p["d"] <= ANTI_DRAW_MAX_PD
        and draw_overbuy >= ANTI_DRAW_MIN_OVERBUY
        and r_d < ANTI_DRAW_MAX_RD
        and min(r_h, r_a) > r_d
    ):
        verdict: AntiDrawVerdict = "anti_draw_split_30"
        double_codes: tuple[str, ...] | None = ("h", "a")
        digit_code: str | None = "30"
        reason = (
            f"开放低平局(p_d={p['d']:.2%})且散户防平超买"
            f"(+{draw_overbuy * 100:.1f}pp, r_d={r_d:.2f})，两头价值更高，建议排平 30"
        )
    elif (
        expected_total_goals is not None
        and expected_total_goals <= SHIELD_MAX_TOTAL_GOALS
        and r_d >= SHIELD_MIN_RD
    ) or (
        expected_total_goals is None
        and p["d"] >= SHIELD_MIN_PD_NO_TAU
        and r_d >= SHIELD_MIN_RD
    ):
        verdict = "anti_draw_shield"
        if r_h >= r_a:
            double_codes = ("h", "d")
            digit_code = "31"
        else:
            double_codes = ("d", "a")
            digit_code = "10"
        tau_note = (
            f"低进球闷战(τ={expected_total_goals:.2f})"
            if expected_total_goals is not None
            else f"高平局局(p_d={p['d']:.2%})"
        )
        reason = f"{tau_note}且平局价值比占优(r_d={r_d:.2f})，启用反排平护盾保留平局"
    else:
        verdict = "neutral"
        double_codes = None
        digit_code = None
        reason = "未触发排平 30 或反排平护盾阈值"

    if is_ghost:
        reason += f"；虚热鬼场({fav_code}: p={p_fav:.0%}/s={s_fav:.0%}, r={r_fav:.2f})"

    return MatchTacticalAnnotation(
        match_seq=match_seq,
        verdict=verdict,
        recommended_double_codes=double_codes,
        recommended_digit_code=digit_code,
        p_h=round(p["h"], 6),
        p_d=round(p["d"], 6),
        p_a=round(p["a"], 6),
        s_h=round(s["h"], 6),
        s_d=round(s["d"], 6),
        s_a=round(s["a"], 6),
        r_h=round(r_h, 6),
        r_d=round(r_d, 6),
        r_a=round(r_a, 6),
        draw_overbuy_pp=round(draw_overbuy, 6),
        expected_total_goals=(
            round(expected_total_goals, 4) if expected_total_goals is not None else None
        ),
        is_ghost_favorite=is_ghost,
        selection_prob=(
            round(selection_prob, 6) if selection_prob is not None else None
        ),
        reason=reason,
    )


def annotate_pool_matches(
    views: list[PoolMatchView],
    *,
    expected_total_goals_by_seq: Mapping[int, float] | None = None,
    selection_probs: Mapping[int, float] | None = None,
) -> list[MatchTacticalAnnotation]:
    """批量计算期次内各场排平 30 / 反排平护盾 / 虚热鬼场标注（缺概率或份额则跳过）。"""
    out: list[MatchTacticalAnnotation] = []
    for view in sorted(views, key=lambda v: v.match_seq):
        p_map: dict[str, float] = {}
        s_map: dict[str, float] = {}
        for sel in view.selections:
            if (
                sel.code in _WDL_CODES
                and sel.prob is not None
                and sel.share is not None
            ):
                p_map[sel.code] = float(sel.prob)
                s_map[sel.code] = float(sel.share)
        if set(p_map) != set(_WDL_CODES):
            continue
        tau = (
            expected_total_goals_by_seq.get(view.match_seq)
            if expected_total_goals_by_seq is not None
            else None
        )
        sel_p = (
            selection_probs.get(view.match_seq) if selection_probs is not None else None
        )
        out.append(
            classify_anti_draw_split(
                p_map,
                s_map,
                match_seq=view.match_seq,
                expected_total_goals=tau,
                selection_prob=sel_p,
            )
        )
    return out


def _default_pick9_entry_probs(s_favs: np.ndarray) -> np.ndarray:
    """Derive smooth monotone pick9 entry proxy summing to 9 when P1 π is absent."""
    logits = 2.5 * s_favs
    lo, hi = -20.0, 20.0
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        vals = 1.0 / (1.0 + np.exp(-np.clip(logits + mid, -30.0, 30.0)))
        if float(vals.sum()) < float(PICK9_COUNT):
            lo = mid
        else:
            hi = mid
    mid = 0.5 * (lo + hi)
    return 1.0 / (1.0 + np.exp(-np.clip(logits + mid, -30.0, 30.0)))


def rank_pick9_subsets_2002(  # noqa: C901, PLR0912, PLR0915
    views: list[PoolMatchView],
    *,
    selection_probs: Mapping[int, float] | Sequence[float] | None = None,
    crowding_weight: float = 1.0,
    hit_prob_weight: float = 0.35,
    top_k: int = 5,
    upset_min_value_ratio: float = 1.25,
) -> Pick9SubsetSkeletonView:
    """
    向量化遍历全部 C(14, 9) = 2,002 种任九选场骨架（numpy 毫秒级完成）。

    自动识别并规避 ``(π_select >= 0.78 or s_fav >= 0.75) and p_fav/s_fav < 0.88``
    的虚热豪门鬼场，并在存在 ``r_cold > upset_min_value_ratio`` 的冷门反杀边际时
    输出可选单场进攻骨架。
    """
    t0 = time.perf_counter()
    ordered = sorted(views, key=lambda v: v.match_seq)
    if len(ordered) != 14:  # noqa: PLR2004
        raise ValueError(f"pick9 2,002 穷举需要 14 场，收到 {len(ordered)}")

    seqs = [v.match_seq for v in ordered]
    probs_list: list[dict[str, float]] = []
    shares_list: list[dict[str, float]] = []
    for view in ordered:
        p_map: dict[str, float] = {}
        s_map: dict[str, float] = {}
        for sel in view.selections:
            if sel.code in _WDL_CODES:
                if sel.prob is None or sel.share is None or sel.share <= 0.0:
                    raise ValueError(
                        f"场次 {view.match_seq} 选项 {sel.code} 缺少有效概率或份额"
                    )
                p_map[sel.code] = float(sel.prob)
                s_map[sel.code] = float(sel.share)
        if set(p_map) != set(_WDL_CODES):
            raise ValueError(f"场次 {view.match_seq} 缺少完整三向分布")
        probs_list.append(p_map)
        shares_list.append(s_map)

    s_fav_arr = np.empty(14, dtype=np.float64)
    p_fav_arr = np.empty(14, dtype=np.float64)
    best_codes: list[str] = []
    p_best_arr = np.empty(14, dtype=np.float64)
    s_best_arr = np.empty(14, dtype=np.float64)
    fav_codes: list[str] = []
    for i in range(14):
        p_map = probs_list[i]
        s_map = shares_list[i]
        fav_code = max(("h", "a"), key=lambda c: (s_map[c], p_map[c]))
        fav_codes.append(fav_code)
        p_fav_arr[i] = p_map[fav_code]
        s_fav_arr[i] = max(s_map[fav_code], 1e-6)
        best_code = max(_WDL_CODES, key=lambda c: p_map[c])
        best_codes.append(best_code)
        p_best_arr[i] = max(p_map[best_code], 1e-6)
        s_best_arr[i] = max(s_map[best_code], 1e-6)

    if selection_probs is None:
        pi_arr = _default_pick9_entry_probs(s_fav_arr)
    elif isinstance(selection_probs, Mapping):
        pi_arr = np.array(
            [max(float(selection_probs.get(seq, 9.0 / 14.0)), 1e-6) for seq in seqs],
            dtype=np.float64,
        )
    else:
        if len(selection_probs) != 14:  # noqa: PLR2004
            raise ValueError("selection_probs 序列长度必须为 14")
        pi_arr = np.array(
            [max(float(val), 1e-6) for val in selection_probs], dtype=np.float64
        )

    r_fav_arr = p_fav_arr / s_fav_arr
    ghost_mask = (
        (pi_arr >= GHOST_MIN_SELECTION_PROB) | (s_fav_arr >= GHOST_MIN_FAV_SHARE)
    ) & (r_fav_arr < GHOST_MAX_VALUE_RATIO)
    ghost_indices = [int(i) for i in np.flatnonzero(ghost_mask)]
    ghost_seqs = [seqs[i] for i in ghost_indices]

    log_p = np.log(p_best_arr)
    log_r = np.log(p_best_arr / s_best_arr)
    log_pi = np.log(pi_arr)
    per_match_score = log_r - crowding_weight * log_pi + hit_prob_weight * log_p

    # Vectorized scoring of all C(14, 9) = 2,002 subsets
    sub_idx = _PICK9_SUBSETS_ARRAY
    sub_scores = per_match_score[sub_idx].sum(axis=1)
    sub_log_p = log_p[sub_idx].sum(axis=1)
    sub_log_r = log_r[sub_idx].sum(axis=1)

    has_enough_non_ghost = (14 - len(ghost_indices)) >= PICK9_COUNT
    if ghost_indices and has_enough_non_ghost:
        contains_ghost = np.any(ghost_mask[sub_idx], axis=1)
        eligible_scores = np.where(contains_ghost, -np.inf, sub_scores)
    else:
        eligible_scores = sub_scores

    rank_order = np.argsort(-eligible_scores)

    top_candidates: list[Pick9CandidateSummary] = []
    for row_idx in rank_order[: max(1, top_k)]:
        ri = int(row_idx)
        if not math.isfinite(float(eligible_scores[ri])):
            break
        idxs = _PICK9_SUBSETS_INDICES[ri]
        m_seqs = [seqs[i] for i in idxs]
        picks = {str(seqs[i]): best_codes[i] for i in idxs}
        top_candidates.append(
            Pick9CandidateSummary(
                match_seqs=m_seqs,
                picks=picks,
                hit_prob=round(float(math.exp(sub_log_p[ri])), 8),
                value_ratio=round(float(math.exp(sub_log_r[ri])), 6),
                crowding_score=round(float(sub_scores[ri]), 6),
            )
        )

    best_summary = top_candidates[0]

    # Optional single_upset_offensive skeleton targeting overcrowded giant's cold side
    offensive: Pick9OffensiveSkeleton | None = None
    best_upset: tuple[float, int, str] | None = None
    for gi in ghost_indices:
        p_map = probs_list[gi]
        s_map = shares_list[gi]
        fav_code = fav_codes[gi]
        for c in _WDL_CODES:
            if c == fav_code:
                continue
            r_c = p_map[c] / max(s_map[c], 1e-6)
            if r_c > upset_min_value_ratio and (
                best_upset is None or r_c > best_upset[0]
            ):
                best_upset = (r_c, gi, c)

    if best_upset is not None:
        r_cold, gi, upset_code = best_upset
        # Combine the upset slot with the 8 highest-scoring non-ghost support matches
        support_pool = [i for i in range(14) if i != gi and not ghost_mask[i]]
        if len(support_pool) < PICK9_COUNT - 1:
            support_pool = [i for i in range(14) if i != gi]
        support_sorted = sorted(
            support_pool, key=lambda idx: float(per_match_score[idx]), reverse=True
        )[: PICK9_COUNT - 1]
        off_indices = sorted([gi, *support_sorted])
        off_picks = {
            str(seqs[i]): (upset_code if i == gi else best_codes[i])
            for i in off_indices
        }
        off_hit = math.prod(
            probs_list[i][upset_code if i == gi else best_codes[i]] for i in off_indices
        )
        off_vr = math.prod(
            probs_list[i][upset_code if i == gi else best_codes[i]]
            / max(shares_list[i][upset_code if i == gi else best_codes[i]], 1e-6)
            for i in off_indices
        )
        offensive = Pick9OffensiveSkeleton(
            upset_match_seq=seqs[gi],
            upset_code=upset_code,
            upset_value_ratio=round(r_cold, 6),
            match_seqs=[seqs[i] for i in off_indices],
            picks=off_picks,
            hit_prob=round(off_hit, 8),
            value_ratio=round(off_vr, 6),
        )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return Pick9SubsetSkeletonView(
        evaluated_subsets=len(_PICK9_SUBSETS_INDICES),
        elapsed_ms=round(elapsed_ms, 4),
        ghost_favorite_seqs=ghost_seqs,
        steady_match_seqs=best_summary.match_seqs,
        steady_picks=best_summary.picks,
        steady_hit_prob=best_summary.hit_prob,
        steady_value_ratio=best_summary.value_ratio,
        steady_crowding_score=best_summary.crowding_score,
        top_candidates=top_candidates,
        offensive_skeleton=offensive,
    )


def _log_utility(
    net_after_tax: float, total_stake: float, bankroll_ref: float
) -> float:
    ratio = 1.0 + (net_after_tax - total_stake) / bankroll_ref
    return math.log(max(ratio, 1e-12))


def _condense_dist_points(
    pts: Sequence[tuple[float, float]],
    *,
    max_bins: int = 32,
) -> list[tuple[float, float]]:
    """
    Mass-preserving condensation of a discrete ``(weight, gross)`` distribution.

    Spikes with mass ``>= 1 / max_bins`` stay intact at their exact payout value
    so tax-cliff mass is never dropped or smeared; remaining mass is grouped into
    contiguous payout-ordered bins preserving exact total mass and ``E[G]``.
    """
    total_w = sum(w for w, _ in pts if w > 0.0)
    if total_w <= 0.0:
        return []
    if len(pts) <= max_bins:
        return [(w / total_w, g) for w, g in pts if w > 0.0]

    ordered = sorted(((w / total_w, g) for w, g in pts if w > 0.0), key=lambda x: x[1])
    spike_thresh = 1.0 / float(max_bins)
    spikes: list[tuple[float, float]] = []
    tail: list[tuple[float, float]] = []
    for w, g in ordered:
        if w >= spike_thresh:
            spikes.append((w, g))
        else:
            tail.append((w, g))
    if not tail:
        return spikes
    tail_mass = sum(w for w, _ in tail)
    rem_bins = max(4, max_bins - len(spikes))
    bin_cap = tail_mass / float(rem_bins)
    bins: list[tuple[float, float]] = []
    acc_w = 0.0
    acc_wg = 0.0
    for w, g in tail:
        if acc_w > 0.0 and acc_w + w > bin_cap and len(bins) < rem_bins - 1:
            bins.append((acc_w, acc_wg / acc_w))
            acc_w = 0.0
            acc_wg = 0.0
        acc_w += w
        acc_wg += w * g
    if acc_w > 0.0:
        bins.append((acc_w, acc_wg / acc_w))
    combined = sorted([*spikes, *bins], key=lambda x: x[1])
    norm = sum(w for w, _ in combined)
    return [(w / norm, g) for w, g in combined]


def _integrate_points_with_log_u(  # noqa: C901, PLR0912, PLR0915
    pts_list: Sequence[list[tuple[float, float]]],
    existing_group_gross: float,
    total_stake: float,
    bankroll_ref: float,
    *,
    seed: int = 20261231,
) -> tuple[float, float, float, float]:
    """
    在多个同时命中票/奖级的离散毛奖分布点上合并计税与对数效用。

    返回 ``(E[gross_total], E[tax_inc], E[net_inc], E[log_utility])``；
    严禁按每张票独立免税——所有毛奖金必须先相加，再一次套用 ``> ¥10,000`` 20% 税。
    """
    k = len(pts_list)
    if k == 0:
        return 0.0, 0.0, 0.0, _log_utility(0.0, total_stake, bankroll_ref)
    if k == 1:
        e_pre = 0.0
        e_tax = 0.0
        e_net = 0.0
        e_lu = 0.0
        for w, g in pts_list[0]:
            t_inc, n_inc = _tax_incremental(g, existing_group_gross)
            e_pre += w * g
            e_tax += w * t_inc
            e_net += w * n_inc
            e_lu += w * _log_utility(n_inc, total_stake, bankroll_ref)
        return e_pre, e_tax, e_net, e_lu
    if k == _PAIR_COUNT:
        pts_a, pts_b = pts_list[0], pts_list[1]
        if len(pts_a) * len(pts_b) > _MAX_PAIR_PRODUCT_POINTS:
            pts_a = _condense_dist_points(pts_a, max_bins=32)
            pts_b = _condense_dist_points(pts_b, max_bins=32)
        e_pre = 0.0
        e_tax = 0.0
        e_net = 0.0
        e_lu = 0.0
        for wa, ga in pts_a:
            for wb, gb in pts_b:
                w = wa * wb
                g_sum = ga + gb
                t_inc, n_inc = _tax_incremental(g_sum, existing_group_gross)
                e_pre += w * g_sum
                e_tax += w * t_inc
                e_net += w * n_inc
                e_lu += w * _log_utility(n_inc, total_stake, bankroll_ref)
        return e_pre, e_tax, e_net, e_lu

    # >= 3 simultaneously winning entries: exact discrete convolution when small,
    # otherwise deterministic seeded independent Monte Carlo convolution (unbiased
    # variance & > ¥10,000 tax cliff expectation, never comonotonic pairing).
    prod_size = math.prod(len(p) for p in pts_list)
    if prod_size <= _MAX_PAIR_PRODUCT_POINTS:
        acc_dist: list[tuple[float, float]] = [(1.0, 0.0)]
        for pts in pts_list:
            next_map: dict[float, float] = {}
            for wa, ga in acc_dist:
                for wb, gb in pts:
                    g_sum = round(ga + gb, 6)
                    next_map[g_sum] = next_map.get(g_sum, 0.0) + wa * wb
            acc_dist = [(w, g) for g, w in next_map.items() if w > 0.0]
        return _integrate_points_with_log_u(
            [acc_dist], existing_group_gross, total_stake, bankroll_ref, seed=seed
        )

    cdfs: list[tuple[list[float], list[float]]] = []
    for pts in pts_list:
        sorted_p = sorted(pts, key=lambda x: x[1])
        total_w = sum(w for w, _ in sorted_p)
        cdf: list[float] = []
        vals: list[float] = []
        acc = 0.0
        for w, g in sorted_p:
            acc += w / total_w
            cdf.append(acc)
            vals.append(g)
        cdfs.append((cdf, vals))
    rng = random.Random(seed)  # noqa: S311 - 确定性独立蒙特卡洛卷积
    n_mc = 1_024
    w_mc = 1.0 / float(n_mc)
    e_pre = 0.0
    e_tax = 0.0
    e_net = 0.0
    e_lu = 0.0
    for _ in range(n_mc):
        g_sum = 0.0
        for cdf, vals in cdfs:
            idx = bisect_right(cdf, rng.random())
            if idx >= len(vals):
                idx = len(vals) - 1
            g_sum += vals[idx]
        t_inc, n_inc = _tax_incremental(g_sum, existing_group_gross)
        e_pre += w_mc * g_sum
        e_tax += w_mc * t_inc
        e_net += w_mc * n_inc
        e_lu += w_mc * _log_utility(n_inc, total_stake, bankroll_ref)
    return e_pre, e_tax, e_net, e_lu


def _ticket_hamming_distance(
    a: Mapping[int, str], b: Mapping[int, str], universe: Sequence[int]
) -> int:
    return sum(1 for seq in universe if a.get(seq) != b.get(seq))


def _min_pairwise_hamming(
    tickets: Sequence[Mapping[int, str]], universe: Sequence[int]
) -> int:
    n = len(tickets)
    if n < _PAIR_COUNT:
        return len(universe)
    best = len(universe)
    for i in range(n):
        for j in range(i + 1, n):
            d = _ticket_hamming_distance(tickets[i], tickets[j], universe)
            best = min(best, d)
    return best


def _eval_pick9_overlapping_wheel(  # noqa: C901, PLR0912, PLR0913, PLR0915
    tickets: Sequence[dict[int, str]],
    mults: Sequence[int],
    universe: list[int],
    probs: dict[int, dict[str, float]],
    shares: dict[int, dict[str, float]],
    funds: tuple[float, float, float, float],
    params: PoolActuarialParams,
    m_total: float,
    total_stake: float,
    bankroll_reference: float,
    existing_group_gross: float,
    seed: int,
) -> tuple[float, float, float, float, EstimationMethodTag]:
    """
    Branch-and-merge by surviving ticket bitmask over ``universe``.

    Every disjoint subset of simultaneously winning ``pick9`` tickets gets summed
    BEFORE applying the single ``> ¥10,000`` 20% tax cliff.
    """
    n_t = len(tickets)
    f1b, f1x, _, _ = funds
    # compat[s_idx][code] = bitmask of compatible tickets for match seq
    compat: list[dict[str, int]] = []
    for seq in universe:
        c_map: dict[str, int] = {}
        for code in _WDL_CODES:
            mask = 0
            for ti, t in enumerate(tickets):
                if seq not in t or t[seq] == code:
                    mask |= 1 << ti
            c_map[code] = mask
        compat.append(c_map)

    frontier: dict[int, float] = {(1 << n_t) - 1: 1.0}
    exceeded = False
    for s_idx, seq in enumerate(universe):
        next_frontier: dict[int, float] = {}
        c_map = compat[s_idx]
        p_map = probs[seq]
        for alive_mask, p_acc in frontier.items():
            for code in _WDL_CODES:
                p_c = p_map[code]
                if p_c <= 0.0:
                    continue
                nm = alive_mask & c_map[code]
                if nm == 0:
                    continue
                next_frontier[nm] = next_frontier.get(nm, 0.0) + p_acc * p_c
        if len(next_frontier) > _MAX_OVERLAP_FRONTIER:
            exceeded = True
            break
        frontier = next_frontier

    e_pre = 0.0
    e_tax = 0.0
    e_net = 0.0
    e_lu = 0.0
    hit_mass = 0.0
    pts_cache: dict[tuple[int, int], list[tuple[float, float]]] = {}

    def _pts_for_ticket(ti: int, n_self: int) -> list[tuple[float, float]]:
        key = (ti, n_self)
        if key not in pts_cache:
            t = tickets[ti]
            s1 = math.prod(shares[seq][code] for seq, code in t.items())
            pts_cache[key] = _negbin_dist_points(
                m_total * s1,
                n_self,
                f1b,
                params.base_cap,
                f1x,
                params.bonus_1_cap,
                params.overdispersion_alpha,
            )
        return pts_cache[key]

    if not exceeded:
        method: EstimationMethodTag = "exact"
        for win_mask, p_w in frontier.items():
            if win_mask == 0 or p_w <= 0.0:
                continue
            hit_mass += p_w
            pts_list = [
                _pts_for_ticket(ti, mults[ti])
                for ti in range(n_t)
                if (win_mask >> ti) & 1
            ]
            gp, tx, nt, lu = _integrate_points_with_log_u(
                pts_list,
                existing_group_gross,
                total_stake,
                bankroll_reference,
                seed=seed,
            )
            e_pre += p_w * gp
            e_tax += p_w * tx
            e_net += p_w * nt
            e_lu += p_w * lu
        if hit_mass < 1.0:
            e_lu += (1.0 - hit_mass) * _log_utility(
                0.0, total_stake, bankroll_reference
            )
        return e_pre, e_tax, e_net, e_lu, method

    # Deterministic MC fallback when winning-mask frontier exceeds 2,000
    method = "importance_sampling"
    rng = random.Random(seed)  # noqa: S311 - 确定性蒙特卡洛
    n_mc = 4_000
    w_mc = 1.0 / float(n_mc)
    for _ in range(n_mc):
        alive = (1 << n_t) - 1
        for s_idx, seq in enumerate(universe):
            c = _sample_code(rng, _WDL_CODES, probs[seq])
            alive &= compat[s_idx][c]
            if alive == 0:
                break
        if alive == 0:
            e_lu += w_mc * _log_utility(0.0, total_stake, bankroll_reference)
            continue
        pts_list = [
            _pts_for_ticket(ti, mults[ti]) for ti in range(n_t) if (alive >> ti) & 1
        ]
        gp, tx, nt, lu = _integrate_points_with_log_u(
            pts_list, existing_group_gross, total_stake, bankroll_reference
        )
        e_pre += w_mc * gp
        e_tax += w_mc * tx
        e_net += w_mc * nt
        e_lu += w_mc * lu
    return e_pre, e_tax, e_net, e_lu, method


def evaluate_wheel_joint_actuarial(  # noqa: C901, PLR0912, PLR0913, PLR0915
    tickets: Sequence[Mapping[int, str]],
    views: list[PoolMatchView],
    *,
    game: PoolGameCode,
    params: PoolActuarialParams,
    multiples: Sequence[int] | None = None,
    bankroll_reference: float = 10_000.0,
    existing_group_gross: float = 0.0,
    seed: int = 20261231,
) -> WheelJointEvaluation:
    """
    精确评估整组缩水票包合并计税后的收益与对数效用。

    在同 ``(game, period_no)`` ``计税组`` 下，任意结果状态 ``ω`` 中所有同时中奖票
    的毛奖金（含自稀释）先相加，再一次性套用 ``> ¥10,000`` 20% 偶然所得税。
    """
    if bankroll_reference <= 0.0 or not math.isfinite(bankroll_reference):
        raise ValueError("bankroll_reference 必须为正有限数")
    if not tickets:
        return WheelJointEvaluation(
            game=game,
            total_units=0,
            total_stake=0.0,
            expected_pre_tax_return=0.0,
            expected_tax_withheld=0.0,
            expected_after_tax_return=0.0,
            roi=0.0,
            expected_log_utility=0.0,
            bankroll_reference=bankroll_reference,
            estimation_method="exact",
        )
    mults = list(multiples) if multiples is not None else [1] * len(tickets)
    if len(mults) != len(tickets) or any(m < 1 for m in mults):
        raise ValueError("multiples 长度需与 tickets 一致且均为 >= 1 整数")

    norm_tickets: list[dict[int, str]] = []
    universe_set: set[int] = set()
    for t in tickets:
        nt = {int(k): str(v) for k, v in sorted(t.items())}
        if game == "ttt14" and len(nt) != 14:  # noqa: PLR2004
            raise ValueError(f"ttt14 票面需要 14 场，收到 {len(nt)}")
        if game == "pick9" and len(nt) != PICK9_COUNT:
            raise ValueError(f"pick9 票面需要 {PICK9_COUNT} 场，收到 {len(nt)}")
        norm_tickets.append(nt)
        universe_set.update(nt.keys())

    universe = sorted(universe_set)
    probs, shares, _ = _extract_match_dists(views, universe)
    funds = _pool_funds(game, params)
    f1b, f1x, f2b, f2x = funds
    m_total = params.sales_amount / STAKE_PER_UNIT
    total_units = sum(mults)
    total_stake = float(total_units) * STAKE_PER_UNIT

    if game == "pick9":
        skeletons = {frozenset(t.keys()) for t in norm_tickets}
        if len(skeletons) == 1:
            # Exact disjoint partition when all pick9 tickets share one skeleton
            grouped: dict[tuple[str, ...], int] = {}
            for t, m in zip(norm_tickets, mults, strict=True):
                key = tuple(t[s] for s in universe)
                grouped[key] = grouped.get(key, 0) + m
            e_pre = 0.0
            e_tax = 0.0
            e_net = 0.0
            e_lu = 0.0
            hit_mass = 0.0
            for combo, n_self_1 in grouped.items():
                p_w = math.prod(
                    probs[universe[i]][combo[i]] for i in range(PICK9_COUNT)
                )
                s1 = math.prod(
                    shares[universe[i]][combo[i]] for i in range(PICK9_COUNT)
                )
                t1_pts = _negbin_dist_points(
                    m_total * s1,
                    n_self_1,
                    f1b,
                    params.base_cap,
                    f1x,
                    params.bonus_1_cap,
                    params.overdispersion_alpha,
                )
                gp, tx, nt, lu = _integrate_points_with_log_u(
                    [t1_pts], existing_group_gross, total_stake, bankroll_reference
                )
                hit_mass += p_w
                e_pre += p_w * gp
                e_tax += p_w * tx
                e_net += p_w * nt
                e_lu += p_w * lu
            if hit_mass < 1.0:
                e_lu += (1.0 - hit_mass) * _log_utility(
                    0.0, total_stake, bankroll_reference
                )
            method: EstimationMethodTag = "exact"
        else:
            e_pre, e_tax, e_net, e_lu, method = _eval_pick9_overlapping_wheel(
                norm_tickets,
                mults,
                universe,
                probs,
                shares,
                funds,
                params,
                m_total,
                total_stake,
                bankroll_reference,
                existing_group_gross,
                seed,
            )
    else:
        # ttt14 exact joint aggregation across Tier 1 AND all 1-miss Tier 2 states
        # (including simultaneous T1+T2 and T2+T2 collisions across tickets in W).
        state_hits: dict[tuple[str, ...], list[int]] = {}
        for t, m in zip(norm_tickets, mults, strict=True):
            base_vec = tuple(t[s] for s in universe)
            entry = state_hits.get(base_vec)
            if entry is None:
                entry = [0, 0]
                state_hits[base_vec] = entry
            entry[0] += m
            for pos in range(14):
                orig = base_vec[pos]
                for alt in _WDL_CODES:
                    if alt == orig:
                        continue
                    miss_vec = (*base_vec[:pos], alt, *base_vec[pos + 1 :])
                    m_entry = state_hits.get(miss_vec)
                    if m_entry is None:
                        m_entry = [0, 0]
                        state_hits[miss_vec] = m_entry
                    m_entry[1] += m

        e_pre = 0.0
        e_tax = 0.0
        e_net = 0.0
        e_lu = 0.0
        hit_mass = 0.0
        method = "exact"
        for outcome_vec, (n1, n2) in state_hits.items():
            p_w = math.prod(probs[universe[i]][outcome_vec[i]] for i in range(14))
            if p_w <= 0.0:
                continue
            s_vec = [shares[universe[i]][outcome_vec[i]] for i in range(14)]
            pts_list: list[list[tuple[float, float]]] = []
            if n1 > 0:
                s1 = math.prod(s_vec)
                pts_list.append(
                    _negbin_dist_points(
                        m_total * s1,
                        n1,
                        f1b,
                        params.base_cap,
                        f1x,
                        params.bonus_1_cap,
                        params.overdispersion_alpha,
                    )
                )
            if n2 > 0:
                s2 = _second_tier_share(s_vec)
                pts_list.append(
                    _negbin_dist_points(
                        m_total * s2,
                        n2,
                        f2b,
                        params.base_cap,
                        f2x,
                        params.bonus_2_cap,
                        params.overdispersion_alpha,
                    )
                )
            gp, tx, nt, lu = _integrate_points_with_log_u(
                pts_list,
                existing_group_gross,
                total_stake,
                bankroll_reference,
                seed=seed,
            )
            hit_mass += p_w
            e_pre += p_w * gp
            e_tax += p_w * tx
            e_net += p_w * nt
            e_lu += p_w * lu
        if hit_mass < 1.0:
            e_lu += (1.0 - hit_mass) * _log_utility(
                0.0, total_stake, bankroll_reference
            )

    roi = (e_net - total_stake) / total_stake if total_stake > 0.0 else 0.0
    return WheelJointEvaluation(
        game=game,
        total_units=total_units,
        total_stake=round(total_stake, 2),
        expected_pre_tax_return=round(e_pre, 6),
        expected_tax_withheld=round(e_tax, 6),
        expected_after_tax_return=round(e_net, 6),
        roi=round(roi, 6),
        expected_log_utility=round(e_lu, 10),
        bankroll_reference=bankroll_reference,
        estimation_method=method,
    )


def _generate_candidate_tickets(  # noqa: C901
    seqs: list[int],
    probs: dict[int, dict[str, float]],
    shares: dict[int, dict[str, float]],
    annotations_by_seq: Mapping[int, MatchTacticalAnnotation],
    *,
    max_pool: int,
) -> list[dict[int, str]]:
    """
    Beam search generating high-probability and high-value candidate tickets.

    Honors anti-draw ``30`` and anti-draw shield priorities (zero pseudoscience).
    """
    half = max(max_pool // 2, 160)
    seen: set[tuple[str, ...]] = set()
    merged: list[dict[int, str]] = []

    for value_weight in (0.35, 0.0):
        beam: list[tuple[float, dict[int, str]]] = [(0.0, {})]
        for seq in seqs:
            ann = annotations_by_seq.get(seq)
            p_map = probs[seq]
            s_map = shares[seq]
            scored_codes: list[tuple[float, str]] = []
            for code in _WDL_CODES:
                p_c = max(p_map[code], 1e-6)
                s_c = max(s_map[code], 1e-6)
                ratio = p_c / s_c
                bonus = 0.0
                if ann is not None and value_weight > 0.0:
                    if ann.verdict == "anti_draw_split_30" and code == "d":
                        bonus = -0.20
                    elif ann.verdict == "anti_draw_shield" and code == "d":
                        bonus = 0.15
                scored_codes.append(
                    (math.log(p_c) + value_weight * math.log(ratio) + bonus, code)
                )
            scored_codes.sort(reverse=True)
            next_beam: list[tuple[float, dict[int, str]]] = []
            for score_acc, partial in beam:
                for step_score, code in scored_codes:
                    next_beam.append((score_acc + step_score, {**partial, seq: code}))
            next_beam.sort(key=lambda item: item[0], reverse=True)
            beam = next_beam[:half]
        for _, ticket_map in beam:
            key = tuple(ticket_map[s] for s in seqs)
            if key not in seen:
                seen.add(key)
                merged.append(ticket_map)
    return merged[: max(max_pool, 320)]


def _build_concentrated_compound_tickets(
    seqs: list[int],
    probs: dict[int, dict[str, float]],
    max_units: int,
) -> list[dict[int, str]]:
    """
    构建等价预算（<= max_units 注）的集中大复式基准票。

    优先对最胶着（最高概率偏低）的场次加双选（2^d <= max_units），其余取最高概率单选。
    """
    if max_units < 1:
        return []
    n_doubles = min(len(seqs), math.floor(math.log2(max_units)))
    ordered_by_uncertainty = sorted(seqs, key=lambda seq: max(probs[seq].values()))
    double_set = set(ordered_by_uncertainty[:n_doubles])
    choices: list[tuple[str, ...]] = []
    for seq in seqs:
        ranked = sorted(_WDL_CODES, key=lambda c: probs[seq][c], reverse=True)
        choices.append(tuple(ranked[:2]) if seq in double_set else (ranked[0],))
    tickets: list[dict[int, str]] = []
    for combo in itertools.product(*choices):
        tickets.append(dict(zip(seqs, combo, strict=True)))
    return tickets


def optimize_pool_actuarial_wheel(  # noqa: C901, PLR0912, PLR0913, PLR0915
    views: list[PoolMatchView],
    *,
    game: PoolGameCode,
    params: PoolActuarialParams,
    budget_yuan: float,
    candidate_seqs: Sequence[int] | None = None,
    min_hamming_distance: int = 2,
    hotpot_min_pre_tax_multiple: float = 15.0,
    bankroll_reference: float = 10_000.0,
    existing_group_gross: float = 0.0,
    expected_total_goals_by_seq: Mapping[int, float] | None = None,
    selection_probs: Mapping[int, float] | None = None,
    seed: int = 20261231,
    max_candidate_pool: int = 256,
) -> ActuarialWheelPlanView:
    """
    税后负二项对数效用缩水票包优化器（Actuarial Wheel Optimizer）。

    步骤：
    1. 校验偶数元预算（``max_units = int(budget_yuan // 2)``）；
    2. 任九缺省调用 ``rank_pick9_subsets_2002`` 自动避开虚热鬼场选出 9 场骨架；
    3. 过滤预计单注税前派彩低于 ``hotpot_min_pre_tax_multiple * ¥2`` 的火锅注；
    4. 次模贪心 + 确定性模拟退火搜索满足最小汉明距离约束的票包，直接最大化
       同 ``(game, period_no)`` ``计税组`` 合并计税后的负二项期望对数财富增长率；
    5. 与同预算集中大复式基准对比；当税后净期望 ``<= 0`` 时诚实示警。
    """
    if not math.isfinite(budget_yuan) or budget_yuan < STAKE_PER_UNIT:
        raise ValueError("budget_yuan 必须 >= 2")
    if abs(budget_yuan - round(budget_yuan)) > _INT_TOL or round(budget_yuan) % 2 != 0:
        raise ValueError("budget_yuan 必须为偶数元（每注 ¥2）")
    if min_hamming_distance < 1:
        raise ValueError("min_hamming_distance 必须 >= 1")
    if bankroll_reference <= 0.0 or not math.isfinite(bankroll_reference):
        raise ValueError("bankroll_reference 必须为正有限数")

    max_units = round(budget_yuan) // 2
    annotations = annotate_pool_matches(
        views,
        expected_total_goals_by_seq=expected_total_goals_by_seq,
        selection_probs=selection_probs,
    )
    ann_by_seq = {a.match_seq: a for a in annotations}

    if game == "ttt14":
        seqs = sorted(v.match_seq for v in views)
        if len(seqs) != 14:  # noqa: PLR2004
            raise ValueError(f"ttt14 需要 14 场，收到 {len(seqs)}")
        baseline_seqs = seqs
    elif candidate_seqs is not None:
        seqs = sorted(int(s) for s in candidate_seqs)
        if len(seqs) != PICK9_COUNT:
            raise ValueError(f"pick9 candidate_seqs 长度必须为 {PICK9_COUNT}")
        baseline_seqs = seqs
    else:
        if len(views) == 14:  # noqa: PLR2004
            skel = rank_pick9_subsets_2002(views, selection_probs=selection_probs)
            seqs = skel.steady_match_seqs
        else:
            all_seqs = sorted(v.match_seq for v in views)
            if len(all_seqs) < PICK9_COUNT:
                raise ValueError(f"pick9 至少需要 {PICK9_COUNT} 场")
            seqs = all_seqs[:PICK9_COUNT]
        # Classic naive baseline: highest-probability top-9 compound slip
        base_all = default_pick9_base_picks(views)
        baseline_seqs = (
            sorted(base_all.keys()) if len(base_all) == PICK9_COUNT else seqs
        )

    union_seqs = sorted(set(seqs) | set(baseline_seqs))
    probs, shares, share_source = _extract_match_dists(views, union_seqs)
    funds = _pool_funds(game, params)
    f1b, f1x, _, _ = funds
    m_total = params.sales_amount / STAKE_PER_UNIT
    hotpot_floor_yuan = hotpot_min_pre_tax_multiple * STAKE_PER_UNIT

    # Baseline concentrated compound slip (same budget power-of-2 cap)
    baseline_tickets = _build_concentrated_compound_tickets(
        baseline_seqs, probs, max_units
    )
    baseline_eval = evaluate_wheel_joint_actuarial(
        baseline_tickets,
        views,
        game=game,
        params=params,
        bankroll_reference=bankroll_reference,
        existing_group_gross=existing_group_gross,
        seed=seed,
    )

    # Candidate generation + hotpot chalk filter
    raw_candidates = _generate_candidate_tickets(
        seqs, probs, shares, ann_by_seq, max_pool=max(max_candidate_pool, max_units * 8)
    )
    surviving: list[
        tuple[dict[int, str], float, float, float, list[tuple[float, float]]]
    ] = []
    # (ticket, hit_prob, E[unit_pre_tax | hit], exact marginal log-utility gain, t1_pts)
    hotpot_filtered = 0
    zero_lu = _log_utility(0.0, budget_yuan, bankroll_reference)
    for cand in raw_candidates:
        p_w = math.prod(probs[s][cand[s]] for s in seqs)
        s1 = math.prod(shares[s][cand[s]] for s in seqs)
        t1_pts = _negbin_dist_points(
            m_total * s1,
            1,
            f1b,
            params.base_cap,
            f1x,
            params.bonus_1_cap,
            params.overdispersion_alpha,
        )
        unit_pre, _tax, _net, cond_lu = _integrate_points_with_log_u(
            [t1_pts], existing_group_gross, budget_yuan, bankroll_reference
        )
        if unit_pre < hotpot_floor_yuan:
            hotpot_filtered += 1
            continue
        # Exact (Jensen-free) marginal contribution to after-tax log-utility
        gain_score = p_w * (cond_lu - zero_lu)
        surviving.append((cand, p_w, unit_pre, gain_score, t1_pts))

    if not surviving:
        return ActuarialWheelPlanView(
            game=game,
            budget_yuan=budget_yuan,
            total_units=0,
            total_stake=0.0,
            min_hamming_constraint=min_hamming_distance,
            min_pairwise_hamming=len(seqs),
            hotpot_min_pre_tax_multiple=hotpot_min_pre_tax_multiple,
            hotpot_filtered_count=hotpot_filtered,
            tickets=[],
            expected_pre_tax_return=0.0,
            expected_tax_withheld=0.0,
            expected_after_tax_return=0.0,
            roi=0.0,
            expected_log_utility=0.0,
            baseline_compound_log_utility=baseline_eval.expected_log_utility,
            baseline_compound_after_tax_return=baseline_eval.expected_after_tax_return,
            baseline_compound_stake=baseline_eval.total_stake,
            log_utility_gain_vs_compound=round(-baseline_eval.expected_log_utility, 10),
            positive_ev=False,
            advisory_only_warning=NEGATIVE_EV_WARNING,
            share_source=share_source,
            estimation_method="exact",
            skeleton_match_seqs=seqs,
        )

    # Sort descending by marginal log-utility contribution
    surviving.sort(key=lambda item: item[3], reverse=True)

    # Joint tax-aggregated evaluator cache keyed by selected index subset.
    # For single-skeleton pick9 tickets (pairwise disjoint outcomes), summing
    # cached per-ticket NegBin tax-adjusted log-utilities on stake 2 * len(wheel)
    # is mathematically identical to evaluate_wheel_joint_actuarial and O(n).
    # For ttt14 (overlapping T1+T2 / T2+T2 states), call the full joint evaluator.
    joint_cache: dict[frozenset[int], float] = {}
    disjoint_gain_cache: dict[tuple[int, int], float] = {}

    def _joint_lu(indices: Sequence[int]) -> float:
        key = frozenset(indices)
        cached = joint_cache.get(key)
        if cached is not None:
            return cached
        if game == "pick9":
            n_units = len(indices)
            stake = float(n_units) * STAKE_PER_UNIT
            z_lu = _log_utility(0.0, stake, bankroll_reference)
            total_lu = z_lu
            for idx in indices:
                g_key = (idx, n_units)
                gain = disjoint_gain_cache.get(g_key)
                if gain is None:
                    _cand, p_w, _upre, _gs, t1_pts = surviving[idx]
                    _gp, _tx, _nt, c_lu = _integrate_points_with_log_u(
                        [t1_pts], existing_group_gross, stake, bankroll_reference
                    )
                    gain = p_w * (c_lu - z_lu)
                    disjoint_gain_cache[g_key] = gain
                total_lu += gain
            joint_cache[key] = total_lu
            return total_lu
        val = evaluate_wheel_joint_actuarial(
            [surviving[i][0] for i in indices],
            views,
            game=game,
            params=params,
            bankroll_reference=bankroll_reference,
            existing_group_gross=existing_group_gross,
            seed=seed,
        ).expected_log_utility
        joint_cache[key] = val
        return val

    # Step 1: Greedy packing respecting Hamming distance + joint tax objective
    selected_idx: list[int] = []
    shortlist_k = 6 if game == "ttt14" else 8
    for _slot in range(max_units):
        feasible = [
            idx
            for idx, (cand, _pw, _upre, _g, _pts) in enumerate(surviving)
            if idx not in selected_idx
            and all(
                _ticket_hamming_distance(cand, surviving[si][0], seqs)
                >= min_hamming_distance
                for si in selected_idx
            )
        ]
        if not feasible:
            break
        if not selected_idx:
            selected_idx.append(feasible[0])
            continue
        shortlist = feasible[:shortlist_k]
        best_next = max(shortlist, key=lambda idx: _joint_lu([*selected_idx, idx]))
        selected_idx.append(best_next)

    # Step 2: Deterministic seeded Simulated Annealing swap refinement directly
    # maximizing joint tax-aggregated expected log-utility on stake 2 * len(wheel).
    rng = random.Random(seed)  # noqa: S311 - 确定性模拟退火
    selected_set = set(selected_idx)
    unselected_pool = [i for i in range(len(surviving)) if i not in selected_set]
    if selected_idx and unselected_pool:
        cur_score = _joint_lu(selected_idx)
        best_idx = list(selected_idx)
        best_score = cur_score
        iter_cap = 32 if game == "ttt14" else 64
        n_iters = min(iter_cap, max(16, len(unselected_pool)))
        t_start = max(abs(cur_score) * 0.05, 1e-6)
        for step in range(n_iters):
            pos_out = rng.randrange(len(selected_idx))
            idx_out = selected_idx[pos_out]
            pos_in = rng.randrange(len(unselected_pool))
            idx_in = unselected_pool[pos_in]
            cand_in = surviving[idx_in][0]
            if not all(
                _ticket_hamming_distance(cand_in, surviving[selected_idx[j]][0], seqs)
                >= min_hamming_distance
                for j in range(len(selected_idx))
                if j != pos_out
            ):
                continue
            cand_indices = list(selected_idx)
            cand_indices[pos_out] = idx_in
            cand_score = _joint_lu(cand_indices)
            delta = cand_score - cur_score
            temp = t_start * (1.0 - float(step) / float(n_iters)) + 1e-9
            if delta > 0.0 or rng.random() < math.exp(max(-50.0, delta / temp)):
                selected_idx[pos_out] = idx_in
                unselected_pool[pos_in] = idx_out
                cur_score = cand_score
                if cur_score > best_score:
                    best_idx = list(selected_idx)
                    best_score = cur_score
        selected_idx = best_idx

    # Evaluate final selected wheel with FULL joint tax aggregation
    chosen_tickets = [surviving[i][0] for i in selected_idx]
    joint_eval = evaluate_wheel_joint_actuarial(
        chosen_tickets,
        views,
        game=game,
        params=params,
        bankroll_reference=bankroll_reference,
        existing_group_gross=existing_group_gross,
        seed=seed,
    )
    min_h = _min_pairwise_hamming(chosen_tickets, seqs)
    ticket_views = [
        WheelTicketView(
            picks={str(s): surviving[i][0][s] for s in seqs},
            multiple=1,
            stake=STAKE_PER_UNIT,
            hit_prob=round(surviving[i][1], 8),
            expected_unit_pre_tax_payout=round(surviving[i][2], 2),
        )
        for i in selected_idx
    ]
    positive_ev = joint_eval.roi > 0.0
    warning = None if positive_ev else NEGATIVE_EV_WARNING

    return ActuarialWheelPlanView(
        game=game,
        budget_yuan=budget_yuan,
        total_units=joint_eval.total_units,
        total_stake=joint_eval.total_stake,
        min_hamming_constraint=min_hamming_distance,
        min_pairwise_hamming=min_h,
        hotpot_min_pre_tax_multiple=hotpot_min_pre_tax_multiple,
        hotpot_filtered_count=hotpot_filtered,
        tickets=ticket_views,
        expected_pre_tax_return=joint_eval.expected_pre_tax_return,
        expected_tax_withheld=joint_eval.expected_tax_withheld,
        expected_after_tax_return=joint_eval.expected_after_tax_return,
        roi=joint_eval.roi,
        expected_log_utility=joint_eval.expected_log_utility,
        baseline_compound_log_utility=baseline_eval.expected_log_utility,
        baseline_compound_after_tax_return=baseline_eval.expected_after_tax_return,
        baseline_compound_stake=baseline_eval.total_stake,
        log_utility_gain_vs_compound=round(
            joint_eval.expected_log_utility - baseline_eval.expected_log_utility, 10
        ),
        positive_ev=positive_ev,
        advisory_only_warning=warning,
        share_source=share_source,
        estimation_method=joint_eval.estimation_method,
        skeleton_match_seqs=seqs,
    )
