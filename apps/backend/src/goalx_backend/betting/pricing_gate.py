"""
EV_lower 收缩准入、陈旧死水盘逆向拦截与同锚二串一门禁（Ticket 15 / Rules R4 & R5）。

纯领域计算：零 SQL、零网络。复用 ``betting.tax_cliff.evaluate_tax_cliff`` 单源规则。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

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


def _require_aware_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 必须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def joint_parlay_uncertainty(
    p_a: float, sigma_a: float, p_b: float, sigma_b: float
) -> tuple[float, float]:
    """二串一独立腿联合点估计与一阶误差传播 ``(p_joint, sigma_joint)`` 单源定义。"""
    p_joint = p_a * p_b
    sigma_joint = math.hypot(p_b * max(0.0, sigma_a), p_a * max(0.0, sigma_b))
    return p_joint, sigma_joint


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
    if odds <= 1.0:
        raise ValueError(f"十进制赔率须 > 1.0，收到 {odds}")
    p_cons = max(0.0, min(1.0, prob - max(0.0, k) * max(0.0, sigma_p)))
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


def evaluate_selection_admission(  # noqa: C901
    candidate: SelectionCandidate,
    *,
    k: float = DEFAULT_K_CONSERVATIVE,
    max_sharp_age_minutes: float = DEFAULT_MAX_SHARP_AGE_MINUTES,
    adverse_drift_threshold: float = DEFAULT_ADVERSE_DRIFT_THRESHOLD,
    allow_soft_anchor: bool = False,
) -> AdmissionDecision:
    """
    执行 ``EV_lower`` 收缩准入、PIT 防穿越、停售与陈旧死水盘逆向选择拦截。

    固定整数让球线若为尖锐盘顺向支持（``sharp_prob_drift >= 0``），视为
    正常跨线错价；若尖锐盘逆向大幅下跌（``<= -threshold``）且竞彩未跟调，
    则以 ``adverse_selection_stale_trap`` 拦截。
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

    if ev_lower <= 0.0:
        reasons.append("ev_lower_non_positive")

    return AdmissionDecision(
        admitted=len(reasons) == 0,
        reason_codes=tuple(reasons),
        p_point=round(candidate.p_point, 6),
        sigma_p=round(candidate.sigma_p, 6),
        p_conservative=round(p_cons, 6),
        ev_point=round(ev_point, 6),
        ev_lower=round(ev_lower, 6),
        adverse_selection_flag=adverse_flag,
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
    max_sharp_age_minutes: float = DEFAULT_MAX_SHARP_AGE_MINUTES,
    min_leg_ev_lower: float = 0.0,
    allow_cross_cliff_override: bool = False,
) -> ParlayAdmissionDecision:
    """
    同锚低抽水二串一整票税后准入（复用 ``evaluate_tax_cliff`` 单源）。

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

    p_joint = res_a.p_conservative * res_b.p_conservative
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
    is_single: bool = False
    is_open: bool = True
    adverse_selection_trap: bool = False
    anchor_tier: AnchorTier = "pinnacle"
    competition_tier: CompetitionLiquidityTier = "tier1"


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


def rank_companion_legs(
    primary: CompanionPrimaryLeg,
    pool: list[CompanionPoolOption],
    *,
    stake: float,
    mode: str = "paper",
    open_tax_bets: list[OpenLiveTaxBet] | None = None,
    top_k: int = 3,
) -> list[RankedCompanionLeg]:
    """
    从合法在售池筛选并按整票税后保守 ``EV_lower`` 降序返回 Top-K 低损配腿。

    硬排除：同场、停售/关盘、逆向选择陷阱、缺失尖锐锚（含非核心缺锚）、
    万元死区阻断项及税后 ``EV_lower <= 0`` 组合。
    """
    bets = open_tax_bets or []
    ranked: list[RankedCompanionLeg] = []
    for opt in pool:
        if opt.fixture_id == primary.fixture_id:
            continue
        if not opt.is_open or opt.adverse_selection_trap:
            continue
        if opt.anchor_tier == "none":
            continue
        if opt.anchor_tier == "soft_only":
            continue
        if (
            opt.odds <= 1.0
            or not 0.0 < opt.p_conservative <= 1.0
            or not 0.0 < primary.p_conservative <= 1.0
            or opt.odds * opt.p_conservative <= 1.0
            or primary.odds * primary.p_conservative <= 1.0
        ):
            continue
        joint_group = max(primary.business_date, opt.business_date)
        existing = 0.0
        if mode == "live" and bets:
            existing = compute_conditional_tax_group_prize(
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
        p_joint = max(0.0, min(1.0, primary.p_conservative * opt.p_conservative))
        cliff = evaluate_tax_cliff(
            [primary.odds, opt.odds],
            stake,
            same_group_existing_prize=existing,
            conservative_prob=p_joint,
        )
        if cliff.blocked_by_default:
            continue
        if cliff.after_tax_ev is None or cliff.after_tax_ev <= 0.0:
            continue
        leg_friction = round(opt.p_conservative * opt.odds - 1.0, 4)
        ranked.append(
            RankedCompanionLeg(
                option=opt,
                leg_friction=leg_friction,
                joint_odds=round(primary.odds * opt.odds, 4),
                joint_p_conservative=round(p_joint, 4),
                joint_after_tax_ev_lower=cliff.after_tax_ev,
                tax_zone=cliff.zone,
                same_group_existing_prize=existing,
                joint_tax_group=joint_group,
                shifts_tax_group=joint_group > primary.business_date,
            )
        )
    ranked.sort(
        key=lambda item: (
            item.joint_after_tax_ev_lower,
            item.leg_friction,
            -item.option.odds,
        ),
        reverse=True,
    )
    return ranked[: max(1, top_k)]
