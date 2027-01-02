"""
场域无关市场隐含定价核（Ticket 15 / Rule R4）。

纯领域数学模块：零 SQL、零网络。遵守 ADR-0006 与 Rule R4：
- 严禁在概率空间对两个独立泊松网格做线性混合；
- 所有残差/事件微调一律在对数强度参数空间 ``(s, τ, ρ)`` 完成，再生成单一
  边际闭合的 canonical ``ScoreMatrix``；
- 尖锐书商优先级：1X2 ``cid177 → cid545 → cid474``，AH/OU ``cid47 → cid3 → cid31``；
  软书商（如 Bet365 ``cid8``）绝不冒充尖锐锚；
- 逐书先去水（1X2 用 Shin、AH/OU/HT 用 Power），再在对数几率/对数概率空间
  按尖锐度权重与价龄衰减聚合（零 Jensen 偏差）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from scipy.optimize import minimize, minimize_scalar

from goalx_backend.data.leagues import (
    COMPETITION_SIGMA_MULTIPLIER,
    CompetitionLiquidityTier,
)
from goalx_backend.modelling.hhad_arms import SkellamHhadArtifact, skellam_three_way
from goalx_backend.modelling.identification import (
    MAX_KAPPA,
    MAX_RHO,
    MAX_SPREAD,
    MAX_TOTAL,
    MIN_RATE,
    MIN_TOTAL,
    Constraint,
    Identification,
    IdentificationPolicy,
    Market,
    MarketIdentifiabilityVerdict,
)
from goalx_backend.modelling.score_matrix import HALF_SPLIT, MATRIX_SIZE, ScoreMatrix
from goalx_backend.odds_math import power_implied, shin_implied

AnchorTier = Literal[
    "pinnacle", "crown_fallback", "sbobet_fallback", "soft_only", "none"
]
HalfTimeSource = Literal["market", "prior"]
KappaSource = Literal["market", "prior"]

#: 1X2 尖锐书商优先级与权重（欧赔空间）
SHARP_1X2_WEIGHTS: dict[str, tuple[AnchorTier, float]] = {
    "177": ("pinnacle", 1.0),
    "srct:1x2:177": ("pinnacle", 1.0),
    "pinnacle": ("pinnacle", 1.0),
    "545": ("crown_fallback", 0.70),
    "srct:1x2:545": ("crown_fallback", 0.70),
    "crown": ("crown_fallback", 0.70),
    "474": ("sbobet_fallback", 0.65),
    "srct:1x2:474": ("sbobet_fallback", 0.65),
    "sbobet": ("sbobet_fallback", 0.65),
}

#: AH / OU / HT-AH / HT-OU 尖锐书商优先级与权重（亚盘/大小球/半场盘空间）
SHARP_AH_OU_WEIGHTS: dict[str, tuple[AnchorTier, float]] = {
    "47": ("pinnacle", 1.0),
    "srct:ah:47": ("pinnacle", 1.0),
    "srct:ou:47": ("pinnacle", 1.0),
    "srct:ht_ah:47": ("pinnacle", 1.0),
    "srct:ht_ou:47": ("pinnacle", 1.0),
    "pinnacle": ("pinnacle", 1.0),
    "3": ("crown_fallback", 0.70),
    "srct:ah:3": ("crown_fallback", 0.70),
    "srct:ou:3": ("crown_fallback", 0.70),
    "srct:ht_ah:3": ("crown_fallback", 0.70),
    "srct:ht_ou:3": ("crown_fallback", 0.70),
    "crown": ("crown_fallback", 0.70),
    "31": ("sbobet_fallback", 0.65),
    "srct:ah:31": ("sbobet_fallback", 0.65),
    "srct:ou:31": ("sbobet_fallback", 0.65),
    "srct:ht_ah:31": ("sbobet_fallback", 0.65),
    "srct:ht_ou:31": ("sbobet_fallback", 0.65),
    "sbobet": ("sbobet_fallback", 0.65),
}

#: 软书商标识集合（严禁晋升为尖锐锚）
SOFT_BOOKMAKER_IDS: frozenset[str] = frozenset(
    {
        "8",
        "srct:ah:8",
        "srct:ou:8",
        "srct:ht_ah:8",
        "srct:ht_ou:8",
        "srct:1x2:8",
        "bet365",
    }
)

_TIER_RANK: dict[AnchorTier, int] = {
    "pinnacle": 4,
    "crown_fallback": 3,
    "sbobet_fallback": 2,
    "soft_only": 1,
    "none": 0,
}
_TIER_SIGMA_BASE: dict[AnchorTier, float] = {
    "pinnacle": 0.008,
    "crown_fallback": 0.015,
    "sbobet_fallback": 0.020,
    "soft_only": 0.045,
    "none": 0.120,
}
_TIER_FAMILY_WEIGHT: dict[AnchorTier, float] = {
    "pinnacle": 1.0,
    "crown_fallback": 0.70,
    "sbobet_fallback": 0.65,
    "soft_only": 0.35,
    "none": 0.0,
}

#: 强正则化残差硬帽（单位：进球预期差 s / 总进球预期 τ）
MAX_DELTA_S = 0.25
MAX_DELTA_TAU = 0.30
ALPHA_HT_BOUNDS: tuple[float, float] = (0.35, 0.55)
DEFAULT_K_CONSERVATIVE = 1.5
COPY_CORR_THRESHOLD = 0.985
SINGLE_ANCHOR_DISPERSION_PRIOR = 0.018
_DISPERSION_PRIOR_DF = 2.0

_MIN_LAMBDA = MIN_RATE
_LOG_MIN_LAMBDA = math.log(_MIN_LAMBDA)
_LOG_MAX_LAMBDA = math.log(MAX_TOTAL)
_MAX_RHO_ABS = MAX_RHO
_AGE_DECAY_MINUTES = 15.0
_LINE_DECAY = 0.5
_RHO_PENALTY = 0.025
_KAPPA_PENALTY = 0.002
_EPS = 1e-12
_QUARTER_LINE_TOL = 1e-6

_SHARP_FAMILY_ORDER: dict[AnchorTier, int] = {
    "pinnacle": 0,
    "crown_fallback": 1,
    "sbobet_fallback": 2,
}
_NOWCAST_PROCESS_VAR_PER_MIN = 0.0008
_NOWCAST_MEAS_VAR: dict[AnchorTier, float] = {
    "pinnacle": 0.0012,
    "crown_fallback": 0.0020,
    "sbobet_fallback": 0.0024,
}
_NOWCAST_DEADBAND_LOGIT = 0.015
_NOWCAST_SYNC_MIN_PP = 0.005


@dataclass(frozen=True)
class Book1X2Quote:
    """单书商 1X2 十进制赔率快照。"""

    bookmaker_id: str
    home_odds: float
    draw_odds: float
    away_odds: float
    observed_at: datetime


@dataclass(frozen=True)
class BookLineQuote:
    """
    单书商二项盘线十进制赔率快照（AH / OU / HT-AH / HT-OU 共用）。

    - AH 符号律（与 GoalX/竞彩一致）：``line = -1.0`` 表示主队让 1 球，
      ``side_a_odds = home``，``side_b_odds = away``；
    - OU 语义：``side_a_odds = over``，``side_b_odds = under``。
    """

    bookmaker_id: str
    line: float
    side_a_odds: float
    side_b_odds: float
    observed_at: datetime


@dataclass(frozen=True)
class FundamentalResidualInput:
    """
    有界对数强度残差输入（默认全 0；事件冲击默认关闭）。

    缺失基本面的次级联赛直接传默认值，定价核仍完整输出。
    """

    delta_s: float = 0.0
    delta_tau: float = 0.0
    event_delta_s: float = 0.0
    event_delta_tau: float = 0.0
    event_impact_enabled: bool = False
    source: str = "none"


@dataclass(frozen=True)
class RhoPrior:
    """Frozen league x total-goals prior (single bin or piecewise band schedule)."""

    league: str
    min_total: float
    max_total: float
    rho: float
    available_at: datetime
    version: str
    bands: tuple[tuple[float, float, float], ...] = ()

    def at(self, league: str | None, total: float, cut: datetime) -> float:
        """Fail closed if the artifact cannot be used for this fixture."""
        if (
            not self.version
            or not self.league
            or self.league != league
            or _require_aware_utc(self.available_at, "prior.available_at") > cut
            or not math.isfinite(total)
            or not self.min_total <= total < self.max_total
            or not math.isfinite(self.rho)
            or not abs(self.rho) <= MAX_RHO
        ):
            raise ValueError("wrong league, time or total bin for rho prior")
        if not self.bands:
            return self.rho
        for lo, hi, val in self.bands:
            if lo <= total < hi:
                if not math.isfinite(val) or not abs(val) <= MAX_RHO:
                    raise ValueError("wrong league, time or total bin for rho prior")
                return val
        raise ValueError("wrong league, time or total bin for rho prior")


@dataclass(frozen=True)
class KappaPrior:
    """Frozen league x total-goals NB overdispersion prior (single bin or schedule)."""

    league: str
    min_total: float
    max_total: float
    kappa: float
    available_at: datetime
    version: str
    bands: tuple[tuple[float, float, float], ...] = ()

    def at(self, league: str | None, total: float, cut: datetime) -> float:
        """Fail closed if the artifact cannot be used for this fixture."""
        if (
            not self.version
            or not self.league
            or self.league != league
            or _require_aware_utc(self.available_at, "kappa_prior.available_at") > cut
            or not math.isfinite(total)
            or not self.min_total <= total < self.max_total
            or not math.isfinite(self.kappa)
            or not 0.0 <= self.kappa <= MAX_KAPPA
        ):
            raise ValueError("wrong league, time or total bin for kappa prior")
        if not self.bands:
            return self.kappa
        for lo, hi, val in self.bands:
            if lo <= total < hi:
                if not math.isfinite(val) or not 0.0 <= val <= MAX_KAPPA:
                    raise ValueError("wrong league, time or total bin for kappa prior")
                return val
        raise ValueError("wrong league, time or total bin for kappa prior")


@dataclass(frozen=True)
class MarketQuotesBundle:
    """单场截至决策锚的原始多市场报价包。"""

    fixture_key: str
    decision_clock: datetime
    salestop_utc: datetime | None = None
    quotes_1x2: tuple[Book1X2Quote, ...] = ()
    quotes_ah: tuple[BookLineQuote, ...] = ()
    quotes_ou: tuple[BookLineQuote, ...] = ()
    quotes_ht_ah: tuple[BookLineQuote, ...] = ()
    quotes_ht_ou: tuple[BookLineQuote, ...] = ()
    prior_alpha_ht: float = HALF_SPLIT
    competition_tier: CompetitionLiquidityTier = "tier1"
    kickoff_utc: datetime | None = None
    league: str | None = None
    prior: RhoPrior | None = None
    kappa_prior: KappaPrior | None = None
    identification_policy: IdentificationPolicy = field(
        default_factory=IdentificationPolicy
    )
    correlations: Mapping[tuple[str, str], float] | None = None


@dataclass(frozen=True)
class SharpNowcastResult:
    """三尖锐书商摩擦死区状态空间滤波输出（零软书、零未来穿越）。"""

    latent_prob_1x2: dict[str, float] | None
    latent_ah_prob: float | None
    latent_ou_prob: float | None
    sharp_velocity_pp_per_15m: dict[str, float]
    max_abs_velocity_pp_per_15m: float
    synchronous_sharp_count: int
    active_sharp_families: tuple[AnchorTier, ...]
    filtered_future_quotes: int


@dataclass(frozen=True)
class PricingKernelResult:
    """市场隐含定价核输出（边际闭合 canonical ScoreMatrix + 不确定度）。"""

    fixture_key: str
    effective_cutoff: datetime
    s: float
    tau: float
    rho: float
    alpha_ht: float
    ht_source: HalfTimeSource
    lam_home: float
    lam_away: float
    sigma_p: float
    anchor_tier: AnchorTier
    anchor_1x2_tier: AnchorTier
    anchor_ah_ou_tier: AnchorTier
    market_dims: tuple[str, ...]
    fit_rmse: float
    cross_book_dispersion: float
    max_quote_age_minutes: float
    applied_delta_s: float
    applied_delta_tau: float
    filtered_future_quotes: int
    matrix: ScoreMatrix
    consensus_1x2: dict[str, float] | None = None
    competition_tier: CompetitionLiquidityTier = "tier1"

    identification: Identification | None = None
    rho_prior_version: str | None = None
    n_eff: float = 0.0
    kappa: float = 0.0
    kappa_source: KappaSource = "prior"
    kappa_prior_version: str | None = None
    nowcast: SharpNowcastResult | None = None
    alpha_ht_home: float = math.nan
    alpha_ht_away: float = math.nan

    def __post_init__(self) -> None:
        """Default asymmetric HT split fields to scalar ``alpha_ht`` when omitted."""
        if math.isnan(self.alpha_ht_home):
            object.__setattr__(self, "alpha_ht_home", self.alpha_ht)
        if math.isnan(self.alpha_ht_away):
            object.__setattr__(self, "alpha_ht_away", self.alpha_ht)

    def verdict(
        self, market: Market, selection: str, goal_line: float | None = None
    ) -> MarketIdentifiabilityVerdict:
        """A diagnostic matrix can exist even when no selection is admissible."""
        if self.identification is None or self.anchor_tier in {"none", "soft_only"}:
            return MarketIdentifiabilityVerdict(
                False, "unverified_anchor", 0, None, 0.0, 1.0, 0, "none"
            )
        return self.identification.check(market, selection, goal_line)

    @property
    def half_split(self) -> float | tuple[float, float]:
        """规范半场进球分配比（对称返回标量，非对称返回主客二元组）。"""
        if self.alpha_ht_home == self.alpha_ht_away:
            return self.alpha_ht_home
        return (self.alpha_ht_home, self.alpha_ht_away)

    def hafu(self) -> dict[str, float]:
        """按定价核反解（或先验回退）的规范半场强度比生成半全场九格视图。"""
        return self.matrix.hafu(half_split=self.half_split)

    def pool_margin(
        self, market_code: str, *, goal_line: float = 0.0
    ) -> dict[str, float]:
        """按定价核规范半场拆分投影池票玩法单场边际分布。"""
        return self.matrix.pool_margin(
            market_code, goal_line=goal_line, half_split=self.half_split
        )


@dataclass(frozen=True)
class HhadComparison:
    """定价核 ScoreMatrix 与 Skellam 整数让球线并列校准结果（无概率线性混合）。"""

    goal_line: float
    matrix_probs: dict[str, float]
    skellam_probs: dict[str, float]
    artifact_probs: dict[str, float] | None
    max_abs_diff: float


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _is_valid_odds(value: float) -> bool:
    return math.isfinite(value) and value > 1.0


def _logit(p: float) -> float:
    clipped = _clamp(p, 1e-9, 1.0 - 1e-9)
    return math.log(clipped / (1.0 - clipped))


def _sigmoid(x: float) -> float:
    if x >= 0.0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _classify_bookmaker(
    raw_id: str,
    table: dict[str, tuple[AnchorTier, float]],
    *,
    allow_soft_fallback: bool,
) -> tuple[AnchorTier, float] | None:
    key = raw_id.strip().lower()
    if key in table:
        return table[key]
    if key in SOFT_BOOKMAKER_IDS:
        return ("soft_only", 0.35) if allow_soft_fallback else None
    # Only the explicit bookmaker registry can enter consensus, even in research.
    return None


def _best_tier(tiers: Sequence[AnchorTier]) -> AnchorTier:
    if not tiers:
        return "none"
    return max(tiers, key=lambda t: _TIER_RANK[t])


def _age_weight(age_minutes: float, sharpness_weight: float) -> float:
    return sharpness_weight * math.exp(-max(0.0, age_minutes) / _AGE_DECAY_MINUTES)


def _dc_rho_bounds(lam_h: float, lam_a: float) -> tuple[float, float]:
    """确保 Dixon-Coles 0/1 四格严格非负且恒含 ``0.0`` 的乘法收缩 ρ 可行域。"""
    lo = max(
        -_MAX_RHO_ABS,
        -0.99 / max(lam_h, _MIN_DENOM),
        -0.99 / max(lam_a, _MIN_DENOM),
    )
    hi = min(_MAX_RHO_ABS, 0.99 / max(lam_h * lam_a, _MIN_DENOM))
    if lo >= hi:
        return 0.0, 0.0
    return lo, hi


_MIN_DENOM = 1e-9


def _split_asian_line(line: float) -> tuple[float, float]:
    """将四分之一盘线拆成两个半注整数/半球线（整数与半球线原样返回）。"""
    quarters = line * 4.0
    if abs(quarters - round(quarters)) < _QUARTER_LINE_TOL and round(quarters) % 2 != 0:
        return line - 0.25, line + 0.25
    return line, line


def _ah_fair_home_prob(matrix: ScoreMatrix, line: float) -> float:
    """
    亚盘主队去水公平概率（精确处理整数/半球/四分之一盘）。

    ``p_fair = E[win] / (1 - E[push])``，天然满足 ``p_home + p_away == 1``。
    """
    l1, l2 = _split_asian_line(line)
    win = 0.0
    push = 0.0
    size = len(matrix.grid)
    for h in range(size):
        for a in range(size):
            cell = matrix.grid[h][a]
            diff = h - a
            for sub in (l1, l2):
                margin = diff + sub
                if margin > _QUARTER_LINE_TOL:
                    win += 0.5 * cell
                elif abs(margin) <= _QUARTER_LINE_TOL:
                    push += 0.5 * cell
    denom = 1.0 - push
    return 0.5 if denom <= _MIN_DENOM else win / denom


def _ou_fair_over_prob(matrix: ScoreMatrix, line: float) -> float:
    """大小球大球去水公平概率（精确处理整数/半球/四分之一盘）。"""
    l1, l2 = _split_asian_line(line)
    over = 0.0
    push = 0.0
    size = len(matrix.grid)
    for h in range(size):
        for a in range(size):
            cell = matrix.grid[h][a]
            total = h + a
            for sub in (l1, l2):
                margin = total - sub
                if margin > _QUARTER_LINE_TOL:
                    over += 0.5 * cell
                elif abs(margin) <= _QUARTER_LINE_TOL:
                    push += 0.5 * cell
    denom = 1.0 - push
    return 0.5 if denom <= _MIN_DENOM else over / denom


def _pair_corr(
    a: str,
    b: str,
    correlations: Mapping[tuple[str, str], float] | None,
) -> float:
    if not correlations:
        return 0.0
    a_low = a.strip().lower()
    b_low = b.strip().lower()
    for (ka, kb), val in correlations.items():
        kl_a = ka.strip().lower()
        kl_b = kb.strip().lower()
        if (kl_a == a_low and kl_b == b_low) or (kl_a == b_low and kl_b == a_low):
            return float(val)
    return 0.0


def _dedup_independent_owners(
    weighted_owners: Sequence[tuple[str, float]],
    correlations: Mapping[tuple[str, str], float] | None,
) -> list[tuple[str, float]]:
    dedup: dict[str, float] = {}
    for owner, weight in weighted_owners:
        if not math.isfinite(weight) or weight <= 0.0:
            continue
        key = owner.strip().lower()
        prev = dedup.get(key)
        if prev is None or weight > prev:
            dedup[key] = float(weight)
    kept: list[tuple[str, float]] = []
    for owner, weight in sorted(dedup.items(), key=lambda kv: (-kv[1], kv[0])):
        if any(
            _pair_corr(owner, prev_owner, correlations) >= COPY_CORR_THRESHOLD
            for prev_owner, _ in kept
        ):
            continue
        kept.append((owner, weight))
    return kept


def effective_independent_count(
    weighted_owners: Sequence[tuple[str, float]],
    *,
    correlations: Mapping[tuple[str, str], float] | None = None,
) -> float:
    """
    计算去重及高相关跟风抑制后的有效独立书商数 ``n_eff``。

    - 同源书商别名折叠为单一所有者（取最大权重）；
    - 若与已保留的更高权重书商残差相关性 ``rho >= 0.985``，视为跟风复制体剔除；
    - 对保留集合按 Kish / 相关性校正公式计算 ``(sum w)^2 / (w^T R w)``。
    """
    kept = _dedup_independent_owners(weighted_owners, correlations)
    if not kept:
        return 0.0
    sum_w = sum(w for _, w in kept)
    if sum_w <= _EPS:
        return 0.0
    denom = sum(
        wi
        * wj
        * (1.0 if i == j else _clamp(_pair_corr(oi, oj, correlations), 0.0, 1.0))
        for i, (oi, wi) in enumerate(kept)
        for j, (oj, wj) in enumerate(kept)
    )
    return 1.0 if denom <= _EPS else max(1.0, (sum_w * sum_w) / denom)


def empirical_bayes_dispersion(
    n_eff: float,
    sample_var: float,
    *,
    prior_sigma: float = SINGLE_ANCHOR_DISPERSION_PRIOR,
    prior_df: float = _DISPERSION_PRIOR_DF,
) -> float:
    """
    分层经验贝叶斯跨书商离散度估计（消除单书商 ``dispersion = 0`` 悖论）。

    ``n_eff <= 1`` 时返回单锚先验地板 ``prior_sigma > 0``；随多家独立尖锐锚
    一致印证（``n_eff > 1`` 且 ``sample_var`` 小），平滑向样本离散度收敛。
    """
    df = max(0.0, float(n_eff) - 1.0)
    s2 = (
        max(0.0, float(sample_var)) if (df > 0.0 and math.isfinite(sample_var)) else 0.0
    )
    num = prior_df * (prior_sigma**2) + df * s2
    den = prior_df + df
    return math.sqrt(max(0.0, num / max(_EPS, den)))


@dataclass(frozen=True)
class _Consensus1X2:
    probs: tuple[float, float, float]
    tier: AnchorTier
    dispersion: float
    max_age_minutes: float
    total_weight: float
    filtered_future: int
    n_eff: float = 1.0


@dataclass(frozen=True)
class _ConsensusLine:
    line: float
    prob_a: float
    tier: AnchorTier
    dispersion: float
    max_age_minutes: float
    total_weight: float
    n_eff: float = 1.0


def _build_1x2_consensus(
    quotes: Sequence[Book1X2Quote],
    cutoff: datetime,
    *,
    allow_soft_fallback: bool,
    correlations: Mapping[tuple[str, str], float] | None = None,
) -> _Consensus1X2 | None:
    filtered_future = 0
    latest_by_book: dict[
        str, tuple[datetime, AnchorTier, float, tuple[float, float, float]]
    ] = {}
    for q in quotes:
        obs = _require_aware_utc(q.observed_at, "Book1X2Quote.observed_at")
        if obs > cutoff:
            filtered_future += 1
            continue
        if not (
            _is_valid_odds(q.home_odds)
            and _is_valid_odds(q.draw_odds)
            and _is_valid_odds(q.away_odds)
        ):
            continue
        classified = _classify_bookmaker(
            q.bookmaker_id, SHARP_1X2_WEIGHTS, allow_soft_fallback=allow_soft_fallback
        )
        if classified is None:
            continue
        tier, base_w = classified
        book_key = q.bookmaker_id.strip().lower() if tier == "soft_only" else tier
        prev = latest_by_book.get(book_key)
        if prev is not None and obs <= prev[0]:
            continue
        # 逐书 Shin 去水（无 Jensen 偏差）
        probs_raw = shin_implied((q.home_odds, q.draw_odds, q.away_odds))
        latest_by_book[book_key] = (
            obs,
            tier,
            base_w,
            (probs_raw[0], probs_raw[1], probs_raw[2]),
        )

    all_entries = [
        (
            book_key,
            tier,
            (cutoff - obs).total_seconds() / 60.0,
            _age_weight((cutoff - obs).total_seconds() / 60.0, base_w),
            probs,
        )
        for book_key, (obs, tier, base_w, probs) in latest_by_book.items()
    ]
    sharp_items = [it for it in all_entries if it[1] != "soft_only"]
    chosen = sharp_items if sharp_items else all_entries
    if not chosen:
        return None
    total_w = sum(item[3] for item in chosen)
    if total_w <= _EPS:
        return None
    # 对数概率空间加权共识
    log_means = [
        sum(item[3] * math.log(max(item[4][idx], 1e-12)) for item in chosen) / total_w
        for idx in range(3)
    ]
    max_log = max(log_means)
    exps = [math.exp(v - max_log) for v in log_means]
    scale = sum(exps)
    probs = (exps[0] / scale, exps[1] / scale, exps[2] / scale)
    n_eff = effective_independent_count(
        [(item[0], item[3]) for item in chosen], correlations=correlations
    )
    sample_var = 0.0
    if len(chosen) >= 2 and n_eff > 1.0 + _EPS:  # noqa: PLR2004
        sq = sum(
            (item[4][idx] - probs[idx]) ** 2 for item in chosen for idx in range(3)
        )
        sample_var = sq / ((len(chosen) - 1) * 3)
    dispersion = empirical_bayes_dispersion(n_eff, sample_var)
    return _Consensus1X2(
        probs=probs,
        tier=_best_tier([item[1] for item in chosen]),
        dispersion=dispersion,
        max_age_minutes=max(item[2] for item in chosen),
        total_weight=total_w,
        filtered_future=filtered_future,
        n_eff=n_eff,
    )


def _aggregate_lines(
    latest_by_key: dict[tuple[str, float], tuple[datetime, AnchorTier, float, float]],
    cutoff: datetime,
    *,
    correlations: Mapping[tuple[str, str], float] | None = None,
) -> list[_ConsensusLine]:
    # 维度级尖锐优先：只要该维度存在任何尖锐报价，一律剔除全部软书商报价
    has_sharp = any(tier != "soft_only" for _, tier, _, _ in latest_by_key.values())
    by_line: dict[float, list[tuple[str, AnchorTier, float, float, float]]] = {}
    main: dict[str, tuple[float, float, float]] = {}
    for (book, line), (obs, _tier, _base, prob) in latest_by_key.items():
        key = (abs(prob - 0.5), -obs.timestamp(), line)
        main[book] = min(key, main.get(book, key))
    for (book, line_key), (obs, tier, base_w, prob_a) in latest_by_key.items():
        if has_sharp and tier == "soft_only":
            continue
        age_min = (cutoff - obs).total_seconds() / 60.0
        by_line.setdefault(line_key, []).append(
            (
                book,
                tier,
                age_min,
                _age_weight(age_min, base_w)
                * math.exp(-abs(line_key - main[book][2]) / _LINE_DECAY),
                prob_a,
            )
        )
    out: list[_ConsensusLine] = []
    for line_key in sorted(by_line):
        chosen = by_line[line_key]
        total_w = sum(it[3] for it in chosen)
        if total_w <= _EPS:
            continue
        # 对数几率空间加权共识
        mean_logit = sum(it[3] * _logit(it[4]) for it in chosen) / total_w
        prob_a = _sigmoid(mean_logit)
        n_eff = effective_independent_count(
            [(it[0], it[3]) for it in chosen], correlations=correlations
        )
        sample_var = (
            sum((it[4] - prob_a) ** 2 for it in chosen) / (len(chosen) - 1)
            if (len(chosen) >= 2 and n_eff > 1.0 + _EPS)  # noqa: PLR2004
            else 0.0
        )
        dispersion = empirical_bayes_dispersion(n_eff, sample_var)
        out.append(
            _ConsensusLine(
                line=line_key,
                prob_a=prob_a,
                tier=_best_tier([it[1] for it in chosen]),
                dispersion=dispersion,
                max_age_minutes=max(it[2] for it in chosen),
                total_weight=total_w,
                n_eff=n_eff,
            )
        )
    return out


def _build_line_consensus(
    quotes: Sequence[BookLineQuote],
    cutoff: datetime,
    *,
    allow_soft_fallback: bool,
    max_age: float,
    correlations: Mapping[tuple[str, str], float] | None = None,
) -> tuple[list[_ConsensusLine], int]:
    filtered_future = 0
    latest_by_key: dict[
        tuple[str, float], tuple[datetime, AnchorTier, float, float]
    ] = {}
    for q in quotes:
        obs = _require_aware_utc(q.observed_at, "BookLineQuote.observed_at")
        if obs > cutoff:
            filtered_future += 1
            continue
        if not (
            (cutoff - obs).total_seconds() <= 60 * max_age
            and math.isfinite(q.line)
            and abs(q.line) < MATRIX_SIZE - 1
            and abs(q.line * 4 - round(q.line * 4)) < _QUARTER_LINE_TOL
            and _is_valid_odds(q.side_a_odds)
            and _is_valid_odds(q.side_b_odds)
        ):
            continue
        classified = _classify_bookmaker(
            q.bookmaker_id, SHARP_AH_OU_WEIGHTS, allow_soft_fallback=allow_soft_fallback
        )
        if classified is None:
            continue
        tier, base_w = classified
        line_key = round(q.line, 4)
        dedup_key = (
            q.bookmaker_id.strip().lower() if tier == "soft_only" else str(tier),
            line_key,
        )
        prev = latest_by_key.get(dedup_key)
        if prev is not None and obs <= prev[0]:
            continue
        prob_a = power_implied((q.side_a_odds, q.side_b_odds))[0]
        latest_by_key[dedup_key] = (obs, tier, base_w, prob_a)
    return (
        _aggregate_lines(latest_by_key, cutoff, correlations=correlations),
        filtered_future,
    )


def _initial_params(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
) -> tuple[float, float, float]:
    if c_ou:
        ou_mid = sorted(item.line for item in c_ou)[len(c_ou) // 2]
        tau0 = _clamp(ou_mid, 1.4, 4.5)
    else:
        tau0 = 2.65
    if c_ah:
        ah_mid = sorted(item.line for item in c_ah)[len(c_ah) // 2]
        s0 = _clamp(-ah_mid, -3.5, 3.5)
    elif c_1x2 is not None:
        s0 = _clamp((c_1x2.probs[0] - c_1x2.probs[2]) * tau0 * 0.75, -3.0, 3.0)
    else:
        s0 = 0.0
    # 保证初始 λ_h、λ_a 均严格大于 0.15
    max_s = max(0.0, tau0 - 0.30)
    s0 = _clamp(s0, -max_s, max_s)
    return s0, tau0, 0.0


def _kl_categorical(target: Sequence[float], pred: Sequence[float]) -> float:
    """广义多分类 KL 散度 ``D_KL(target || pred)``（对低概率尾部对称敏感）。"""
    total = 0.0
    for p_raw, q_raw in zip(target, pred, strict=True):
        p = _clamp(p_raw, _EPS, 1.0)
        q = _clamp(q_raw, _EPS, 1.0)
        total += p * math.log(p / q)
    return max(0.0, total)


def _kl_bernoulli(target_a: float, pred_a: float) -> float:
    """二项盘线 Bernoulli KL 散度 ``D_KL(p || q)``。"""
    p = _clamp(target_a, _EPS, 1.0 - _EPS)
    q = _clamp(pred_a, _EPS, 1.0 - _EPS)
    return max(0.0, p * math.log(p / q) + (1.0 - p) * math.log((1.0 - p) / (1.0 - q)))


def _line_family_kl(
    items: Sequence[_ConsensusLine],
    prob_fn: Callable[[float], float],
) -> float:
    """按市场族归一化的 freshness × line-distance 加权 Bernoulli KL 散度。"""
    if not items:
        return 0.0
    sum_w = sum(it.total_weight for it in items)
    if sum_w <= _EPS:
        return 0.0
    best_tier = _best_tier([it.tier for it in items])
    min_age = min(it.max_age_minutes for it in items)
    family_w = _age_weight(min_age, _TIER_FAMILY_WEIGHT[best_tier])
    weighted = sum(
        (it.total_weight / sum_w) * _kl_bernoulli(it.prob_a, prob_fn(it.line))
        for it in items
    )
    return family_w * weighted


def _invert_alpha_ht(
    lam_h: float,
    lam_a: float,
    ht_ah: Sequence[_ConsensusLine],
    ht_ou: Sequence[_ConsensusLine],
    prior_alpha_ht: float,
) -> tuple[float, float, HalfTimeSource]:
    if not ht_ah and not ht_ou:
        clamped = _clamp(prior_alpha_ht, *ALPHA_HT_BOUNDS)
        return clamped, clamped, "prior"

    def objective_2d(ah: float, aa: float) -> float:
        mat = ScoreMatrix.from_lambdas(
            max(_MIN_LAMBDA, lam_h * ah),
            max(_MIN_LAMBDA, lam_a * aa),
            size=MATRIX_SIZE,
        )
        return _line_family_kl(
            ht_ah, lambda line: _ah_fair_home_prob(mat, line)
        ) + _line_family_kl(ht_ou, lambda line: _ou_fair_over_prob(mat, line))

    res_1d = minimize_scalar(
        lambda alpha: objective_2d(alpha, alpha),
        bounds=ALPHA_HT_BOUNDS,
        method="bounded",
        options={"xatol": 1e-4},
    )
    alpha_1d = _clamp(float(res_1d.x), *ALPHA_HT_BOUNDS)
    if not (ht_ah and ht_ou):
        return alpha_1d, alpha_1d, "market"

    loss_1d = objective_2d(alpha_1d, alpha_1d)
    res_2d = minimize(
        lambda x: objective_2d(float(x[0]), float(x[1])),
        np.array([alpha_1d, alpha_1d], dtype=float),
        method="L-BFGS-B",
        bounds=(ALPHA_HT_BOUNDS, ALPHA_HT_BOUNDS),
        options={"ftol": 1e-12, "gtol": 1e-10, "maxiter": 200},
    )
    ah_fit = _clamp(float(res_2d.x[0]), *ALPHA_HT_BOUNDS)
    aa_fit = _clamp(float(res_2d.x[1]), *ALPHA_HT_BOUNDS)
    loss_2d = objective_2d(ah_fit, aa_fit)
    if loss_2d < loss_1d - _EPS:
        return ah_fit, aa_fit, "market"
    return alpha_1d, alpha_1d, "market"


def _apply_parameter_residual(
    s: float,
    tau: float,
    rho: float,
    residual: FundamentalResidualInput | None,
) -> tuple[float, float, float, float, float]:
    """
    在对数强度空间 ``(eta_H, eta_A) = (ln lam_H, ln lam_A)`` 施加有界残差。

    - ``d_eta_H = 0.5 * (dt + ds)``，``d_eta_A = 0.5 * (dt - ds)``；
    - ``lam_H = exp(eta_H)``, ``lam_A = exp(eta_A) > 0``（无硬截断折点）。

    返回 ``(lam_h, lam_a, rho_clamped, applied_delta_s, applied_delta_tau)``。
    """
    if residual is None:
        ds = 0.0
        dt = 0.0
    else:
        raw_ds = residual.delta_s + (
            residual.event_delta_s if residual.event_impact_enabled else 0.0
        )
        raw_dt = residual.delta_tau + (
            residual.event_delta_tau if residual.event_impact_enabled else 0.0
        )
        ds = _clamp(raw_ds, -MAX_DELTA_S, MAX_DELTA_S)
        dt = _clamp(raw_dt, -MAX_DELTA_TAU, MAX_DELTA_TAU)
    eta_h = math.log(max(_MIN_LAMBDA, 0.5 * (tau + s))) + 0.5 * (dt + ds)
    eta_a = math.log(max(_MIN_LAMBDA, 0.5 * (tau - s))) + 0.5 * (dt - ds)
    lam_h = math.exp(eta_h)
    lam_a = math.exp(eta_a)
    rho_lo, rho_hi = _dc_rho_bounds(lam_h, lam_a)
    rho_final = _clamp(rho, rho_lo, rho_hi)
    return lam_h, lam_a, rho_final, ds, dt


def _market_kl_loss(
    s_val: float,
    tau_val: float,
    rho_val: float,
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    *,
    overdispersion: float = 0.0,
) -> float:
    """市场族归一化（1X2 / AH / OU）freshness × main-line-distance 加权广义 KL 损失。"""
    lam_h = max(_MIN_LAMBDA, 0.5 * (tau_val + s_val))
    lam_a = max(_MIN_LAMBDA, 0.5 * (tau_val - s_val))
    rho_lo, rho_hi = _dc_rho_bounds(lam_h, lam_a)
    rho_clamped = _clamp(rho_val, rho_lo, rho_hi)
    mat = (
        ScoreMatrix.from_overdispersed(
            lam_h,
            lam_a,
            rho=rho_clamped,
            overdispersion=overdispersion,
            size=MATRIX_SIZE,
        )
        if overdispersion > 0.0
        else ScoreMatrix.from_lambdas(lam_h, lam_a, rho=rho_clamped, size=MATRIX_SIZE)
    )
    loss = 0.0
    if c_1x2 is not None:
        had = mat.had()
        fw_1x2 = _age_weight(c_1x2.max_age_minutes, _TIER_FAMILY_WEIGHT[c_1x2.tier])
        loss += fw_1x2 * _kl_categorical(c_1x2.probs, (had["h"], had["d"], had["a"]))
    loss += _line_family_kl(c_ah, lambda line: _ah_fair_home_prob(mat, line))
    loss += _line_family_kl(c_ou, lambda line: _ou_fair_over_prob(mat, line))
    return loss


def _market_residual_loss(
    s_val: float,
    tau_val: float,
    rho_val: float,
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    *,
    overdispersion: float = 0.0,
) -> float:
    lam_h = max(_MIN_LAMBDA, 0.5 * (tau_val + s_val))
    lam_a = max(_MIN_LAMBDA, 0.5 * (tau_val - s_val))
    rho_lo, rho_hi = _dc_rho_bounds(lam_h, lam_a)
    rho_clamped = _clamp(rho_val, rho_lo, rho_hi)
    mat = (
        ScoreMatrix.from_overdispersed(
            lam_h,
            lam_a,
            rho=rho_clamped,
            overdispersion=overdispersion,
            size=MATRIX_SIZE,
        )
        if overdispersion > 0.0
        else ScoreMatrix.from_lambdas(lam_h, lam_a, rho=rho_clamped, size=MATRIX_SIZE)
    )
    loss = 0.0
    if c_1x2 is not None:
        had = mat.had()
        loss += c_1x2.total_weight * sum(
            (had[k] - p) ** 2 for k, p in zip(("h", "d", "a"), c_1x2.probs, strict=True)
        )
    for item in c_ah:
        loss += (
            item.total_weight * (_ah_fair_home_prob(mat, item.line) - item.prob_a) ** 2
        )
    for item in c_ou:
        loss += (
            item.total_weight * (_ou_fair_over_prob(mat, item.line) - item.prob_a) ** 2
        )
    return loss


def _fit_joint_params(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    rho_prior: float,
    *,
    kappa_prior: float = 0.0,
) -> tuple[float, float, float, float, bool]:
    """在对数强度空间 ``(eta_H, eta_A, ρ)`` 联合反解并导出 ``(s, τ, ρ, fit_rmse)``。"""
    s0, tau0, rho0 = _initial_params(c_1x2, c_ah, c_ou)
    x0 = np.array(
        [
            _clamp(
                math.log(max(_MIN_LAMBDA, 0.5 * (tau0 + s0))),
                _LOG_MIN_LAMBDA,
                _LOG_MAX_LAMBDA,
            ),
            _clamp(
                math.log(max(_MIN_LAMBDA, 0.5 * (tau0 - s0))),
                _LOG_MIN_LAMBDA,
                _LOG_MAX_LAMBDA,
            ),
            rho0,
        ],
        dtype=float,
    )
    n_obs = (3 * c_1x2.total_weight if c_1x2 is not None else 0) + sum(
        q.total_weight for q in (*c_ah, *c_ou)
    )
    log_bounds = (
        (_LOG_MIN_LAMBDA, _LOG_MAX_LAMBDA),
        (_LOG_MIN_LAMBDA, _LOG_MAX_LAMBDA),
        (-_MAX_RHO_ABS, _MAX_RHO_ABS),
    )

    def objective(x: np.ndarray) -> float:
        lam_h = math.exp(float(x[0]))
        lam_a = math.exp(float(x[1]))
        rho_val = float(x[2])
        tau_val = lam_h + lam_a
        s_val = lam_h - lam_a
        penalty = 0.0
        if tau_val < MIN_TOTAL:
            penalty += (MIN_TOTAL - tau_val) ** 2
        elif tau_val > MAX_TOTAL:
            penalty += (tau_val - MAX_TOTAL) ** 2
        if abs(s_val) > MAX_SPREAD:
            penalty += (abs(s_val) - MAX_SPREAD) ** 2
        rho_lo, rho_hi = _dc_rho_bounds(lam_h, lam_a)
        rho_clamped = _clamp(rho_val, rho_lo, rho_hi)
        return (
            _market_kl_loss(
                s_val,
                tau_val,
                rho_clamped,
                c_1x2,
                c_ah,
                c_ou,
                overdispersion=kappa_prior,
            )
            + _RHO_PENALTY * ((rho_clamped - rho_prior) ** 2)
            + 10.0 * penalty
        )

    res = minimize(
        objective,
        x0,
        method="L-BFGS-B",
        bounds=log_bounds,
        options={"ftol": 1e-12, "maxiter": 300},
    )
    lam_h_raw = math.exp(float(res.x[0]))
    lam_a_raw = math.exp(float(res.x[1]))
    s_fit = lam_h_raw - lam_a_raw
    tau_fit = lam_h_raw + lam_a_raw
    r_lo, r_hi = _dc_rho_bounds(lam_h_raw, lam_a_raw)
    rho_fit = _clamp(float(res.x[2]), r_lo, r_hi)
    raw_loss = _market_residual_loss(
        s_fit,
        tau_fit,
        rho_fit,
        c_1x2,
        c_ah,
        c_ou,
        overdispersion=kappa_prior,
    )
    fit_rmse = math.sqrt(max(0.0, raw_loss) / max(_EPS, n_obs))
    return (
        s_fit,
        tau_fit,
        rho_fit,
        fit_rmse,
        bool(res.success) and min(lam_h_raw, lam_a_raw) >= _MIN_LAMBDA,
    )


def _fit_joint_params_4d(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    rho_prior: float,
    kappa_prior: float,
) -> tuple[float, float, float, float, float, bool]:
    """在对数强度空间 ``(eta_H, eta_A, ρ, κ)`` 联合反解有界过离散参数。"""
    s0, tau0, rho0 = _initial_params(c_1x2, c_ah, c_ou)
    x0 = np.array(
        [
            _clamp(
                math.log(max(_MIN_LAMBDA, 0.5 * (tau0 + s0))),
                _LOG_MIN_LAMBDA,
                _LOG_MAX_LAMBDA,
            ),
            _clamp(
                math.log(max(_MIN_LAMBDA, 0.5 * (tau0 - s0))),
                _LOG_MIN_LAMBDA,
                _LOG_MAX_LAMBDA,
            ),
            rho0,
            _clamp(kappa_prior, 0.0, MAX_KAPPA),
        ],
        dtype=float,
    )
    n_obs = (3 * c_1x2.total_weight if c_1x2 is not None else 0) + sum(
        q.total_weight for q in (*c_ah, *c_ou)
    )
    log_bounds = (
        (_LOG_MIN_LAMBDA, _LOG_MAX_LAMBDA),
        (_LOG_MIN_LAMBDA, _LOG_MAX_LAMBDA),
        (-_MAX_RHO_ABS, _MAX_RHO_ABS),
        (0.0, MAX_KAPPA),
    )

    def objective(x: np.ndarray) -> float:
        lam_h = math.exp(float(x[0]))
        lam_a = math.exp(float(x[1]))
        rho_val = float(x[2])
        kappa_val = _clamp(float(x[3]), 0.0, MAX_KAPPA)
        tau_val = lam_h + lam_a
        s_val = lam_h - lam_a
        penalty = 0.0
        if tau_val < MIN_TOTAL:
            penalty += (MIN_TOTAL - tau_val) ** 2
        elif tau_val > MAX_TOTAL:
            penalty += (tau_val - MAX_TOTAL) ** 2
        if abs(s_val) > MAX_SPREAD:
            penalty += (abs(s_val) - MAX_SPREAD) ** 2
        rho_lo, rho_hi = _dc_rho_bounds(lam_h, lam_a)
        rho_clamped = _clamp(rho_val, rho_lo, rho_hi)
        return (
            _market_kl_loss(
                s_val,
                tau_val,
                rho_clamped,
                c_1x2,
                c_ah,
                c_ou,
                overdispersion=kappa_val,
            )
            + _RHO_PENALTY * ((rho_clamped - rho_prior) ** 2)
            + _KAPPA_PENALTY * ((kappa_val - kappa_prior) ** 2)
            + 10.0 * penalty
        )

    res = minimize(
        objective,
        x0,
        method="L-BFGS-B",
        bounds=log_bounds,
        options={"ftol": 1e-12, "maxiter": 400},
    )
    lam_h_raw = math.exp(float(res.x[0]))
    lam_a_raw = math.exp(float(res.x[1]))
    s_fit = lam_h_raw - lam_a_raw
    tau_fit = lam_h_raw + lam_a_raw
    r_lo, r_hi = _dc_rho_bounds(lam_h_raw, lam_a_raw)
    rho_fit = _clamp(float(res.x[2]), r_lo, r_hi)
    kappa_fit = _clamp(float(res.x[3]), 0.0, MAX_KAPPA)
    raw_loss = _market_residual_loss(
        s_fit,
        tau_fit,
        rho_fit,
        c_1x2,
        c_ah,
        c_ou,
        overdispersion=kappa_fit,
    )
    fit_rmse = math.sqrt(max(0.0, raw_loss) / max(_EPS, n_obs))
    return (
        s_fit,
        tau_fit,
        rho_fit,
        kappa_fit,
        fit_rmse,
        bool(res.success) and min(lam_h_raw, lam_a_raw) >= _MIN_LAMBDA,
    )


def _build_constraints(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
) -> tuple[Constraint, ...]:
    constraints: list[Constraint] = []
    if c_1x2 is not None:
        constraints.extend(
            [
                Constraint("home", 0.0, c_1x2.probs[0]),
                Constraint("away", 0.0, c_1x2.probs[2]),
            ]
        )
    constraints.extend(Constraint("ah", q.line, q.prob_a) for q in c_ah)
    constraints.extend(Constraint("ou", q.line, q.prob_a) for q in c_ou)
    return tuple(constraints)


def _can_free_fit_kappa(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    max_age_minutes: float,
) -> bool:
    if (
        c_1x2 is None
        or c_1x2.tier == "soft_only"
        or c_1x2.max_age_minutes > max_age_minutes
    ):
        return False
    sharp_ah = [it for it in c_ah if it.tier != "soft_only"]
    sharp_ou = [it for it in c_ou if it.tier != "soft_only"]
    # Need >= 2 distinct lines within the same family (OU or AH) to observe
    # dispersion/curvature rather than merely cross-checking one mean per family.
    return len(sharp_ah) + len(sharp_ou) >= 2 and (  # noqa: PLR2004
        len(sharp_ou) >= 2 or len(sharp_ah) >= 2  # noqa: PLR2004
    )


def _compute_kernel_sigma(  # noqa: PLR0913 显式赛事流动性分层与开球时距参数
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    overall_tier: AnchorTier,
    fit_rmse: float,
    *,
    competition_tier: CompetitionLiquidityTier = "tier1",
    kickoff_utc: datetime | None = None,
    cutoff: datetime | None = None,
) -> tuple[float, float, float]:
    dispersions = ([c_1x2.dispersion] if c_1x2 is not None else []) + [
        it.dispersion for it in (*c_ah, *c_ou)
    ]
    ages = ([c_1x2.max_age_minutes] if c_1x2 is not None else []) + [
        it.max_age_minutes for it in (*c_ah, *c_ou)
    ]
    mean_disp = sum(dispersions) / len(dispersions) if dispersions else 0.0
    max_age = max(ages) if ages else 0.0
    n_main_dims = int(c_1x2 is not None) + int(bool(c_ah)) + int(bool(c_ou))
    horizon_add = 0.0
    if kickoff_utc is not None and cutoff is not None:
        ko_utc = _require_aware_utc(kickoff_utc, "kickoff_utc")
        hours_out = max(0.0, (ko_utc - cutoff).total_seconds() / 3600.0)
        if hours_out > 6.0:  # noqa: PLR2004
            horizon_add = min(0.008, (hours_out - 6.0) / 48.0 * 0.008)
    raw_sigma = (
        _TIER_SIGMA_BASE[overall_tier]
        + 0.006 * max(0, 3 - n_main_dims)
        + mean_disp
        + 0.012 * min(max_age, 360.0) / 180.0
        + 0.8 * fit_rmse
        + horizon_add
    )
    sigma_p = _clamp(
        raw_sigma * COMPETITION_SIGMA_MULTIPLIER[competition_tier],
        0.005,
        0.25,
    )
    return sigma_p, mean_disp, max_age


_ALR_PROB_FLOOR = 1e-9


def _alr_from_simplex(probs: tuple[float, float, float]) -> tuple[float, float]:
    """Map 1X2 simplex probability vector to 2D ALR coordinates (Draw reference)."""
    c0 = max(probs[0], _ALR_PROB_FLOOR)
    c1 = max(probs[1], _ALR_PROB_FLOOR)
    c2 = max(probs[2], _ALR_PROB_FLOOR)
    total = c0 + c1 + c2
    p_h, p_d, p_a = c0 / total, c1 / total, c2 / total
    return math.log(p_h / p_d), math.log(p_a / p_d)


def _softmax_from_alr(theta: tuple[float, float]) -> tuple[float, float, float]:
    """Numerically stable inverse ALR mapping from R^2 back to the 1X2 simplex."""
    t1, t2 = theta
    shift = max(t1, 0.0, t2)
    e_h = math.exp(t1 - shift)
    e_d = math.exp(-shift)
    e_a = math.exp(t2 - shift)
    total = e_h + e_d + e_a
    return e_h / total, e_d / total, e_a / total


def _alr_kalman_step(
    theta: tuple[float, float],
    cov: tuple[float, float, float, float],
    probs: tuple[float, float, float],
    *,
    dt_min: float,
    meas_var: float,
) -> tuple[tuple[float, float], tuple[float, float, float, float]]:
    """Single 2D ALR predict + radial soft-thresholding deadband Kalman update."""
    t1, t2 = theta
    p00, p01, p10, p11 = cov
    q_dt = _NOWCAST_PROCESS_VAR_PER_MIN * max(0.0, dt_min)
    pp00, pp01, pp10, pp11 = p00 + q_dt, p01, p10, p11 + q_dt
    z1, z2 = _alr_from_simplex(probs)
    nu1, nu2 = z1 - t1, z2 - t2
    norm = math.hypot(nu1, nu2)
    if norm <= _NOWCAST_DEADBAND_LOGIT:
        return (t1, t2), (pp00, pp01, pp10, pp11)

    scale = (norm - _NOWCAST_DEADBAND_LOGIT) / norm
    ne1, ne2 = scale * nu1, scale * nu2
    s00, s01, s10, s11 = pp00 + meas_var, pp01, pp10, pp11 + meas_var
    inv_det = 1.0 / (s00 * s11 - s01 * s10)
    si00, si01, si10, si11 = (
        s11 * inv_det,
        -s01 * inv_det,
        -s10 * inv_det,
        s00 * inv_det,
    )
    k00 = pp00 * si00 + pp01 * si10
    k01 = pp00 * si01 + pp01 * si11
    k10 = pp10 * si00 + pp11 * si10
    k11 = pp10 * si01 + pp11 * si11
    new_theta = (t1 + k00 * ne1 + k01 * ne2, t2 + k10 * ne1 + k11 * ne2)
    np00 = (1.0 - k00) * pp00 - k01 * pp10
    np01 = (1.0 - k00) * pp01 - k01 * pp11
    np10 = -k10 * pp00 + (1.0 - k11) * pp10
    np11 = -k10 * pp01 + (1.0 - k11) * pp11
    sym = 0.5 * (np01 + np10)
    return new_theta, (np00, sym, sym, np11)


def _kalman_alr_1x2_filter(
    events: Sequence[tuple[datetime, AnchorTier, tuple[float, float, float]]],
) -> tuple[
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[int, int, int],
    tuple[int, int, int],
]:
    """2D ALR simplex radial-deadband Kalman filter over sharp 1X2 quotes."""
    ordered = sorted(events, key=lambda item: (item[0], _SHARP_FAMILY_ORDER[item[1]]))
    t0, fam0, p0 = ordered[0]
    theta = _alr_from_simplex(p0)
    r0 = _NOWCAST_MEAS_VAR[fam0]
    cov = (r0, 0.0, 0.0, r0)
    t_prev = t0
    traj: list[tuple[datetime, tuple[float, float, float]]] = [
        (t0, _softmax_from_alr(theta))
    ]
    fam_stats: dict[AnchorTier, list[tuple[datetime, tuple[float, float, float]]]] = {
        fam0: [(t0, p0)]
    }

    for obs, fam, probs in ordered[1:]:
        theta, cov = _alr_kalman_step(
            theta,
            cov,
            probs,
            dt_min=(obs - t_prev).total_seconds() / 60.0,
            meas_var=_NOWCAST_MEAS_VAR[fam],
        )
        t_prev = obs
        traj.append((obs, _softmax_from_alr(theta)))
        fam_stats.setdefault(fam, []).append((obs, probs))

    t_end, p_end = traj[-1]
    t_base, p_base = traj[0]
    for ts, prob_val in traj:
        if (t_end - ts).total_seconds() >= 900.0:  # noqa: PLR2004
            t_base, p_base = ts, prob_val
        else:
            break
    elapsed_min = max(15.0, (t_end - t_base).total_seconds() / 60.0)
    factor = 100.0 * (15.0 / elapsed_min)
    vels = (
        (p_end[0] - p_base[0]) * factor,
        (p_end[1] - p_base[1]) * factor,
        (p_end[2] - p_base[2]) * factor,
    )

    sync_pos = [0, 0, 0]
    sync_neg = [0, 0, 0]
    for series in fam_stats.values():
        if len(series) < 2:  # noqa: PLR2004
            continue
        for idx in range(3):
            delta = series[-1][1][idx] - series[0][1][idx]
            if delta >= _NOWCAST_SYNC_MIN_PP:
                sync_pos[idx] += 1
            elif delta <= -_NOWCAST_SYNC_MIN_PP:
                sync_neg[idx] += 1
    return (
        p_end,
        vels,
        (sync_pos[0], sync_pos[1], sync_pos[2]),
        (sync_neg[0], sync_neg[1], sync_neg[2]),
    )


def _kalman_deadband_filter(
    events: Sequence[tuple[datetime, AnchorTier, float]],
) -> tuple[float, float, int, int]:
    """Friction-deadband Kalman filter in log-odds space over sharp quotes."""
    ordered = sorted(events, key=lambda item: (item[0], _SHARP_FAMILY_ORDER[item[1]]))
    t0, fam0, p0 = ordered[0]
    theta = _logit(p0)
    var = _NOWCAST_MEAS_VAR[fam0]
    t_prev = t0
    traj: list[tuple[datetime, float]] = [(t0, _sigmoid(theta))]
    fam_stats: dict[AnchorTier, list[tuple[datetime, float]]] = {fam0: [(t0, p0)]}

    for obs, fam, prob in ordered[1:]:
        dt_min = max(0.0, (obs - t_prev).total_seconds() / 60.0)
        var_pred = var + _NOWCAST_PROCESS_VAR_PER_MIN * dt_min
        nu = _logit(prob) - theta
        if abs(nu) <= _NOWCAST_DEADBAND_LOGIT:
            var = var_pred
        else:
            nu_eff = math.copysign(abs(nu) - _NOWCAST_DEADBAND_LOGIT, nu)
            gain = var_pred / (var_pred + _NOWCAST_MEAS_VAR[fam])
            theta += gain * nu_eff
            var = (1.0 - gain) * var_pred
        t_prev = obs
        traj.append((obs, _sigmoid(theta)))
        fam_stats.setdefault(fam, []).append((obs, prob))

    t_end, p_end = traj[-1]
    t_base, p_base = traj[0]
    for ts, prob_val in traj:
        if (t_end - ts).total_seconds() >= 900.0:  # noqa: PLR2004
            t_base, p_base = ts, prob_val
        else:
            break
    elapsed_min = max(15.0, (t_end - t_base).total_seconds() / 60.0)
    vel_pp_15m = (p_end - p_base) * 100.0 * (15.0 / elapsed_min)

    sync_pos = 0
    sync_neg = 0
    for series in fam_stats.values():
        delta = series[-1][1] - series[0][1] if len(series) >= 2 else 0.0  # noqa: PLR2004
        if delta >= _NOWCAST_SYNC_MIN_PP:
            sync_pos += 1
        elif delta <= -_NOWCAST_SYNC_MIN_PP:
            sync_neg += 1
    return p_end, vel_pp_15m, sync_pos, sync_neg


def _collect_sharp_1x2_events(
    quotes: Sequence[Book1X2Quote],
    window_start: datetime,
    cutoff: datetime,
) -> tuple[
    list[tuple[datetime, AnchorTier, tuple[float, float, float]]],
    int,
]:
    filtered_future = 0
    events: list[tuple[datetime, AnchorTier, tuple[float, float, float]]] = []
    for q in quotes:
        obs = _require_aware_utc(q.observed_at, "Book1X2Quote.observed_at")
        if obs > cutoff:
            filtered_future += 1
            continue
        if obs < window_start or not (
            _is_valid_odds(q.home_odds)
            and _is_valid_odds(q.draw_odds)
            and _is_valid_odds(q.away_odds)
        ):
            continue
        classified = _classify_bookmaker(
            q.bookmaker_id, SHARP_1X2_WEIGHTS, allow_soft_fallback=False
        )
        if classified is None:
            continue
        tier, _ = classified
        probs = shin_implied((q.home_odds, q.draw_odds, q.away_odds))
        events.append((obs, tier, (probs[0], probs[1], probs[2])))
    return events, filtered_future


def _model_line_win_prob(
    lam_home: float,
    lam_away: float,
    line: float,
    *,
    kind: Literal["ah", "ou"],
    rho: float = 0.0,
    kappa: float = 0.0,
) -> float:
    """Break-even win prob ``W / (1 - P_push)`` on quarter/half/integer lines."""
    matrix = (
        ScoreMatrix.from_overdispersed(
            lam_home, lam_away, rho=rho, overdispersion=kappa, size=MATRIX_SIZE
        )
        if kappa > 0.0
        else ScoreMatrix.from_lambdas(lam_home, lam_away, rho=rho, size=MATRIX_SIZE)
    )
    shift = 0.25 if abs(round(line * 4) % 2) == 1 else 0.0
    sublines = (line - shift, line + shift) if shift > 0.0 else (line,)
    total_win = 0.0
    total_push = 0.0
    for ln in sublines:
        win = 0.0
        push = 0.0
        for h, row in enumerate(matrix.grid):
            for a, p in enumerate(row):
                margin = (h - a + ln) if kind == "ah" else (h + a - ln)
                if margin > 1e-9:  # noqa: PLR2004
                    win += p
                elif abs(margin) <= 1e-9:  # noqa: PLR2004
                    push += p
        total_win += win
        total_push += push
    n = float(len(sublines))
    denom = max(_EPS, 1.0 - total_push / n)
    return _clamp((total_win / n) / denom, 1e-6, 1.0 - 1e-6)


def _project_line_prob_to_anchor(  # noqa: PLR0913 - explicit line projection inputs
    prob_at_line: float,
    line: float,
    anchor_line: float,
    *,
    kind: Literal["ah", "ou"],
    base_lam_home: float,
    base_lam_away: float,
    rho: float = 0.0,
    kappa: float = 0.0,
) -> float:
    """
    Project a de-vigged quote probability at ``line`` onto ``anchor_line``.

    Solves the 1-D intensity shift (spread ``s`` for AH, total ``tau`` for OU)
    matching ``prob_at_line`` at ``line``, then evaluates the equivalent
    probability at ``anchor_line``. Exact identity when ``line == anchor_line``.
    """
    if abs(line - anchor_line) < _QUARTER_LINE_TOL:
        return prob_at_line
    target = _clamp(prob_at_line, 1e-5, 1.0 - 1e-5)
    base_tau = max(MIN_TOTAL, min(MAX_TOTAL, base_lam_home + base_lam_away))
    if kind == "ah":

        def _err_ah(spread: float) -> float:
            lh = max(MIN_RATE, 0.5 * (base_tau + spread))
            la = max(MIN_RATE, 0.5 * (base_tau - spread))
            return (
                _model_line_win_prob(lh, la, line, kind="ah", rho=rho, kappa=kappa)
                - target
            ) ** 2

        res = minimize_scalar(
            _err_ah, bounds=(-MAX_SPREAD, MAX_SPREAD), method="bounded"
        )
        best_s = float(res.x)
        lh = max(MIN_RATE, 0.5 * (base_tau + best_s))
        la = max(MIN_RATE, 0.5 * (base_tau - best_s))
        return _model_line_win_prob(
            lh, la, anchor_line, kind="ah", rho=rho, kappa=kappa
        )

    share_h = _clamp(base_lam_home / max(_EPS, base_lam_home + base_lam_away), 0.1, 0.9)

    def _err_ou(tau: float) -> float:
        lh = max(MIN_RATE, tau * share_h)
        la = max(MIN_RATE, tau * (1.0 - share_h))
        return (
            _model_line_win_prob(lh, la, line, kind="ou", rho=rho, kappa=kappa) - target
        ) ** 2

    res = minimize_scalar(_err_ou, bounds=(MIN_TOTAL, MAX_TOTAL), method="bounded")
    best_tau = float(res.x)
    lh = max(MIN_RATE, best_tau * share_h)
    la = max(MIN_RATE, best_tau * (1.0 - share_h))
    return _model_line_win_prob(lh, la, anchor_line, kind="ou", rho=rho, kappa=kappa)


def _collect_sharp_line_events(  # noqa: PLR0913 - explicit cross-line projection params
    quotes: Sequence[BookLineQuote],
    window_start: datetime,
    cutoff: datetime,
    *,
    kind: Literal["ah", "ou"] = "ah",
    lam_home: float | None = None,
    lam_away: float | None = None,
    rho: float = 0.0,
    kappa: float = 0.0,
) -> tuple[list[tuple[datetime, AnchorTier, float]], int]:
    """Collect 60m sharp line events projected onto the latest primary anchor line."""
    filtered_future = 0
    raw_events: list[tuple[datetime, AnchorTier, float, float]] = []
    for q in quotes:
        obs = _require_aware_utc(q.observed_at, "BookLineQuote.observed_at")
        if obs > cutoff:
            filtered_future += 1
            continue
        if obs < window_start or not (
            math.isfinite(q.line)
            and abs(q.line) < MATRIX_SIZE - 1
            and abs(q.line * 4 - round(q.line * 4)) < _QUARTER_LINE_TOL
            and _is_valid_odds(q.side_a_odds)
            and _is_valid_odds(q.side_b_odds)
        ):
            continue
        classified = _classify_bookmaker(
            q.bookmaker_id, SHARP_AH_OU_WEIGHTS, allow_soft_fallback=False
        )
        if classified is None:
            continue
        tier, _ = classified
        prob_a = power_implied((q.side_a_odds, q.side_b_odds))[0]
        raw_events.append((obs, tier, round(q.line, 4), prob_a))
    if not raw_events:
        return [], filtered_future
    distinct_lines = {ln for _, _, ln, _ in raw_events}
    if len(distinct_lines) == 1:
        return [(obs, tier, prob) for obs, tier, _, prob in raw_events], filtered_future
    # Anchor to the latest primary sharp line (tie-break: highest tier, closest to 0.5).
    latest_item = max(
        raw_events,
        key=lambda item: (item[0], -_SHARP_FAMILY_ORDER[item[1]], -abs(item[3] - 0.5)),
    )
    anchor_line = latest_item[2]
    base_lh = lam_home if (lam_home is not None and lam_home > 0.0) else 1.45
    base_la = lam_away if (lam_away is not None and lam_away > 0.0) else 1.20
    projected = [
        (
            obs,
            tier,
            _project_line_prob_to_anchor(
                prob,
                ln,
                anchor_line,
                kind=kind,
                base_lam_home=base_lh,
                base_lam_away=base_la,
                rho=rho,
                kappa=kappa,
            ),
        )
        for obs, tier, ln, prob in raw_events
    ]
    return projected, filtered_future


def run_sharp_nowcaster(  # noqa: PLR0913 - optional baseline kernel params for jump projection
    quotes_1x2: Sequence[Book1X2Quote],
    quotes_ah: Sequence[BookLineQuote] = (),
    quotes_ou: Sequence[BookLineQuote] = (),
    *,
    cutoff: datetime,
    window_minutes: float = 60.0,
    lam_home: float | None = None,
    lam_away: float | None = None,
    rho: float = 0.0,
    kappa: float = 0.0,
) -> SharpNowcastResult:
    """Run friction-deadband log-odds Kalman filter across 3 sharp book families."""
    cut_utc = _require_aware_utc(cutoff, "cutoff")
    if not math.isfinite(window_minutes) or window_minutes <= 0.0:
        raise ValueError(f"window_minutes 必须为正有限数: {window_minutes}")
    window_start = cut_utc - timedelta(minutes=window_minutes)

    ev_1x2, f_1x2 = _collect_sharp_1x2_events(quotes_1x2, window_start, cut_utc)
    ev_ah, f_ah = _collect_sharp_line_events(
        quotes_ah,
        window_start,
        cut_utc,
        kind="ah",
        lam_home=lam_home,
        lam_away=lam_away,
        rho=rho,
        kappa=kappa,
    )
    ev_ou, f_ou = _collect_sharp_line_events(
        quotes_ou,
        window_start,
        cut_utc,
        kind="ou",
        lam_home=lam_home,
        lam_away=lam_away,
        rho=rho,
        kappa=kappa,
    )

    active_set = {item[1] for item in (*ev_1x2, *ev_ah, *ev_ou)}
    active_families = tuple(sorted(active_set, key=lambda t: _SHARP_FAMILY_ORDER[t]))
    velocities: dict[str, float] = {}
    sync_by_channel: list[tuple[float, int, int]] = []

    latent_1x2: dict[str, float] | None = None
    if ev_1x2:
        p_end_1x2, vels_1x2, sync_pos_1x2, sync_neg_1x2 = _kalman_alr_1x2_filter(ev_1x2)
        latent_1x2 = {"h": p_end_1x2[0], "d": p_end_1x2[1], "a": p_end_1x2[2]}
        velocities["1x2_h"] = vels_1x2[0]
        velocities["1x2_d"] = vels_1x2[1]
        velocities["1x2_a"] = vels_1x2[2]
        for idx in range(3):
            sync_by_channel.append(
                (vels_1x2[idx], sync_pos_1x2[idx], sync_neg_1x2[idx])
            )

    latent_ah: float | None = None
    if ev_ah:
        latent_ah, vah, pah, nah = _kalman_deadband_filter(ev_ah)
        velocities["ah"] = round(vah, 6)
        sync_by_channel.append((vah, pah, nah))

    latent_ou: float | None = None
    if ev_ou:
        latent_ou, vou, pou, nou = _kalman_deadband_filter(ev_ou)
        velocities["ou"] = round(vou, 6)
        sync_by_channel.append((vou, pou, nou))

    max_abs_vel = max((abs(v) for v in velocities.values()), default=0.0)
    sync_count = max(
        (
            pos if vel > 0.0 else (neg if vel < 0.0 else 0)
            for vel, pos, neg in sync_by_channel
        ),
        default=0,
    )

    return SharpNowcastResult(
        latent_prob_1x2=latent_1x2,
        latent_ah_prob=round(latent_ah, 6) if latent_ah is not None else None,
        latent_ou_prob=round(latent_ou, 6) if latent_ou is not None else None,
        sharp_velocity_pp_per_15m=velocities,
        max_abs_velocity_pp_per_15m=round(max_abs_vel, 6),
        synchronous_sharp_count=sync_count,
        active_sharp_families=active_families,
        filtered_future_quotes=f_1x2 + f_ah + f_ou,
    )


def _fit_kernel_params(
    c_1x2: _Consensus1X2 | None,
    c_ah: Sequence[_ConsensusLine],
    c_ou: Sequence[_ConsensusLine],
    constraints: tuple[Constraint, ...],
    *,
    rho_prior: float,
    kappa_prior: float,
    policy: IdentificationPolicy,
) -> tuple[float, float, float, float, bool, float, KappaSource, bool]:
    """Fit 4D (s, tau, rho, kappa) when well-conditioned, else 3D with fixed kappa."""
    if _can_free_fit_kappa(c_1x2, c_ah, c_ou, policy.max_age_minutes):
        s4, tau4, rho4, k4, rmse4, conv4 = _fit_joint_params_4d(
            c_1x2, c_ah, c_ou, rho_prior, kappa_prior
        )
        lam_h4 = max(_MIN_LAMBDA, 0.5 * (tau4 + s4))
        lam_a4 = max(_MIN_LAMBDA, 0.5 * (tau4 - s4))
        rank4, cond4 = Identification(
            constraints,
            lam_h4,
            lam_a4,
            rho4,
            None,
            rmse4,
            0.0,
            conv4,
            policy,
            overdispersion=k4,
            free_overdispersion=True,
        ).jacobian
        if (
            rank4 == 4  # noqa: PLR2004
            and cond4 is not None
            and cond4 <= policy.max_condition
        ):
            return s4, tau4, rho4, rmse4, conv4, k4, "market", True
    s_fit, tau_fit, rho_fit, fit_rmse, converged = _fit_joint_params(
        c_1x2, c_ah, c_ou, rho_prior, kappa_prior=kappa_prior
    )
    return s_fit, tau_fit, rho_fit, fit_rmse, converged, kappa_prior, "prior", False


def solve_pricing_kernel(
    bundle: MarketQuotesBundle,
    *,
    residual: FundamentalResidualInput | None = None,
    allow_soft_fallback: bool = False,
) -> PricingKernelResult | None:
    """
    联合去水反解 ``(s, τ, ρ, α_HT, σ_p)`` 并生成边际闭合 ``ScoreMatrix``。

    无有效 PIT 尖锐报价（且未允许软书商兜底）时返回 ``None``。
    """
    decision_utc = _require_aware_utc(bundle.decision_clock, "decision_clock")
    cutoff = (
        min(decision_utc, _require_aware_utc(bundle.salestop_utc, "salestop_utc"))
        if bundle.salestop_utc is not None
        else decision_utc
    )
    c_1x2 = _build_1x2_consensus(
        bundle.quotes_1x2,
        cutoff,
        allow_soft_fallback=allow_soft_fallback,
        correlations=bundle.correlations,
    )
    c_ah, f_ah = _build_line_consensus(
        bundle.quotes_ah,
        cutoff,
        allow_soft_fallback=allow_soft_fallback,
        max_age=bundle.identification_policy.max_age_minutes,
        correlations=bundle.correlations,
    )
    c_ou, f_ou = _build_line_consensus(
        bundle.quotes_ou,
        cutoff,
        allow_soft_fallback=allow_soft_fallback,
        max_age=bundle.identification_policy.max_age_minutes,
        correlations=bundle.correlations,
    )
    c_ht_ah, f_ht_ah = _build_line_consensus(
        bundle.quotes_ht_ah,
        cutoff,
        allow_soft_fallback=allow_soft_fallback,
        max_age=bundle.identification_policy.max_age_minutes,
        correlations=bundle.correlations,
    )
    c_ht_ou, f_ht_ou = _build_line_consensus(
        bundle.quotes_ht_ou,
        cutoff,
        allow_soft_fallback=allow_soft_fallback,
        max_age=bundle.identification_policy.max_age_minutes,
        correlations=bundle.correlations,
    )
    filtered_future = (
        (c_1x2.filtered_future if c_1x2 is not None else 0)
        + f_ah
        + f_ou
        + f_ht_ah
        + f_ht_ou
    )
    # 跨维度尖锐隔离：任一主维度存在尖锐锚时，丢弃软书商兜底维度以免污染拟合
    any_sharp = (
        (c_1x2 is not None and c_1x2.tier != "soft_only")
        or any(it.tier != "soft_only" for it in c_ah)
        or any(it.tier != "soft_only" for it in c_ou)
    )
    if any_sharp:
        if c_1x2 is not None and c_1x2.tier == "soft_only":
            c_1x2 = None
        c_ah = [it for it in c_ah if it.tier != "soft_only"]
        c_ou = [it for it in c_ou if it.tier != "soft_only"]

    # 半场锚硬门禁：无新鲜尖锐半场锚时一律剥离软书商 HT 报价
    # （含 allow_soft_fallback=True）；软书商 HT 严禁解锁 HAFU 可识别性。
    c_ht_ah = [it for it in c_ht_ah if it.tier != "soft_only"]
    c_ht_ou = [it for it in c_ht_ou if it.tier != "soft_only"]

    if c_1x2 is None and not c_ah and not c_ou:
        return None

    prior = bundle.prior
    init_total = _initial_params(c_1x2, c_ah, c_ou)[1]
    rho0 = prior.at(bundle.league, init_total, cutoff) if prior else 0.0
    kappa_prior = bundle.kappa_prior
    kappa0 = (
        kappa_prior.at(bundle.league, init_total, cutoff)
        if kappa_prior is not None
        else 0.0
    )
    constraints = _build_constraints(c_1x2, c_ah, c_ou)
    (
        s_fit,
        tau_fit,
        rho_fit,
        fit_rmse,
        converged,
        kappa_final,
        kappa_source,
        free_overdispersion,
    ) = _fit_kernel_params(
        c_1x2,
        c_ah,
        c_ou,
        constraints,
        rho_prior=rho0,
        kappa_prior=kappa0,
        policy=bundle.identification_policy,
    )
    if (
        residual is not None
        and residual.source == "weather"
        and any(q.tier != "soft_only" for q in c_ou)
    ):
        residual = replace(residual, delta_tau=0.0)
    # 施加有界参数空间残差后再生成单一 canonical ScoreMatrix
    lam_h, lam_a, rho_final, applied_ds, applied_dt = _apply_parameter_residual(
        s_fit, tau_fit, rho_fit, residual
    )
    matrix = ScoreMatrix.from_overdispersed(
        lam_h,
        lam_a,
        rho=rho_final,
        overdispersion=kappa_final,
        size=MATRIX_SIZE,
    )
    alpha_ht_home, alpha_ht_away, ht_source = _invert_alpha_ht(
        lam_h, lam_a, c_ht_ah, c_ht_ou, bundle.prior_alpha_ht
    )
    alpha_ht = (alpha_ht_home * lam_h + alpha_ht_away * lam_a) / max(
        _EPS, lam_h + lam_a
    )
    dims = tuple(
        d
        for d, ok in (
            ("1x2", c_1x2 is not None),
            ("ah", bool(c_ah)),
            ("ou", bool(c_ou)),
            ("ht", ht_source == "market"),
        )
        if ok
    )
    tier_1x2: AnchorTier = c_1x2.tier if c_1x2 is not None else "none"
    tier_ah_ou = _best_tier([it.tier for it in (*c_ah, *c_ou)])
    overall_tier = _best_tier([t for t in (tier_1x2, tier_ah_ou) if t != "none"])
    sigma_p, mean_disp, max_age = _compute_kernel_sigma(
        c_1x2,
        c_ah,
        c_ou,
        overall_tier,
        fit_rmse,
        competition_tier=bundle.competition_tier,
        kickoff_utc=bundle.kickoff_utc,
        cutoff=cutoff,
    )
    n_eff_vals = ([c_1x2.n_eff] if c_1x2 is not None else []) + [
        it.n_eff for it in (*c_ah, *c_ou)
    ]
    n_eff = max(n_eff_vals) if n_eff_vals else 0.0
    nowcast = run_sharp_nowcaster(
        bundle.quotes_1x2,
        bundle.quotes_ah,
        bundle.quotes_ou,
        cutoff=cutoff,
        lam_home=lam_h,
        lam_away=lam_a,
        rho=rho_final,
        kappa=kappa_final,
    )
    return PricingKernelResult(
        identification=Identification(
            constraints,
            lam_h,
            lam_a,
            rho_final,
            round(alpha_ht, 6) if ht_source == "market" else None,
            fit_rmse,
            max_age,
            converged,
            bundle.identification_policy,
            overdispersion=kappa_final,
            free_overdispersion=free_overdispersion,
        ),
        rho_prior_version=prior.version if prior else None,
        n_eff=round(n_eff, 6),
        kappa=round(kappa_final, 6),
        kappa_source=kappa_source,
        kappa_prior_version=kappa_prior.version if kappa_prior else None,
        nowcast=nowcast,
        fixture_key=bundle.fixture_key,
        effective_cutoff=cutoff,
        # 由最终截断后 (lam_h, lam_a) 回导，保证 s/tau 与 λ 恒自洽
        s=round(lam_h - lam_a, 6),
        tau=round(lam_h + lam_a, 6),
        rho=round(rho_final, 6),
        alpha_ht=round(alpha_ht, 6),
        alpha_ht_home=round(alpha_ht_home, 6),
        alpha_ht_away=round(alpha_ht_away, 6),
        ht_source=ht_source,
        lam_home=round(lam_h, 6),
        lam_away=round(lam_a, 6),
        sigma_p=round(sigma_p, 6),
        anchor_tier=overall_tier,
        anchor_1x2_tier=tier_1x2,
        anchor_ah_ou_tier=tier_ah_ou,
        market_dims=dims,
        fit_rmse=round(fit_rmse, 6),
        cross_book_dispersion=round(mean_disp, 6),
        max_quote_age_minutes=round(max_age, 2),
        applied_delta_s=round(applied_ds, 6),
        applied_delta_tau=round(applied_dt, 6),
        filtered_future_quotes=filtered_future,
        matrix=matrix,
        consensus_1x2=(
            {"h": c_1x2.probs[0], "d": c_1x2.probs[1], "a": c_1x2.probs[2]}
            if c_1x2 is not None
            else None
        ),
        competition_tier=bundle.competition_tier,
    )


def market_sigma(base_sigma: float, market_code: str) -> float:
    """按玩法尾部方差缩放不确定度 ``σ_p``（CRS/TTG/HAFU 自动放大）。"""
    scale_map = {
        "had": 1.0,
        "hhad": 1.0,
        "ttg": 1.35,
        "hafu": 1.55,
        "crs": 1.90,
    }
    scale = scale_map.get(market_code, 1.25)
    floor_add = 0.010 if market_code == "crs" else 0.0
    return min(0.25, max(0.005, base_sigma * scale + floor_add))


def hhad_with_skellam(
    result: PricingKernelResult,
    goal_line: float,
    *,
    skellam_artifact: SkellamHhadArtifact | None = None,
    supremacy: float | None = None,
    ou_line: float | None = None,
) -> HhadComparison:
    """
    并行运行 Skellam 整数让球线校准臂并与 canonical ``ScoreMatrix.hhad`` 对照。

    绝不做两个概率网格的线性混合（Rule R4）。
    """
    matrix_probs = result.matrix.hhad(goal_line)
    sk_arr = skellam_three_way(
        np.array([result.matrix.lam_home]),
        np.array([result.matrix.lam_away]),
        np.array([goal_line]),
    )[0]
    skellam_probs = {
        "h": float(sk_arr[0]),
        "d": float(sk_arr[1]),
        "a": float(sk_arr[2]),
    }
    artifact_probs = (
        skellam_artifact.predict_hhad(supremacy, ou_line, goal_line)
        if skellam_artifact is not None
        else None
    )
    ref = artifact_probs if artifact_probs is not None else skellam_probs
    max_diff = max(abs(matrix_probs[k] - ref[k]) for k in ("h", "d", "a"))
    return HhadComparison(
        goal_line=goal_line,
        matrix_probs=matrix_probs,
        skellam_probs=skellam_probs,
        artifact_probs=artifact_probs,
        max_abs_diff=round(max_diff, 6),
    )


def apply_bounded_logit_offset(
    base_probs: dict[str, float],
    delta_logits: dict[str, float],
    *,
    max_abs_delta: float = 0.35,
) -> dict[str, float]:
    """以市场隐含概率对数几率为基准偏移量（Logit-Offset）施加有界残差。"""
    keys = tuple(base_probs.keys())
    logits = [
        math.log(max(base_probs[k], _EPS))
        + _clamp(delta_logits.get(k, 0.0), -max_abs_delta, max_abs_delta)
        for k in keys
    ]
    top = max(logits)
    exps = [math.exp(v - top) for v in logits]
    scale = sum(exps)
    return {k: e / scale for k, e in zip(keys, exps, strict=True)}


def batch_pricing_coverage(
    bundles: Sequence[MarketQuotesBundle],
    *,
    allow_soft_fallback: bool = False,
) -> dict[str, object]:
    """批量运行定价核并统计覆盖率（验收门：≥85% 在售场次）。"""
    total = len(bundles)
    covered = 0
    results: dict[str, PricingKernelResult | None] = {}
    for bundle in bundles:
        solved = solve_pricing_kernel(bundle, allow_soft_fallback=allow_soft_fallback)
        results[bundle.fixture_key] = solved
        if solved is not None:
            covered += 1
    rate = (covered / total) if total > 0 else 0.0
    return {
        "total": total,
        "covered": covered,
        "coverage_rate": round(rate, 4),
        "meets_target_85pct": rate >= 0.85,  # noqa: PLR2004
        "results": results,
    }
