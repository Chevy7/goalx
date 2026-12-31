"""
EV_lower 收缩准入、陈旧死水盘逆向拦截与同锚二串一门禁（Ticket 15 / Rules R4 & R5）。

纯领域计算：零 SQL、零网络。复用 ``betting.tax_cliff.evaluate_tax_cliff`` 单源规则。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, NamedTuple, overload

from goalx_backend.betting.tax_cliff import (
    OpenLiveTaxBet,
    TaxCliffEvaluation,
    TaxLegRef,
    compute_conditional_tax_group_prize,
    evaluate_tax_cliff,
)
from goalx_backend.data.leagues import CompetitionLiquidityTier
from goalx_backend.modelling.pricing_kernel import (
    DEFAULT_K_CONSERVATIVE,
    AnchorTier,
)

DEFAULT_MAX_SHARP_AGE_MINUTES = 30.0
DEFAULT_ADVERSE_DRIFT_THRESHOLD = 0.03
DEFAULT_MAX_CONFIRMED_AGE_SECONDS = 300.0
DEFAULT_ADVERSE_VELOCITY_THRESHOLD_PP_PER_15M = 3.0
DEFAULT_STEAM_LAG_MIN_SYNC_SHARP = 2
DEFAULT_STEAM_LAG_MIN_VELOCITY_PP_PER_15M = 1.5
STEAM_LAG_MIN_ODDS = 1.35
STEAM_LAG_MAX_ODDS = 4.50
CompanionMode = Literal["strict_dual_positive", "bounded_friction"]
DEFAULT_COMPANION_MODE: CompanionMode = "strict_dual_positive"
DEFAULT_BOUNDED_FRICTION_EPSILON_MAX = 0.02
DEFAULT_BOUNDED_FRICTION_MIN_JOINT_EV = 0.015
NO_POSITIVE_COMPANION_REASON = "no_positive_companion_leg"

#: 跨腿共模估计误差分层正相关压力下限（Ticket 09 / Ex-A9）
DEFAULT_RHO_STRESS_BASE_CROSS_MATCH = 0.03
DEFAULT_RHO_STRESS_SAME_COMP_DATE = 0.08
DEFAULT_RHO_STRESS_SAME_CALIBRATION_CELL = 0.08
DEFAULT_RHO_STRESS_SAME_STADIUM_CLUSTER = 0.08
DEFAULT_RHO_STRESS_MULTI_FACTOR_FLOOR = 0.10


@dataclass(frozen=True)
class ParlayLegCorrelationMeta:
    """串关腿的共模估计误差与场次聚类元数据。"""

    fixture_id: int
    competition: str
    business_date: str
    calibration_cell_key: str | None = None
    stadium_cluster: str | None = None


def _validate_rho_stress(rho_stress: float) -> float:
    if not math.isfinite(rho_stress) or not 0.0 <= rho_stress <= 1.0:
        raise ValueError(f"rho_stress 须在 [0.0, 1.0] 内，收到 {rho_stress}")
    return float(rho_stress)


def _norm_key(value: str | None) -> str:
    return value.strip().lower() if value else ""


def resolve_common_mode_rho_stress(
    meta_a: ParlayLegCorrelationMeta | None,
    meta_b: ParlayLegCorrelationMeta | None,
    *,
    explicit_rho_stress: float = 0.0,
) -> float:
    """
    解析两腿跨场共模估计误差相关压力下限，并与显式 ``rho_stress`` 取 ``max``。

    - 任一元数据缺失时返回 ``explicit_rho_stress``（兼容既有调用）；
    - 两腿均提供元数据时：跨场基础底 ``0.03``，同赛事同日 / 同校准单元格 /
      同球场聚类任一命中提升至 ``0.08``，命中两项及以上取上确界 ``0.10``；
    - 绝不向下稀释调用方显式传入的更高 ``rho_stress``。
    """
    base = _validate_rho_stress(explicit_rho_stress)
    if meta_a is None or meta_b is None:
        return base

    floor = DEFAULT_RHO_STRESS_BASE_CROSS_MATCH
    elevated = 0

    comp_a = _norm_key(meta_a.competition)
    comp_b = _norm_key(meta_b.competition)
    date_a = _norm_key(meta_a.business_date)
    date_b = _norm_key(meta_b.business_date)
    if comp_a and comp_a == comp_b and date_a and date_a == date_b:
        floor = max(floor, DEFAULT_RHO_STRESS_SAME_COMP_DATE)
        elevated += 1

    cell_a = _norm_key(meta_a.calibration_cell_key)
    cell_b = _norm_key(meta_b.calibration_cell_key)
    if cell_a and cell_a == cell_b:
        floor = max(floor, DEFAULT_RHO_STRESS_SAME_CALIBRATION_CELL)
        elevated += 1

    stad_a = _norm_key(meta_a.stadium_cluster)
    stad_b = _norm_key(meta_b.stadium_cluster)
    if stad_a and stad_a == stad_b:
        floor = max(floor, DEFAULT_RHO_STRESS_SAME_STADIUM_CLUSTER)
        elevated += 1

    if elevated >= 2:  # noqa: PLR2004
        floor = max(floor, DEFAULT_RHO_STRESS_MULTI_FACTOR_FLOOR)
    return max(base, floor)


def resolve_max_pairwise_rho_stress(
    metas: Sequence[ParlayLegCorrelationMeta | None],
    *,
    explicit_rho_stress: float = 0.0,
) -> float:
    """多腿串关取全部腿对共模相关压力上确界，并与显式 ``rho_stress`` 取 ``max``。"""
    resolved = _validate_rho_stress(explicit_rho_stress)
    for i in range(len(metas)):
        for j in range(i + 1, len(metas)):
            resolved = max(
                resolved,
                resolve_common_mode_rho_stress(
                    metas[i], metas[j], explicit_rho_stress=resolved
                ),
            )
    return resolved


class JointParlayEstimate(NamedTuple):
    """多腿串关联合点估计、联合不确定度与单次扣减保守下界。"""

    p_joint: float
    sigma_joint: float
    p_joint_lower: float


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _compute_joint_parlay(
    probs: Sequence[float],
    sigmas: Sequence[float],
    *,
    rho_stress: float,
    k: float,
) -> JointParlayEstimate:
    m = len(probs)
    if m == 0:
        raise ValueError("串关至少包含 1 腿")
    if len(sigmas) != m:
        raise ValueError(f"probs 与 sigmas 长度不一致: {m} vs {len(sigmas)}")
    if not math.isfinite(rho_stress) or not 0.0 <= rho_stress <= 1.0:
        raise ValueError(f"rho_stress 须在 [0.0, 1.0] 内，收到 {rho_stress}")
    if not math.isfinite(k) or k < 0.0:
        raise ValueError(f"k 须为非负有限数，收到 {k}")
    ps: list[float] = []
    ss: list[float] = []
    for p_raw, s_raw in zip(probs, sigmas, strict=True):
        if not (math.isfinite(p_raw) and math.isfinite(s_raw)):
            raise ValueError("probs / sigmas 必须为有限数")
        if not 0.0 <= p_raw <= 1.0:
            raise ValueError(f"单腿概率须在 [0.0, 1.0] 内，收到 {p_raw}")
        if s_raw < 0.0:
            raise ValueError(f"sigma 须为非负有限数，收到 {s_raw}")
        ps.append(float(p_raw))
        ss.append(float(s_raw))

    p_joint = math.prod(ps)
    sens = [math.prod(ps[j] for j in range(m) if j != i) * ss[i] for i in range(m)]
    var_diag = sum(s * s for s in sens)
    var_cross = (
        2.0
        * rho_stress
        * sum(sens[i] * sens[j] for i in range(m) for j in range(i + 1, m))
        if rho_stress > 0.0 and m > 1
        else 0.0
    )
    sigma_joint = math.sqrt(var_diag + var_cross)
    p_joint_lower = max(0.0, min(p_joint, p_joint - k * sigma_joint))
    return JointParlayEstimate(
        p_joint=p_joint,
        sigma_joint=sigma_joint,
        p_joint_lower=p_joint_lower,
    )


@overload
def joint_parlay_uncertainty(
    p_a: Sequence[float],
    sigma_a: Sequence[float],
    /,
    *,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> JointParlayEstimate: ...


@overload
def joint_parlay_uncertainty(
    p_a: float,
    sigma_a: float,
    p_b: float,
    sigma_b: float,
    /,
    *,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> tuple[float, float]: ...


def joint_parlay_uncertainty(
    p_a: Sequence[float] | float,
    sigma_a: Sequence[float] | float,
    p_b: float | None = None,
    sigma_b: float | None = None,
    *,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> JointParlayEstimate | tuple[float, float]:
    """
    串关联合点估计、一阶误差传播标准差（含跨场正相关压力）与单次扣减下界单源定义。

    - 泛化调用 ``joint_parlay_uncertainty(probs, sigmas, rho_stress=..., k=...)``
      支持任意 ``m >= 1`` 腿，返回 ``JointParlayEstimate``；
    - 兼容旧 2 腿位置参数调用 ``joint_parlay_uncertainty(p_a, sigma_a, p_b, sigma_b)``，
      返回 ``(p_joint, sigma_joint)``。
    """
    if isinstance(p_a, Sequence) and not isinstance(p_a, (str, bytes)):
        if not isinstance(sigma_a, Sequence) or isinstance(sigma_a, (str, bytes)):
            raise ValueError("泛化调用时 sigmas 须为序列")
        return _compute_joint_parlay(p_a, sigma_a, rho_stress=rho_stress, k=k)
    if (
        p_b is None
        or sigma_b is None
        or isinstance(p_a, Sequence)
        or isinstance(sigma_a, Sequence)
    ):
        raise ValueError(
            "joint_parlay_uncertainty 须传 (probs, sigmas) 或 "
            "(p_a, sigma_a, p_b, sigma_b)"
        )
    est = _compute_joint_parlay(
        [float(p_a), float(p_b)],
        [float(sigma_a), float(sigma_b)],
        rho_stress=rho_stress,
        k=k,
    )
    return est.p_joint, est.sigma_joint


def compute_ev_lower(
    prob: float,
    sigma_p: float,
    odds: float,
    *,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> tuple[float, float, float]:
    """返回 ``(p_conservative, ev_point, ev_lower)``。"""
    if not (math.isfinite(prob) and math.isfinite(sigma_p) and math.isfinite(odds)):
        raise ValueError("prob / sigma_p / odds 必须为有限数")
    if sigma_p < 0.0:
        raise ValueError(f"sigma_p 须为非负有限数，收到 {sigma_p}")
    if odds <= 1.0:
        raise ValueError(f"十进制赔率须 > 1.0，收到 {odds}")
    p_cons = max(0.0, min(1.0, prob - max(0.0, k) * sigma_p))
    ev_point = prob * odds - 1.0
    ev_lower = p_cons * odds - 1.0
    return p_cons, ev_point, ev_lower


@dataclass(frozen=True)
class SelectionCandidate:
    """单选项准入评估输入（固定赔率玩法）。"""

    fixture_id: str
    market_code: str
    selection_code: str
    odds: float
    p_point: float
    sigma_p: float
    decision_clock: datetime
    quote_observed_at: datetime
    salestop_utc: datetime | None = None
    sharp_quote_age_minutes: float = 0.0
    anchor_tier: AnchorTier = "pinnacle"
    is_open: bool = True
    identity_confirmed: bool = True
    #: 尖锐书商相对于前拍的本选项隐含概率变化（负值=市场逆本方向大幅变盘）
    sharp_prob_drift: float | None = None
    #: 竞彩盘面是否已同步跟调
    jc_repriced: bool = False
    #: 竞彩让球线（如 -1.0；用于记录与展示）
    goal_line: float | None = None
    correlation_group: str | None = None
    competition_tier: CompetitionLiquidityTier = "tier1"
    #: 票 02 三尖锐书商状态空间滤波：同向突破噪声带的独立尖锐书商数 (0..3)
    synchronous_sharp_count: int = 0
    #: 票 02 尖锐盘近 15 分钟潜变量隐含概率移动速率（百分点 / 15m）
    sharp_velocity_pp_per_15m: float | None = None
    #: 本机最近一次官方 SHA-256 菜单确认在售距今秒数（confirmed_menu_5m 必检）
    confirmed_age_seconds: float | None = None
    #: 启用 confirmed_menu_5m 非对称滞后准入政策（默认 False 保持 strict 兼容）
    use_confirmed_menu_policy: bool = False
    #: 跨腿共模估计误差相关性分层元数据（可选，缺省保持既有行为）
    correlation_meta: ParlayLegCorrelationMeta | None = None


@dataclass(frozen=True)
class AdmissionDecision:
    """单选项准入/拒单结论及显式拒绝码。"""

    admitted: bool
    reason_codes: tuple[str, ...]
    p_point: float
    sigma_p: float
    p_conservative: float
    ev_point: float
    ev_lower: float
    adverse_selection_flag: bool
    positive_steam_lag: bool = False
    steam_lag_note: str | None = None


@dataclass(frozen=True)
class ParlayAdmissionDecision:
    """同锚二串一整票税后准入结论。"""

    admitted: bool
    reason_codes: tuple[str, ...]
    leg_a: AdmissionDecision
    leg_b: AdmissionDecision
    p_joint_conservative: float
    joint_odds: float
    tax_cliff: TaxCliffEvaluation | None


def _check_confirmed_menu_age(
    confirmed_age_seconds: float | None,
    max_confirmed_age_seconds: float,
) -> str | None:
    if confirmed_age_seconds is None:
        return "confirmation_unknown"
    if (
        not math.isfinite(confirmed_age_seconds)
        or confirmed_age_seconds < 0.0
        or confirmed_age_seconds > max_confirmed_age_seconds
    ):
        return "stale_confirmation"
    return None


def _evaluate_steam_and_adverse(
    candidate: SelectionCandidate,
    *,
    adverse_drift_threshold: float,
    adverse_velocity_threshold: float,
    reasons: list[str],
) -> tuple[bool, bool, str | None]:
    """Check adverse drift/velocity trap and detect favorable sharp steam lag."""
    adverse_flag = False
    if candidate.sharp_prob_drift is not None and not math.isfinite(
        candidate.sharp_prob_drift
    ):
        reasons.append("drift_invalid")
    elif (
        candidate.sharp_prob_drift is not None
        and candidate.sharp_prob_drift <= -adverse_drift_threshold
        and not candidate.jc_repriced
    ):
        adverse_flag = True
        reasons.append("adverse_selection_stale_trap")

    vel = candidate.sharp_velocity_pp_per_15m
    if vel is not None and not math.isfinite(vel):
        reasons.append("velocity_invalid")
    elif (
        candidate.use_confirmed_menu_policy
        and not adverse_flag
        and not candidate.jc_repriced
        and vel is not None
        and vel <= -adverse_velocity_threshold
    ):
        adverse_flag = True
        reasons.append("adverse_selection_stale_trap")

    drift_ok = (
        candidate.sharp_prob_drift is not None
        and math.isfinite(candidate.sharp_prob_drift)
        and candidate.sharp_prob_drift > 0.0
    )
    vel_ok = (
        vel is not None
        and math.isfinite(vel)
        and vel >= DEFAULT_STEAM_LAG_MIN_VELOCITY_PP_PER_15M
    )
    positive_lag = (
        candidate.use_confirmed_menu_policy
        and not candidate.jc_repriced
        and not adverse_flag
        and candidate.synchronous_sharp_count >= DEFAULT_STEAM_LAG_MIN_SYNC_SHARP
        and (drift_ok or vel_ok)
        and STEAM_LAG_MIN_ODDS <= candidate.odds <= STEAM_LAG_MAX_ODDS
    )
    if not positive_lag:
        return adverse_flag, False, None

    parts = [f"sync_sharp={candidate.synchronous_sharp_count}"]
    if candidate.sharp_prob_drift is not None and math.isfinite(
        candidate.sharp_prob_drift
    ):
        parts.append(f"drift_pp={candidate.sharp_prob_drift * 100.0:+.2f}")
    if vel is not None and math.isfinite(vel):
        parts.append(f"vel_pp_15m={vel:+.2f}")
    parts.append(f"odds={candidate.odds:.2f}")
    return adverse_flag, True, ",".join(parts)


def evaluate_selection_admission(  # noqa: C901 - 保留显式准入门禁步骤
    candidate: SelectionCandidate,
    *,
    k: float = DEFAULT_K_CONSERVATIVE,
    max_sharp_age_minutes: float = DEFAULT_MAX_SHARP_AGE_MINUTES,
    adverse_drift_threshold: float = DEFAULT_ADVERSE_DRIFT_THRESHOLD,
    max_confirmed_age_seconds: float = DEFAULT_MAX_CONFIRMED_AGE_SECONDS,
    adverse_velocity_threshold: float = DEFAULT_ADVERSE_VELOCITY_THRESHOLD_PP_PER_15M,
    allow_soft_anchor: bool = False,
) -> AdmissionDecision:
    """
    执行 ``EV_lower`` 收缩准入、PIT 防穿越、停售与陈旧死水盘逆向选择拦截。

    固定整数让球线若为尖锐盘顺向支持（``sharp_prob_drift >= 0``），视为
    正常跨线错价；若尖锐盘逆向大幅下跌（``<= -threshold``）且竞彩未跟调，
    则以 ``adverse_selection_stale_trap`` 拦截。

    在 ``use_confirmed_menu_policy=True``（``confirmed_menu_5m``）模式下：
    - 要求本机 ``0 <= confirmed_age_seconds <= max_confirmed_age_seconds``；
    - 源端 ``published_at`` 保持未变不触发 ``stale_source_change``；
    - 尖锐漂移 ``<= -adverse_drift_threshold`` 或速度
      ``<= -adverse_velocity_threshold`` 且未跟调时以
      ``adverse_selection_stale_trap`` 硬拦；
    - 满足同步尖锐顺向急跌 + 主流低 FLB 赔率带 + ``ev_lower > 0`` 且准入通过
      时标注 ``positive_steam_lag = True``。
    """
    decision_utc = _require_aware_utc(candidate.decision_clock, "decision_clock")
    quote_utc = _require_aware_utc(candidate.quote_observed_at, "quote_observed_at")
    effective_cutoff = (
        min(decision_utc, _require_aware_utc(candidate.salestop_utc, "salestop_utc"))
        if candidate.salestop_utc is not None
        else decision_utc
    )

    reasons: list[str] = []
    p_cons, ev_point, ev_lower = compute_ev_lower(
        candidate.p_point, candidate.sigma_p, candidate.odds, k=k
    )

    if candidate.salestop_utc is not None and decision_utc >= candidate.salestop_utc:
        reasons.append("decision_past_salestop")
    if not candidate.is_open:
        reasons.append("market_suspended")
    if not candidate.identity_confirmed:
        reasons.append("unconfirmed_identity")
    if quote_utc > effective_cutoff:
        reasons.append("lookahead_rejected")
    if candidate.use_confirmed_menu_policy:
        confirm_err = _check_confirmed_menu_age(
            candidate.confirmed_age_seconds, max_confirmed_age_seconds
        )
        if confirm_err is not None:
            reasons.append(confirm_err)
    if candidate.competition_tier == "non_core" and candidate.anchor_tier in (
        "soft_only",
        "none",
    ):
        reasons.append("non_core_missing_sharp_anchor")
    elif candidate.anchor_tier == "none" or (
        candidate.anchor_tier == "soft_only" and not allow_soft_anchor
    ):
        reasons.append("no_sharp_anchor")
    if (
        not math.isfinite(candidate.sharp_quote_age_minutes)
        or candidate.sharp_quote_age_minutes < 0.0
    ):
        reasons.append("quote_age_invalid")
    elif candidate.sharp_quote_age_minutes > max_sharp_age_minutes:
        reasons.append("quote_stale")

    adverse_flag, positive_steam_lag, steam_lag_note = _evaluate_steam_and_adverse(
        candidate,
        adverse_drift_threshold=adverse_drift_threshold,
        adverse_velocity_threshold=adverse_velocity_threshold,
        reasons=reasons,
    )

    if ev_lower <= 0.0:
        reasons.append("ev_lower_non_positive")

    admitted = len(reasons) == 0
    if not admitted:
        positive_steam_lag = False
        steam_lag_note = None

    return AdmissionDecision(
        admitted=admitted,
        reason_codes=tuple(reasons),
        p_point=round(candidate.p_point, 6),
        sigma_p=round(candidate.sigma_p, 6),
        p_conservative=round(p_cons, 6),
        ev_point=round(ev_point, 6),
        ev_lower=round(ev_lower, 6),
        adverse_selection_flag=adverse_flag,
        positive_steam_lag=positive_steam_lag,
        steam_lag_note=steam_lag_note,
    )


def _append_unique(reasons: list[str], code: str) -> None:
    if code not in reasons:
        reasons.append(code)


def _parlay_structure_reasons(
    leg_a: SelectionCandidate,
    leg_b: SelectionCandidate,
    res_a: AdmissionDecision,
    res_b: AdmissionDecision,
    min_leg_ev_lower: float,
) -> list[str]:
    reasons: list[str] = []
    if leg_a.fixture_id == leg_b.fixture_id:
        reasons.append("same_fixture_parlay")
    grp_a = leg_a.correlation_group or leg_a.fixture_id
    grp_b = leg_b.correlation_group or leg_b.fixture_id
    if grp_a == grp_b:
        reasons.append("correlated_parlay_legs")
    if _require_aware_utc(leg_a.decision_clock, "leg_a.decision_clock") != (
        _require_aware_utc(leg_b.decision_clock, "leg_b.decision_clock")
    ):
        reasons.append("mismatched_decision_anchor")
    salestops = [
        _require_aware_utc(s, "salestop_utc")
        for s in (leg_a.salestop_utc, leg_b.salestop_utc)
        if s is not None
    ]
    shared_stop = min(salestops) if salestops else None
    for label, leg, res in (("leg_a", leg_a, res_a), ("leg_b", leg_b, res_b)):
        if (
            shared_stop is not None
            and _require_aware_utc(leg.quote_observed_at, "quote_observed_at")
            > shared_stop
        ):
            _append_unique(reasons, f"{label}:lookahead_rejected")
        for r in res.reason_codes:
            if r != "ev_lower_non_positive":
                _append_unique(reasons, f"{label}:{r}")
        if res.ev_lower <= max(0.0, min_leg_ev_lower):
            reasons.append(f"{label}:ev_below_floor")
    return reasons


def evaluate_two_leg_parlay(  # noqa: PLR0913 显式跨阶开关与单源税阶参数
    leg_a: SelectionCandidate,
    leg_b: SelectionCandidate,
    *,
    stake: float,
    same_group_existing_prize: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
    rho_stress: float = 0.0,
    max_sharp_age_minutes: float = DEFAULT_MAX_SHARP_AGE_MINUTES,
    min_leg_ev_lower: float = 0.0,
    allow_cross_cliff_override: bool = False,
) -> ParlayAdmissionDecision:
    """
    同锚低抽水二串一整票税后准入（复用联合不确定度与税阶悬崖单源）。

    两腿须共享同一决策锚、来自不同赛事且无强相关同组风险。每腿及
    联合税后 ``EV_lower`` 必须严格为正且绝不
    落入 ``[¥10,000.01, ¥12,500.00]`` 税阶死区。跨 ``¥12,500`` 需显式授权。
    """
    if not math.isfinite(stake) or stake < 0.0:
        raise ValueError(f"stake 须为非负有限数，收到 {stake}")
    res_a = evaluate_selection_admission(
        leg_a, k=k, max_sharp_age_minutes=max_sharp_age_minutes
    )
    res_b = evaluate_selection_admission(
        leg_b, k=k, max_sharp_age_minutes=max_sharp_age_minutes
    )
    reasons = _parlay_structure_reasons(leg_a, leg_b, res_a, res_b, min_leg_ev_lower)

    eff_rho_stress = resolve_common_mode_rho_stress(
        leg_a.correlation_meta,
        leg_b.correlation_meta,
        explicit_rho_stress=rho_stress,
    )
    est = joint_parlay_uncertainty(
        [leg_a.p_point, leg_b.p_point],
        [leg_a.sigma_p, leg_b.sigma_p],
        rho_stress=eff_rho_stress,
        k=k,
    )
    p_joint = est.p_joint_lower
    joint_odds = leg_a.odds * leg_b.odds
    ev_lo_joint = p_joint * joint_odds - 1.0
    cliff: TaxCliffEvaluation | None = None
    if stake > 0.0:
        cliff = evaluate_tax_cliff(
            [leg_a.odds, leg_b.odds],
            stake,
            same_group_existing_prize=same_group_existing_prize,
            conservative_prob=p_joint,
        )
        if cliff.blocked_by_default:
            reasons.append("tax_cliff_dead_zone")
        if cliff.zone == "above_cliff" and not (
            allow_cross_cliff_override and cliff.allow_cross_cliff_override
        ):
            reasons.append("tax_cliff_above_cliff_unconfirmed")
        if cliff.after_tax_ev is None or cliff.after_tax_ev <= 0.0:
            reasons.append("after_tax_ev_non_positive")
    elif ev_lo_joint <= 0.0:
        reasons.append("after_tax_ev_non_positive")

    return ParlayAdmissionDecision(
        admitted=len(reasons) == 0,
        reason_codes=tuple(reasons),
        leg_a=res_a,
        leg_b=res_b,
        p_joint_conservative=round(p_joint, 6),
        joint_odds=round(joint_odds, 4),
        tax_cliff=cliff,
    )


# ---------------------------------------------------------------------------
# MD-08 / Ex-6: 竞彩非单固 2串1 整票税后最优低损配腿推荐器
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CompanionPrimaryLeg:
    """主腿输入（通常为选注坞内唯一的非单固 HAD/HHAD 腿）。"""

    fixture_id: int
    business_date: str
    market_code: str
    selection_code: str
    odds: float
    p_conservative: float
    goal_line: float | None = None
    p_hat: float | None = None
    sigma_p: float = 0.0
    correlation_meta: ParlayLegCorrelationMeta | None = None


@dataclass(frozen=True)
class CompanionPoolOption:
    """在售配腿候选选项（仅限未过 SaleStop 的 HAD / HHAD）。"""

    fixture_id: int
    match_code: str
    business_date: str
    home_team: str
    away_team: str
    kickoff_utc: str
    market_code: str
    selection_code: str
    odds: float
    p_conservative: float
    goal_line: float | None = None
    p_hat: float | None = None
    sigma_p: float = 0.0
    is_single: bool = False
    is_open: bool = True
    adverse_selection_trap: bool = False
    anchor_tier: AnchorTier = "pinnacle"
    competition_tier: CompetitionLiquidityTier = "tier1"
    correlation_meta: ParlayLegCorrelationMeta | None = None


@dataclass(frozen=True)
class RankedCompanionLeg:
    """Top-K 2串1 整票税后最优低损配腿候选。"""

    option: CompanionPoolOption
    leg_friction: float
    joint_odds: float
    joint_p_conservative: float
    joint_after_tax_ev_lower: float
    tax_zone: str
    same_group_existing_prize: float
    joint_tax_group: str
    shifts_tax_group: bool


def _resolve_companion_leg(
    p_conservative: float,
    p_hat: float | None,
    sigma_p: float,
    k: float,
) -> tuple[float, float, float] | None:
    if not (math.isfinite(p_conservative) and math.isfinite(sigma_p)):
        return None
    if sigma_p < 0.0:
        raise ValueError(f"sigma_p 须为非负有限数，收到 {sigma_p}")
    sigma = sigma_p
    if p_hat is not None:
        if not math.isfinite(p_hat) or not 0.0 < p_hat <= 1.0:
            return None
        p_h = p_hat
        p_c = max(0.0, min(p_conservative, p_h - max(0.0, k) * sigma))
    else:
        if not 0.0 < p_conservative <= 1.0:
            return None
        p_h = min(1.0, p_conservative + max(0.0, k) * sigma)
        p_c = p_conservative
    if p_c <= 0.0:
        return None
    return p_h, sigma, p_c


def _companion_ev_admitted(
    opt_ev_lower: float,
    *,
    companion_mode: CompanionMode,
    epsilon_max: float,
) -> bool:
    if companion_mode == "strict_dual_positive":
        return opt_ev_lower > 0.0
    return opt_ev_lower >= -epsilon_max


def _score_companion_option(  # noqa: PLR0913 - 传递已校验的配腿策略参数
    primary: CompanionPrimaryLeg,
    pri_dist: tuple[float, float, float],
    opt: CompanionPoolOption,
    *,
    stake: float,
    mode: str,
    bets: list[OpenLiveTaxBet],
    companion_mode: CompanionMode,
    epsilon_max: float,
    min_joint_ev_lower: float,
    rho_stress: float,
    k: float,
) -> RankedCompanionLeg | None:
    if (
        opt.fixture_id == primary.fixture_id
        or not opt.is_open
        or opt.adverse_selection_trap
        or opt.anchor_tier in ("none", "soft_only")
        or opt.odds <= 1.0
    ):
        return None
    opt_dist = _resolve_companion_leg(opt.p_conservative, opt.p_hat, opt.sigma_p, k)
    if opt_dist is None:
        return None
    opt_p_hat, opt_sigma, opt_p_cons = opt_dist
    opt_ev_lower = opt.odds * opt_p_cons - 1.0
    if not _companion_ev_admitted(
        opt_ev_lower, companion_mode=companion_mode, epsilon_max=epsilon_max
    ):
        return None
    pri_p_hat, pri_sigma, _ = pri_dist
    joint_group = max(primary.business_date, opt.business_date)
    existing = (
        compute_conditional_tax_group_prize(
            bets,
            target_tax_group=joint_group,
            draft_legs=[
                TaxLegRef(
                    fixture_id=primary.fixture_id,
                    market_code=primary.market_code,
                    selection_code=primary.selection_code,
                    goal_line=primary.goal_line,
                ),
                TaxLegRef(
                    fixture_id=opt.fixture_id,
                    market_code=opt.market_code,
                    selection_code=opt.selection_code,
                    goal_line=opt.goal_line,
                ),
            ],
        )
        if mode == "live" and bets
        else 0.0
    )
    eff_rho_stress = resolve_common_mode_rho_stress(
        primary.correlation_meta,
        opt.correlation_meta,
        explicit_rho_stress=rho_stress,
    )
    est = joint_parlay_uncertainty(
        [pri_p_hat, opt_p_hat],
        [pri_sigma, opt_sigma],
        rho_stress=eff_rho_stress,
        k=k,
    )
    cliff = evaluate_tax_cliff(
        [primary.odds, opt.odds],
        stake,
        same_group_existing_prize=existing,
        conservative_prob=est.p_joint_lower,
    )
    if cliff.blocked_by_default or cliff.after_tax_ev is None:
        return None
    min_req = (
        min_joint_ev_lower
        if companion_mode == "bounded_friction" and opt_ev_lower <= 0.0
        else 0.0
    )
    if cliff.after_tax_ev < min_req if min_req > 0.0 else cliff.after_tax_ev <= 0.0:
        return None
    return RankedCompanionLeg(
        option=opt,
        leg_friction=round(opt_ev_lower, 4),
        joint_odds=round(primary.odds * opt.odds, 4),
        joint_p_conservative=round(est.p_joint_lower, 6),
        joint_after_tax_ev_lower=cliff.after_tax_ev,
        tax_zone=cliff.zone,
        same_group_existing_prize=existing,
        joint_tax_group=joint_group,
        shifts_tax_group=joint_group > primary.business_date,
    )


def rank_companion_legs(  # noqa: PLR0913 - 显式双模式策略参数与统一不确定度传播
    primary: CompanionPrimaryLeg,
    pool: list[CompanionPoolOption],
    *,
    stake: float,
    mode: str = "paper",
    open_tax_bets: list[OpenLiveTaxBet] | None = None,
    top_k: int = 3,
    companion_mode: CompanionMode = DEFAULT_COMPANION_MODE,
    epsilon_max: float = DEFAULT_BOUNDED_FRICTION_EPSILON_MAX,
    min_joint_ev_lower: float = DEFAULT_BOUNDED_FRICTION_MIN_JOINT_EV,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> list[RankedCompanionLeg]:
    """
    从合法在售池筛选并按整票税后保守 ``EV_lower`` 降序返回 Top-K 低损配腿。

    - ``strict_dual_positive``（生产与纸面默认）：主副腿均须独立 ``EV_lower > 0``，
      且经 ``joint_parlay_uncertainty`` 合成的整票税后 ``EV_lower > 0``；
    - ``bounded_friction``（仅限离线开发集研究对比，灰区 G4）：副腿允许
      ``-epsilon_max <= EV_lower <= 0``（仍禁逆向急跌陷阱与缺尖锐锚），但整票税后
      联合 ``EV_lower`` 须达到 ``min_joint_ev_lower > 0``。
    """
    if companion_mode not in ("strict_dual_positive", "bounded_friction"):
        raise ValueError(f"非法 companion_mode: {companion_mode}")
    if not math.isfinite(epsilon_max) or epsilon_max < 0.0:
        raise ValueError(f"epsilon_max 须为非负有限数，收到 {epsilon_max}")
    if not math.isfinite(min_joint_ev_lower) or min_joint_ev_lower <= 0.0:
        raise ValueError(f"min_joint_ev_lower 须为正有限数，收到 {min_joint_ev_lower}")
    pri_dist = _resolve_companion_leg(
        primary.p_conservative, primary.p_hat, primary.sigma_p, k
    )
    if pri_dist is None or primary.odds <= 1.0 or primary.odds * pri_dist[2] <= 1.0:
        return []

    bets = open_tax_bets or []
    ranked: list[RankedCompanionLeg] = []
    for opt in pool:
        item = _score_companion_option(
            primary,
            pri_dist,
            opt,
            stake=stake,
            mode=mode,
            bets=bets,
            companion_mode=companion_mode,
            epsilon_max=epsilon_max,
            min_joint_ev_lower=min_joint_ev_lower,
            rho_stress=rho_stress,
            k=k,
        )
        if item is not None:
            ranked.append(item)
    ranked.sort(
        key=lambda item: (
            item.joint_after_tax_ev_lower,
            item.leg_friction,
            -item.option.odds,
        ),
        reverse=True,
    )
    return ranked[: max(1, top_k)]
