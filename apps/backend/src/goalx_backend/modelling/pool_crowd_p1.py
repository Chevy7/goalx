"""
传统足彩中国散户结构份额模型 P1（Ticket 06 / Ex-E6）.

纯领域数学模块：零 SQL、零网络、零当期/未来期泄漏。
基于历史已结算期次的官方总销量与一、二等奖中奖注数，在严格向前滚动
时间折（``sales_deadline < fold_cutoff`` 且 ``published_at < fold_cutoff``）上
拟合分层 log-share softmax 行为份额模型，显式参数化：

1. 尖锐去水概率对数斜率 ``beta_p``；
2. 势均力敌场次平局双选防冷超买偏置 ``beta_draw_hedge``（E-24 ``+6.7pp``）；
3. 中文豪门俱乐部品牌热度拥挤分层 ``beta_giant``（E-23）；
4. 整数让球心理锚 ``beta_int_handicap`` 与场序 ``1..14`` 首尾框架效应 ``beta_slot``；
5. 任选九（pick9）选场集中度权重 ``pi_select(m) ∈ (0, 1)``（和恒为 9.0）。

晋升红线（E-47）：留出验证折三面 CRPS（Tier-1 注数 / Tier-2 注数 / log-payout）
相对 P0 基线改进 ``>= 10%`` 且连续期块自助法 95% CI 下界 ``> 0.0`` 时，方可授予
``is_certified_structural_p1=True`` / ``share_source="structural_p1"``；否则诚实回退
``diagnostic_proxy_share``。
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import numpy as np
from scipy.optimize import minimize

CrowdOutcome = Literal["3", "1", "0"]
ShareSourceLabel = Literal["structural_p1", "diagnostic_proxy_share"]

POOL_OUTCOMES: tuple[CrowdOutcome, CrowdOutcome, CrowdOutcome] = ("3", "1", "0")
_OUTCOME_INDEX: dict[CrowdOutcome, int] = {"3": 0, "1": 1, "0": 2}
_EPS = 1e-6
_INV_SQRT2 = 1.0 / math.sqrt(2.0)
_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_INV_SQRT_PI = 1.0 / math.sqrt(math.pi)

# 官方传统足彩胜负彩（14场）单注 ¥2 与计提比例（与 data.pool 同口径）
STAKE_PER_UNIT_YUAN = 2.0
TTT14_TIER1_POOL_RATE = 0.64 * 0.70  # 0.448

# E-47 冻结增量门常量
E47_MIN_CRPS_IMPROVEMENT_RATIO = 0.10
E47_BOOTSTRAP_CI_LEVEL = 0.95
E47_DEFAULT_BLOCK_SIZE = 4
E47_DEFAULT_RESAMPLES = 1_000
E47_DEFAULT_SEED = 47

# E-23 中文豪门热度分层字典（含常用简/全称及英文名，小写归一化比较）
DEFAULT_GIANT_CLUB_NAMES: frozenset[str] = frozenset(
    name.lower()
    for name in (
        "皇马",
        "皇家马德里",
        "real madrid",
        "巴萨",
        "巴塞罗那",
        "barcelona",
        "曼城",
        "manchester city",
        "man city",
        "曼联",
        "manchester united",
        "man united",
        "利物浦",
        "liverpool",
        "阿森纳",
        "arsenal",
        "切尔西",
        "chelsea",
        "热刺",
        "托特纳姆热刺",
        "tottenham",
        "tottenham hotspur",
        "拜仁",
        "拜仁慕尼黑",
        "bayern munich",
        "bayern",
        "多特",
        "多特蒙德",
        "borussia dortmund",
        "dortmund",
        "勒沃库森",
        "bayer leverkusen",
        "leverkusen",
        "尤文",
        "尤文图斯",
        "juventus",
        "ac米兰",
        "ac milan",
        "milan",
        "国米",
        "国际米兰",
        "inter milan",
        "inter",
        "巴黎",
        "巴黎圣日耳曼",
        "paris saint-germain",
        "psg",
        "马竞",
        "马德里竞技",
        "atletico madrid",
    )
)


@dataclass(frozen=True)
class PoolMatchFeature:
    """单场赛前结构份额特征（严格零期后信息）。"""

    match_seq: int
    sharp_probs: tuple[float, float, float]  # (p_h, p_d, p_a)
    home_team: str = ""
    away_team: str = ""
    handicap_line: float | None = None
    giant_tier: float | None = (
        None  # 可选显式覆写: +1 主豪门 / -1 客豪门 / 0 均非或皆是
    )


@dataclass(frozen=True)
class SettledPoolPeriod:
    """一期已结算传统足彩样本（用于严格时间滚动拟合与留出验证）。"""

    period_no: str
    sales_deadline_utc: str
    published_at_utc: str
    total_tickets: float
    matches: tuple[PoolMatchFeature, ...]
    winning_outcomes: tuple[CrowdOutcome, ...]
    tier1_winning_units: float
    tier2_winning_units: float | None = None
    observed_tier1_payout_yuan: float | None = None
    p0_shares: tuple[tuple[float, float, float], ...] | None = None
    market_code: Literal["ttt14", "pick9", "htft6"] = "ttt14"


@dataclass(frozen=True)
class P1Params:
    """中国散户结构份额模型 P1 参数向量（log-share softmax + pick9 选场）。"""

    beta_p: float = 1.0
    beta_draw_hedge: float = 0.0
    beta_giant: float = 0.0
    beta_int_handicap: float = 0.0
    beta_slot: float = 0.0
    # pick9 选场集中度权重参数（仅作用于选场 logit，不影响 14 场三向份额）
    gamma_fav: float = 2.0
    gamma_giant: float = 0.6
    gamma_end_slot: float = 0.25


@dataclass(frozen=True)
class WalkForwardFoldPrediction:
    """单个滚动折的样本外份额预测（严格只读 target.matches 与历史折参数）。"""

    period_no: str
    fold_cutoff_utc: str
    train_period_count: int
    params: P1Params
    p1_shares: tuple[tuple[float, float, float], ...]
    pick9_select_weights: tuple[float, ...]


@dataclass(frozen=True)
class P1SurfaceCrpsObservation:
    """单期 P0 vs P1 三面 CRPS 观测（用于 E-47 门控与连续期块自助法）。"""

    period_no: str
    p0_tier1_crps: float
    p1_tier1_crps: float
    p0_tier2_crps: float | None
    p1_tier2_crps: float | None
    p0_log_payout_crps: float
    p1_log_payout_crps: float


@dataclass(frozen=True)
class P1E47GateResult:
    """E-47 增量门裁决结果（决定是否晋升 ``structural_p1``）。"""

    n_periods: int
    surface_improvements: dict[str, float]
    crps_improvement_ratio: float
    bootstrap_ci_lower: float
    bootstrap_ci_upper: float
    ci_level: float
    block_size: int
    n_resamples: int
    is_certified_structural_p1: bool
    share_source: ShareSourceLabel
    reason: str


def _parse_utc_dt(raw: str | None) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _normalize_triple(probs: tuple[float, float, float]) -> tuple[float, float, float]:
    clipped = [max(_EPS, float(p)) for p in probs]
    if not all(math.isfinite(p) for p in clipped):
        raise ValueError(f"probabilities must be finite, got {probs!r}")
    total = sum(clipped)
    return (clipped[0] / total, clipped[1] / total, clipped[2] / total)


def giant_club_tier(
    home_team: str,
    away_team: str,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> float:
    """计算中文/英文豪门拥挤度有符号指示：+1 主豪门 / -1 客豪门 / 0 均非或皆是。"""
    home_is = home_team.strip().lower() in giant_names
    away_is = away_team.strip().lower() in giant_names
    if home_is and not away_is:
        return 1.0
    if away_is and not home_is:
        return -1.0
    return 0.0


def _match_design_signals(
    match: PoolMatchFeature,
    slate_size: int,
    giant_names: AbstractSet[str],
) -> tuple[tuple[float, float, float], float, float, float, float]:
    probs = _normalize_triple(match.sharp_probs)
    p_h, _p_d, p_a = probs
    # E-24: close competitive matches exhibit strongest draw double-pick overbuying.
    closeness = max(0.0, 1.0 - abs(p_h - p_a) / 0.5)
    g_tier = (
        float(match.giant_tier)
        if match.giant_tier is not None
        else giant_club_tier(match.home_team, match.away_team, giant_names)
    )
    int_ah = (
        1.0
        if match.handicap_line is not None
        and math.isfinite(match.handicap_line)
        and abs(match.handicap_line) >= 1.0
        and abs(match.handicap_line - round(match.handicap_line)) < _EPS
        else 0.0
    )
    if slate_size > 1:
        u_slot = 2.0 * (float(match.match_seq) - 1.0) / float(slate_size - 1) - 1.0
        u_slot = max(-1.0, min(1.0, u_slot))
    else:
        u_slot = 0.0
    return probs, closeness, g_tier, int_ah, u_slot


def predict_match_shares(
    match: PoolMatchFeature,
    params: P1Params,
    *,
    slate_size: int = 14,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> tuple[float, float, float]:
    """给定 P1 参数与单场赛前特征，输出归一化三向散户份额 ``(s_3, s_1, s_0)``。"""
    probs, closeness, g_tier, int_ah, u_slot = _match_design_signals(
        match, slate_size, giant_names
    )
    logits = (
        params.beta_p * math.log(probs[0])
        + params.beta_giant * max(0.0, g_tier)
        + params.beta_slot * u_slot,
        params.beta_p * math.log(probs[1])
        + params.beta_draw_hedge * closeness
        + params.beta_int_handicap * int_ah,
        params.beta_p * math.log(probs[2]) + params.beta_giant * max(0.0, -g_tier),
    )
    m_max = max(logits)
    exps = (
        math.exp(logits[0] - m_max),
        math.exp(logits[1] - m_max),
        math.exp(logits[2] - m_max),
    )
    total = exps[0] + exps[1] + exps[2]
    return (exps[0] / total, exps[1] / total, exps[2] / total)


def _sigmoid(x: float) -> float:
    if x >= 0.0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def predict_pick9_selection_weights(
    matches: Sequence[PoolMatchFeature],
    params: P1Params,
    *,
    target_sum: float = 9.0,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> tuple[float, ...]:
    """
    计算任九各场公众选场集中度权重 ``π_select(m) ∈ (0, 1)``。

    通过唯一单调 Lagrange 平移量使 ``sum_m π_select(m) == target_sum``
    （当 ``len(matches) <= target_sum`` 时全返 ``1.0``）。
    """
    n = len(matches)
    if n == 0:
        return ()
    if n <= target_sum:
        return tuple(1.0 for _ in range(n))
    logits: list[float] = []
    for match in matches:
        probs, _closeness, g_tier, _int_ah, u_slot = _match_design_signals(
            match, n, giant_names
        )
        fav_p = max(probs[0], probs[2])
        score = (
            params.gamma_fav * fav_p
            + params.gamma_giant * abs(g_tier)
            + params.gamma_end_slot * (u_slot * u_slot)
        )
        logits.append(score)

    lo = -40.0
    hi = 40.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if sum(_sigmoid(z + mid) for z in logits) < target_sum:
            lo = mid
        else:
            hi = mid
    shift = 0.5 * (lo + hi)
    return tuple(_sigmoid(z + shift) for z in logits)


def second_tier_share(shares: Sequence[float]) -> float:
    """稳健计算二等奖（错 1 场）公众中奖份额 ``sum_k (1-s_k) * prod_{j!=k} s_j``。"""
    n = len(shares)
    if n == 0:
        return 0.0
    prefix = [1.0] * n
    for i in range(1, n):
        prefix[i] = prefix[i - 1] * shares[i - 1]
    suffix = 1.0
    total = 0.0
    for i in range(n - 1, -1, -1):
        total += (1.0 - shares[i]) * prefix[i] * suffix
        suffix *= shares[i]
    return total


def expected_winning_unit_counts(
    period: SettledPoolPeriod,
    match_shares: Sequence[tuple[float, float, float]],
) -> tuple[float, float]:
    """给定三向预测份额，返回官方预期 (Tier-1 中奖注数, Tier-2 中奖注数)。"""
    if len(match_shares) != len(period.winning_outcomes):
        raise ValueError("match_shares length must match winning_outcomes length")
    win_probs: list[float] = []
    tier1_share = 1.0
    for shares, outcome in zip(match_shares, period.winning_outcomes, strict=True):
        s_w = max(_EPS, float(shares[_OUTCOME_INDEX[outcome]]))
        win_probs.append(s_w)
        tier1_share *= s_w
    tier2_share = second_tier_share(win_probs)
    m_total = max(0.0, float(period.total_tickets))
    return (m_total * tier1_share, m_total * tier2_share)


def filter_training_periods_asof(
    periods: Sequence[SettledPoolPeriod],
    fold_cutoff_utc: str,
) -> list[SettledPoolPeriod]:
    """
    严格时间折过滤。

    仅保留 ``sales_deadline < fold_cutoff`` 且 ``published_at < fold_cutoff``
    的历史已结算期次（零当期/未来期泄漏）。
    """
    cutoff_dt = _parse_utc_dt(fold_cutoff_utc)
    if cutoff_dt is None:
        raise ValueError("fold_cutoff_utc must be a valid timezone-aware ISO timestamp")
    eligible: list[SettledPoolPeriod] = []
    for period in periods:
        dl_dt = _parse_utc_dt(period.sales_deadline_utc)
        pub_dt = _parse_utc_dt(period.published_at_utc)
        if dl_dt is None or pub_dt is None:
            continue
        if dl_dt < cutoff_dt and pub_dt < cutoff_dt:
            eligible.append(period)
    eligible.sort(
        key=lambda p: (
            _parse_utc_dt(p.sales_deadline_utc) or datetime.min.replace(tzinfo=UTC),
            p.period_no,
        )
    )
    return eligible


def _count_nll(obs: float, mu: float, dispersion_alpha: float) -> float:
    mu_safe = max(_EPS, mu)
    y = max(0.0, obs)
    if dispersion_alpha <= 0.0:
        # Poisson NLL up to constant log(y!)
        return mu_safe - y * math.log(mu_safe)
    r = 1.0 / dispersion_alpha
    # NegBin NLL up to constants depending only on y and r
    return (y + r) * math.log1p(mu_safe / r) - y * math.log(mu_safe)


def fit_crowd_p1_asof(
    periods: Sequence[SettledPoolPeriod],
    fold_cutoff_utc: str,
    *,
    dispersion_alpha: float = 0.15,
    l2_reg: float = 1.0,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> P1Params:
    """
    在严格早于 ``fold_cutoff_utc`` 的历史已结算期次上拟合 P1 结构份额参数。

    采用带岭正则的泊松/负二项极大似然，联合拟合官方 Tier-1 与 Tier-2 中奖注数。
    """
    if dispersion_alpha < 0.0 or not math.isfinite(dispersion_alpha):
        raise ValueError(
            f"dispersion_alpha must be finite and >= 0, got {dispersion_alpha!r}"
        )
    train = filter_training_periods_asof(periods, fold_cutoff_utc)
    if not train:
        return P1Params()

    def objective(vec: np.ndarray) -> float:
        cand = P1Params(
            beta_p=float(vec[0]),
            beta_draw_hedge=float(vec[1]),
            beta_giant=float(vec[2]),
            beta_int_handicap=float(vec[3]),
            beta_slot=float(vec[4]),
        )
        loss = 0.0
        for period in train:
            slate_n = len(period.matches)
            pred_shares = tuple(
                predict_match_shares(
                    m, cand, slate_size=slate_n, giant_names=giant_names
                )
                for m in period.matches
            )
            mu1, mu2 = expected_winning_unit_counts(period, pred_shares)
            loss += _count_nll(period.tier1_winning_units, mu1, dispersion_alpha)
            if period.tier2_winning_units is not None:
                loss += _count_nll(period.tier2_winning_units, mu2, dispersion_alpha)
        # Shrink gently toward P0 (beta_p=1, biases=0).
        prior = np.array([1.0, 0.0, 0.0, 0.0, 0.0], dtype=float)
        diff = vec - prior
        return loss + 0.5 * l2_reg * float(np.dot(diff, diff))

    x0 = np.array([1.0, 0.0, 0.0, 0.0, 0.0], dtype=float)
    bounds = [
        (0.2, 2.5),
        (-1.0, 1.5),
        (-1.0, 1.5),
        (-1.0, 1.0),
        (-0.8, 0.8),
    ]
    res = minimize(objective, x0, method="L-BFGS-B", bounds=bounds)
    opt = res.x
    return P1Params(
        beta_p=float(opt[0]),
        beta_draw_hedge=float(opt[1]),
        beta_giant=float(opt[2]),
        beta_int_handicap=float(opt[3]),
        beta_slot=float(opt[4]),
    )


def walk_forward_predict_shares(
    periods: Sequence[SettledPoolPeriod],
    *,
    min_train_periods: int = 5,
    dispersion_alpha: float = 0.15,
    l2_reg: float = 1.0,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> list[WalkForwardFoldPrediction]:
    """按 ``sales_deadline`` 升序执行严格向前滚动样本外份额预测。"""
    ordered = sorted(
        periods,
        key=lambda p: (
            _parse_utc_dt(p.sales_deadline_utc) or datetime.min.replace(tzinfo=UTC),
            p.period_no,
        ),
    )
    preds: list[WalkForwardFoldPrediction] = []
    for idx in range(min_train_periods, len(ordered)):
        target = ordered[idx]
        cutoff = target.sales_deadline_utc
        train = filter_training_periods_asof(ordered, cutoff)
        if len(train) < min_train_periods:
            continue
        params = fit_crowd_p1_asof(
            train,
            cutoff,
            dispersion_alpha=dispersion_alpha,
            l2_reg=l2_reg,
            giant_names=giant_names,
        )
        slate_n = len(target.matches)
        shares = tuple(
            predict_match_shares(m, params, slate_size=slate_n, giant_names=giant_names)
            for m in target.matches
        )
        select_w = predict_pick9_selection_weights(
            target.matches, params, giant_names=giant_names
        )
        preds.append(
            WalkForwardFoldPrediction(
                period_no=target.period_no,
                fold_cutoff_utc=cutoff,
                train_period_count=len(train),
                params=params,
                p1_shares=shares,
                pick9_select_weights=select_w,
            )
        )
    return preds


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z * _INV_SQRT2))


def _norm_pdf(z: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * z * z)


def normal_crps(obs: float, mean: float, std: float) -> float:
    """正态分布解析闭式 CRPS（严格恰当评分规则，越小越好）。"""
    if std <= 0.0:
        return abs(obs - mean)
    z = (obs - mean) / std
    val = std * (z * (2.0 * _norm_cdf(z) - 1.0) + 2.0 * _norm_pdf(z) - _INV_SQRT_PI)
    return max(0.0, val)


def _period_surface_crps(
    period: SettledPoolPeriod,
    shares: Sequence[tuple[float, float, float]],
    dispersion_alpha: float,
) -> tuple[float, float | None, float]:
    mu1, mu2 = expected_winning_unit_counts(period, shares)
    std1 = math.sqrt(max(1.0, mu1 + dispersion_alpha * mu1 * mu1))
    t1_crps = normal_crps(period.tier1_winning_units, mu1, std1)
    t2_crps: float | None = None
    if period.tier2_winning_units is not None:
        std2 = math.sqrt(max(1.0, mu2 + dispersion_alpha * mu2 * mu2))
        t2_crps = normal_crps(period.tier2_winning_units, mu2, std2)
    pool_t1_yuan = TTT14_TIER1_POOL_RATE * STAKE_PER_UNIT_YUAN * period.total_tickets
    if (
        period.observed_tier1_payout_yuan is not None
        and period.observed_tier1_payout_yuan > 0.0
    ):
        obs_payout = period.observed_tier1_payout_yuan
    else:
        obs_payout = pool_t1_yuan / max(1.0, period.tier1_winning_units)
    pred_payout = pool_t1_yuan / max(1.0, mu1)
    std_lp = math.sqrt(math.log1p(dispersion_alpha + 1.0 / max(1.0, mu1)))
    lp_crps = normal_crps(
        math.log(max(1.0, obs_payout)), math.log(max(1.0, pred_payout)), std_lp
    )
    return t1_crps, t2_crps, lp_crps


def _relative_surface_improvements(
    obs_list: Sequence[P1SurfaceCrpsObservation],
) -> tuple[dict[str, float], float]:
    p0_t1 = sum(o.p0_tier1_crps for o in obs_list)
    p1_t1 = sum(o.p1_tier1_crps for o in obs_list)
    improvements: dict[str, float] = {
        "tier1_count": (p0_t1 - p1_t1) / p0_t1 if p0_t1 > 0.0 else 0.0
    }
    t2_obs = [
        (o.p0_tier2_crps, o.p1_tier2_crps)
        for o in obs_list
        if o.p0_tier2_crps is not None and o.p1_tier2_crps is not None
    ]
    if t2_obs:
        p0_t2 = sum(a for a, _ in t2_obs)
        p1_t2 = sum(b for _, b in t2_obs)
        improvements["tier2_count"] = (p0_t2 - p1_t2) / p0_t2 if p0_t2 > 0.0 else 0.0
    p0_lp = sum(o.p0_log_payout_crps for o in obs_list)
    p1_lp = sum(o.p1_log_payout_crps for o in obs_list)
    improvements["log_payout"] = (p0_lp - p1_lp) / p0_lp if p0_lp > 0.0 else 0.0
    mean_imp = sum(improvements.values()) / float(len(improvements))
    return improvements, mean_imp


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = q * float(len(sorted_vals) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - float(lo)
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _block_bootstrap_ratios(
    observations: Sequence[P1SurfaceCrpsObservation],
    *,
    block_size: int,
    n_resamples: int,
    seed: int,
) -> list[float]:
    n = len(observations)
    n_blocks = math.ceil(n / block_size)
    rng = random.Random(seed)  # noqa: S311 - 确定性统计自助法
    boot_ratios: list[float] = []
    for _ in range(n_resamples):
        sampled: list[P1SurfaceCrpsObservation] = []
        for _b in range(n_blocks):
            start = rng.randrange(0, n)
            for offset in range(block_size):
                sampled.append(observations[(start + offset) % n])
                if len(sampled) == n:
                    break
            if len(sampled) == n:
                break
        _, b_ratio = _relative_surface_improvements(sampled)
        boot_ratios.append(b_ratio)
    boot_ratios.sort()
    return boot_ratios


def evaluate_p1_e47_gate(
    observations: Sequence[P1SurfaceCrpsObservation],
    *,
    block_size: int = E47_DEFAULT_BLOCK_SIZE,
    n_resamples: int = E47_DEFAULT_RESAMPLES,
    seed: int = E47_DEFAULT_SEED,
    ci_level: float = E47_BOOTSTRAP_CI_LEVEL,
    min_improvement_ratio: float = E47_MIN_CRPS_IMPROVEMENT_RATIO,
) -> P1E47GateResult:
    """
    执行 E-47 增量门裁决（三面 CRPS 相对改进 + 连续期块自助法 CI）。

    仅当 ``crps_improvement_ratio >= 0.10`` 且 ``bootstrap_ci_lower > 0.0`` 时
    授予 ``is_certified_structural_p1=True`` / ``share_source="structural_p1"``。
    """
    if block_size <= 0:
        raise ValueError(f"block_size must be positive, got {block_size}")
    if n_resamples <= 0:
        raise ValueError(f"n_resamples must be positive, got {n_resamples}")
    if not (0.0 < ci_level < 1.0):
        raise ValueError(f"ci_level must be in (0, 1), got {ci_level}")
    n = len(observations)
    if n == 0:
        return P1E47GateResult(
            n_periods=0,
            surface_improvements={},
            crps_improvement_ratio=0.0,
            bootstrap_ci_lower=0.0,
            bootstrap_ci_upper=0.0,
            ci_level=ci_level,
            block_size=block_size,
            n_resamples=n_resamples,
            is_certified_structural_p1=False,
            share_source="diagnostic_proxy_share",
            reason="no_holdout_observations",
        )
    improvements, ratio = _relative_surface_improvements(observations)
    eff_block = min(block_size, n)
    boot_ratios = _block_bootstrap_ratios(
        observations, block_size=eff_block, n_resamples=n_resamples, seed=seed
    )
    alpha = 0.5 * (1.0 - ci_level)
    ci_low = _percentile(boot_ratios, alpha)
    ci_high = _percentile(boot_ratios, 1.0 - alpha)
    certified = (ratio >= min_improvement_ratio) and (ci_low > 0.0)
    if certified:
        reason = "passed_e47_crps_and_ci"
    elif ratio < min_improvement_ratio:
        reason = (
            f"crps_improvement_below_threshold"
            f" ({ratio:.4f} < {min_improvement_ratio:.4f})"
        )
    else:
        reason = f"bootstrap_ci_lower_not_positive ({ci_low:.4f} <= 0.0)"
    return P1E47GateResult(
        n_periods=n,
        surface_improvements=improvements,
        crps_improvement_ratio=ratio,
        bootstrap_ci_lower=ci_low,
        bootstrap_ci_upper=ci_high,
        ci_level=ci_level,
        block_size=eff_block,
        n_resamples=n_resamples,
        is_certified_structural_p1=certified,
        share_source="structural_p1" if certified else "diagnostic_proxy_share",
        reason=reason,
    )


def evaluate_p1_walk_forward_e47(  # noqa: PLR0913 - 滚动折与自助法参数显式命名
    periods: Sequence[SettledPoolPeriod],
    *,
    min_train_periods: int = 5,
    dispersion_alpha: float = 0.15,
    l2_reg: float = 1.0,
    block_size: int = E47_DEFAULT_BLOCK_SIZE,
    n_resamples: int = E47_DEFAULT_RESAMPLES,
    seed: int = E47_DEFAULT_SEED,
    giant_names: AbstractSet[str] = DEFAULT_GIANT_CLUB_NAMES,
) -> P1E47GateResult:
    """运行严格向前滚动样本外预测并直接输出 E-47 门控裁决。"""
    by_no = {p.period_no: p for p in periods}
    folds = walk_forward_predict_shares(
        periods,
        min_train_periods=min_train_periods,
        dispersion_alpha=dispersion_alpha,
        l2_reg=l2_reg,
        giant_names=giant_names,
    )
    obs: list[P1SurfaceCrpsObservation] = []
    for fold in folds:
        period = by_no[fold.period_no]
        p0_shares = (
            period.p0_shares
            if period.p0_shares is not None
            else tuple(_normalize_triple(m.sharp_probs) for m in period.matches)
        )
        p0_t1, p0_t2, p0_lp = _period_surface_crps(period, p0_shares, dispersion_alpha)
        p1_t1, p1_t2, p1_lp = _period_surface_crps(
            period, fold.p1_shares, dispersion_alpha
        )
        obs.append(
            P1SurfaceCrpsObservation(
                period_no=period.period_no,
                p0_tier1_crps=p0_t1,
                p1_tier1_crps=p1_t1,
                p0_tier2_crps=p0_t2,
                p1_tier2_crps=p1_t2,
                p0_log_payout_crps=p0_lp,
                p1_log_payout_crps=p1_lp,
            )
        )
    return evaluate_p1_e47_gate(
        obs,
        block_size=block_size,
        n_resamples=n_resamples,
        seed=seed,
    )
