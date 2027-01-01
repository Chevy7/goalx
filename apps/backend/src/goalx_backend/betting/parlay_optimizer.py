"""
竞彩跨池确定性占优比价、全局 2串1 最大权图匹配与跨期移税/错时期权（Ticket 05 / Ex-E5）。

纯领域计算：零 SQL、零网络。复用 ``betting.tax_cliff.evaluate_tax_cliff``、
``betting.pricing_gate.joint_parlay_uncertainty`` 与 ``markets.BASE_TICKET_YUAN``。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from goalx_backend.betting.pricing_gate import (
    ParlayLegCorrelationMeta,
    joint_parlay_uncertainty,
    resolve_common_mode_rho_stress,
)
from goalx_backend.betting.tax_cliff import TaxZone, evaluate_tax_cliff
from goalx_backend.markets import BASE_TICKET_YUAN
from goalx_backend.modelling.pricing_kernel import DEFAULT_K_CONSERVATIVE, AnchorTier

_DOMINANCE_EPS = 1e-6
_MIN_CROSS_POOL_BUDGET = 4
_SEQUENTIAL_HEDGE_MIN_SECONDS = 135 * 60
_MIN_SIGNAL_TTL_SECONDS = 60
_MAX_SIGNAL_TTL_SECONDS = 1800

DominanceRoute = Literal["direct", "dominant_synthetic_route"]
CrossPoolGoalLine = Literal[-1, 1]
CrossPoolSide = Literal["h", "a"]


@dataclass(frozen=True)
class SyntheticSplitLeg:
    """跨池荷兰赌合成路线中的单票分拆腿（官方 ¥2 偶数元）。"""

    market_code: Literal["had", "hhad"]
    selection_code: Literal["h", "d", "a"]
    goal_line: float | None
    odds: float
    stake_yuan: int
    net_payout_after_tax: float


@dataclass(frozen=True)
class CrossPoolDominanceResult:
    """同场 HAD vs HHAD(±1) 确定性占优比价结果。"""

    fixture_id: int
    goal_line: CrossPoolGoalLine
    event_key: str
    budget_yuan: int
    direct_market: Literal["had", "hhad"]
    direct_selection: Literal["h", "a"]
    direct_odds: float
    recommended_route: DominanceRoute
    has_dominant_synthetic: bool
    direct_net_payout: float
    synthetic_worst_branch_net_payout: float
    synthetic_best_branch_net_payout: float
    synthetic_splits: tuple[SyntheticSplitLeg, ...]
    advantage_yuan: float


@dataclass(frozen=True)
class ParlayLegNode:
    """全局 2串1 图匹配中的候选腿节点。"""

    leg_ref: str
    fixture_id: int
    business_date: str
    home_team: str
    away_team: str
    kickoff_utc: datetime
    menu_batch_id: str
    market_code: str
    selection_code: str
    odds: float
    p_hat: float
    sigma_p: float
    goal_line: float | None = None
    correlation_group: str | None = None
    sharp_velocity_pp_per_15m: float = 0.0
    is_open: bool = True
    parlay_eligible: bool = True
    adverse_selection_trap: bool = False
    anchor_tier: AnchorTier = "pinnacle"
    correlation_meta: ParlayLegCorrelationMeta | None = None


@dataclass(frozen=True)
class MatchedParlayCandidate:
    """全局 2串1 匹配边权与票级博弈属性（对齐 spec.md Section 04）。"""

    leg_a_ref: str
    leg_b_ref: str
    joint_tax_group: str
    shifts_tax_group: bool
    sequential_hedgeable: bool
    leg2_lock_profit_max_no_price: float | None
    signal_ttl_seconds: int
    walk_away_joint_odds_floor: float
    expected_after_tax_log_utility_gain: float
    joint_odds: float = 0.0
    p_joint_lower: float = 0.0
    after_tax_ev_lower: float = 0.0
    tax_zone: TaxZone = "tax_free"
    same_group_existing_prize: float = 0.0
    stake_yuan: float = 0.0


def _validate_odds(value: float, label: str) -> float:
    if not math.isfinite(value) or value <= 1.0:
        raise ValueError(f"{label} 赔率须 > 1.0 且为有限数，收到 {value}")
    return float(value)


def _require_utc(dt: datetime, label: str) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} 须为带时区时间戳，收到 naive datetime: {dt}")
    return dt.astimezone(UTC)


def _require_price(mapping: Mapping[str, float], key: str, label: str) -> float:
    if key not in mapping:
        raise ValueError(f"缺少赔率 {label}[{key!r}]")
    return _validate_odds(mapping[key], f"{label}[{key!r}]")


def _single_net_payout(
    odds: float, stake_yuan: int, *, same_group_existing_prize: float
) -> float:
    """复用税阶悬崖单源，按 ¥2 基础票银行家舍入后计算税后净派彩。"""
    return evaluate_tax_cliff(
        [odds],
        float(stake_yuan),
        same_group_existing_prize=same_group_existing_prize,
    ).net_payout_after_tax


def _resolve_cross_pool_pair(
    *,
    goal_line: CrossPoolGoalLine,
    direct_side: CrossPoolSide,
    had_odds: Mapping[str, float],
    hhad_odds: Mapping[str, float],
) -> tuple[
    str,
    Literal["had", "hhad"],
    Literal["h", "a"],
    float,
    tuple[Literal["had", "hhad"], Literal["h", "d", "a"], float | None, float],
    tuple[Literal["had", "hhad"], Literal["h", "d", "a"], float | None, float],
]:
    if goal_line == -1 and direct_side == "h":
        return (
            "home_win",
            "had",
            "h",
            _require_price(had_odds, "h", "had_odds"),
            ("hhad", "h", -1.0, _require_price(hhad_odds, "h", "hhad_odds")),
            ("hhad", "d", -1.0, _require_price(hhad_odds, "d", "hhad_odds")),
        )
    if goal_line == -1 and direct_side == "a":
        return (
            "away_or_draw",
            "hhad",
            "a",
            _require_price(hhad_odds, "a", "hhad_odds"),
            ("had", "a", None, _require_price(had_odds, "a", "had_odds")),
            ("had", "d", None, _require_price(had_odds, "d", "had_odds")),
        )
    if goal_line == 1 and direct_side == "h":
        return (
            "home_or_draw",
            "hhad",
            "h",
            _require_price(hhad_odds, "h", "hhad_odds"),
            ("had", "h", None, _require_price(had_odds, "h", "had_odds")),
            ("had", "d", None, _require_price(had_odds, "d", "had_odds")),
        )
    return (
        "away_win",
        "had",
        "a",
        _require_price(had_odds, "a", "had_odds"),
        ("hhad", "a", 1.0, _require_price(hhad_odds, "a", "hhad_odds")),
        ("hhad", "d", 1.0, _require_price(hhad_odds, "d", "hhad_odds")),
    )


def check_cross_pool_dominance(
    *,
    fixture_id: int,
    goal_line: CrossPoolGoalLine,
    direct_side: CrossPoolSide,
    had_odds: Mapping[str, float],
    hhad_odds: Mapping[str, float],
    budget_yuan: int,
    same_group_existing_prize: float = 0.0,
) -> CrossPoolDominanceResult:
    """
    比较同场同时在售的 HAD 与 HHAD(±1) 在同一获胜事件集合下的直购 vs 荷兰赌合成回报。

    预算 ``budget_yuan`` 必须为 ``>= 4`` 的偶数整数元；穷举全部合法整数分拆
    ``(2*m, B - 2*m)``，按官方 ``¥2`` 基础票舍入与同计税组税后回报评估互斥分支。
    仅当合成方案最差命中分支净回报严格高于直购 ``+1e-6`` 时才推荐合成路线。
    """
    if goal_line not in (-1, 1):
        raise ValueError(f"goal_line 仅支持 -1 或 +1，收到 {goal_line}")
    if direct_side not in ("h", "a"):
        raise ValueError(f"direct_side 仅支持 'h' 或 'a'，收到 {direct_side}")
    if not isinstance(budget_yuan, int) or isinstance(budget_yuan, bool):
        raise ValueError(f"budget_yuan 须为整数，收到 {budget_yuan!r}")
    if budget_yuan < _MIN_CROSS_POOL_BUDGET:
        raise ValueError(f"budget_yuan 须 >= 4（拆两票各至少 ¥2），收到 {budget_yuan}")
    if budget_yuan % BASE_TICKET_YUAN != 0:
        raise ValueError(f"budget_yuan 须为 ¥2 的偶数整数元，收到 {budget_yuan}")
    if not math.isfinite(same_group_existing_prize) or same_group_existing_prize < 0.0:
        raise ValueError(
            "same_group_existing_prize 须为非负有限数，"
            f"收到 {same_group_existing_prize}"
        )

    event_key, direct_market, direct_sel, direct_odds, leg1_spec, leg2_spec = (
        _resolve_cross_pool_pair(
            goal_line=goal_line,
            direct_side=direct_side,
            had_odds=had_odds,
            hhad_odds=hhad_odds,
        )
    )
    direct_net = _single_net_payout(
        direct_odds, budget_yuan, same_group_existing_prize=same_group_existing_prize
    )

    best_tuple: tuple[float, float, int, float, float] | None = None
    max_m = budget_yuan // BASE_TICKET_YUAN - 1
    for m in range(1, max_m + 1):
        s1 = m * BASE_TICKET_YUAN
        s2 = budget_yuan - s1
        p1 = _single_net_payout(
            leg1_spec[3], s1, same_group_existing_prize=same_group_existing_prize
        )
        p2 = _single_net_payout(
            leg2_spec[3], s2, same_group_existing_prize=same_group_existing_prize
        )
        worst = min(p1, p2)
        best = max(p1, p2)
        # Maximize worst-case branch payout; tie-break by best-case payout.
        if best_tuple is None or (worst, best) > (best_tuple[0], best_tuple[1]):
            best_tuple = (worst, best, s1, p1, p2)

    if best_tuple is None:  # pragma: no cover - guarded by budget_yuan >= 4
        raise ValueError("无法构造合法偶数元分拆")

    synth_worst, synth_best, s1, p1, p2 = best_tuple
    s2 = budget_yuan - s1
    has_dominant = synth_worst > direct_net + _DOMINANCE_EPS
    route: DominanceRoute = "dominant_synthetic_route" if has_dominant else "direct"
    advantage = round(synth_worst - direct_net, 2)

    return CrossPoolDominanceResult(
        fixture_id=fixture_id,
        goal_line=goal_line,
        event_key=event_key,
        budget_yuan=budget_yuan,
        direct_market=direct_market,
        direct_selection=direct_sel,
        direct_odds=direct_odds,
        recommended_route=route,
        has_dominant_synthetic=has_dominant,
        direct_net_payout=round(direct_net, 2),
        synthetic_worst_branch_net_payout=round(synth_worst, 2),
        synthetic_best_branch_net_payout=round(synth_best, 2),
        synthetic_splits=(
            SyntheticSplitLeg(
                market_code=leg1_spec[0],
                selection_code=leg1_spec[1],
                goal_line=leg1_spec[2],
                odds=leg1_spec[3],
                stake_yuan=s1,
                net_payout_after_tax=round(p1, 2),
            ),
            SyntheticSplitLeg(
                market_code=leg2_spec[0],
                selection_code=leg2_spec[1],
                goal_line=leg2_spec[2],
                odds=leg2_spec[3],
                stake_yuan=s2,
                net_payout_after_tax=round(p2, 2),
            ),
        ),
        advantage_yuan=advantage,
    )


def _node_teams(node: ParlayLegNode) -> frozenset[str]:
    names = {
        name.strip().lower()
        for name in (node.home_team, node.away_team)
        if name and name.strip()
    }
    return frozenset(names)


def _node_eligible(node: ParlayLegNode) -> bool:
    return (
        node.is_open
        and node.parlay_eligible
        and not node.adverse_selection_trap
        and node.anchor_tier not in ("none", "soft_only")
        and math.isfinite(node.odds)
        and node.odds > 1.0
        and math.isfinite(node.p_hat)
        and 0.0 < node.p_hat < 1.0
        and math.isfinite(node.sigma_p)
        and node.sigma_p >= 0.0
    )


def _compute_signal_ttl_seconds(vel_a: float, vel_b: float) -> int:
    max_vel = max(abs(vel_a), abs(vel_b))
    if not math.isfinite(max_vel) or max_vel <= 0.0:
        return _MAX_SIGNAL_TTL_SECONDS
    raw = round(float(_MAX_SIGNAL_TTL_SECONDS) / (1.0 + max_vel))
    return max(_MIN_SIGNAL_TTL_SECONDS, min(_MAX_SIGNAL_TTL_SECONDS, int(raw)))


def _pairs_compatible(u: ParlayLegNode, v: ParlayLegNode) -> bool:
    if u.menu_batch_id != v.menu_batch_id or u.fixture_id == v.fixture_id:
        return False
    if _node_teams(u) & _node_teams(v):
        return False
    return not (
        u.correlation_group
        and v.correlation_group
        and u.correlation_group == v.correlation_group
    )


def _evaluate_pair_edge(
    u: ParlayLegNode,
    v: ParlayLegNode,
    *,
    stake_yuan: float,
    bankroll_yuan: float,
    existing_prize_by_tax_group: Mapping[str, float],
    rho_stress: float,
    k: float,
) -> MatchedParlayCandidate | None:
    if not _pairs_compatible(u, v):
        return None

    ko_u = _require_utc(u.kickoff_utc, f"leg[{u.leg_ref}].kickoff_utc")
    ko_v = _require_utc(v.kickoff_utc, f"leg[{v.leg_ref}].kickoff_utc")
    early, late = (u, v) if (ko_u, u.leg_ref) <= (ko_v, v.leg_ref) else (v, u)
    ko_early, ko_late = (ko_u, ko_v) if early is u else (ko_v, ko_u)

    eff_rho_stress = resolve_common_mode_rho_stress(
        early.correlation_meta,
        late.correlation_meta,
        explicit_rho_stress=rho_stress,
    )
    est = joint_parlay_uncertainty(
        [early.p_hat, late.p_hat],
        [early.sigma_p, late.sigma_p],
        rho_stress=eff_rho_stress,
        k=k,
    )
    if est.p_joint_lower <= 0.0:
        return None

    joint_tax_group = max(early.business_date, late.business_date)
    shifts_tax_group = early.business_date != late.business_date
    existing_prize = max(
        0.0, float(existing_prize_by_tax_group.get(joint_tax_group, 0.0))
    )

    cliff = evaluate_tax_cliff(
        [early.odds, late.odds],
        stake_yuan,
        same_group_existing_prize=existing_prize,
        conservative_prob=est.p_joint_lower,
    )
    if (
        cliff.blocked_by_default
        or cliff.after_tax_ev is None
        or cliff.after_tax_ev <= 0
    ):
        return None

    eff_bankroll = max(bankroll_yuan, stake_yuan + 1.0)
    win_delta = cliff.net_payout_after_tax - stake_yuan
    loss_delta = -stake_yuan
    if win_delta / eff_bankroll <= -1.0 or loss_delta / eff_bankroll <= -1.0:
        return None
    log_utility_gain = est.p_joint_lower * math.log1p(win_delta / eff_bankroll) + (
        1.0 - est.p_joint_lower
    ) * math.log1p(loss_delta / eff_bankroll)
    if not math.isfinite(log_utility_gain) or log_utility_gain <= 0.0:
        return None

    sequential_hedgeable = (
        abs((ko_late - ko_early).total_seconds()) >= _SEQUENTIAL_HEDGE_MIN_SECONDS
    )
    joint_odds = early.odds * late.odds
    lock_profit_max_no: float | None = (
        round(1.0 - 1.0 / joint_odds, 6) if sequential_hedgeable else None
    )
    ttl_seconds = _compute_signal_ttl_seconds(
        early.sharp_velocity_pp_per_15m, late.sharp_velocity_pp_per_15m
    )
    floor = (
        cliff.walk_away_odds_floor
        if cliff.walk_away_odds_floor is not None
        else math.ceil((1.0 / est.p_joint_lower) * 100.0 - 1e-12) / 100.0
    )

    return MatchedParlayCandidate(
        leg_a_ref=early.leg_ref,
        leg_b_ref=late.leg_ref,
        joint_tax_group=joint_tax_group,
        shifts_tax_group=shifts_tax_group,
        sequential_hedgeable=sequential_hedgeable,
        leg2_lock_profit_max_no_price=lock_profit_max_no,
        signal_ttl_seconds=ttl_seconds,
        walk_away_joint_odds_floor=floor,
        expected_after_tax_log_utility_gain=round(log_utility_gain, 8),
        joint_odds=round(joint_odds, 4),
        p_joint_lower=round(est.p_joint_lower, 6),
        after_tax_ev_lower=cliff.after_tax_ev,
        tax_zone=cliff.zone,
        same_group_existing_prize=round(existing_prize, 2),
        stake_yuan=round(stake_yuan, 2),
    )


@dataclass(frozen=True)
class _GraphEdge:
    fixture_a: int
    fixture_b: int
    teams: frozenset[str]
    weight: float
    candidate: MatchedParlayCandidate


def _edge_conflicts(
    edge: _GraphEdge, used_fixtures: set[int], used_teams: set[str]
) -> bool:
    return (
        edge.fixture_a in used_fixtures
        or edge.fixture_b in used_fixtures
        or bool(edge.teams & used_teams)
    )


def _matching_upper_bound(
    ordered: Sequence[_GraphEdge],
    start_idx: int,
    n_fixtures: int,
    used_fixtures: set[int],
    used_teams: set[str],
) -> float:
    max_more = (n_fixtures - len(used_fixtures)) // 2
    if max_more <= 0:
        return 0.0
    max_by_fixture: dict[int, float] = {}
    valid_weights: list[float] = []
    for edge in ordered[start_idx:]:
        if _edge_conflicts(edge, used_fixtures, used_teams):
            continue
        valid_weights.append(edge.weight)
        max_by_fixture[edge.fixture_a] = max(
            max_by_fixture.get(edge.fixture_a, 0.0), edge.weight
        )
        max_by_fixture[edge.fixture_b] = max(
            max_by_fixture.get(edge.fixture_b, 0.0), edge.weight
        )
    if not valid_weights:
        return 0.0
    return min(sum(valid_weights[:max_more]), 0.5 * sum(max_by_fixture.values()))


def _solve_max_weight_matching(
    edges: list[_GraphEdge],
) -> list[MatchedParlayCandidate]:
    """Deterministic exact branch-and-bound max-weight disjoint matching."""
    if not edges:
        return []
    ordered = sorted(
        edges,
        key=lambda e: (-e.weight, e.candidate.leg_a_ref, e.candidate.leg_b_ref),
    )
    n_edges = len(ordered)
    n_fixtures = len({f for e in ordered for f in (e.fixture_a, e.fixture_b)})
    best_weight = 0.0
    best_selection: list[_GraphEdge] = []
    current: list[_GraphEdge] = []
    used_fixtures: set[int] = set()
    used_teams: set[str] = set()

    def search(idx: int, acc_weight: float) -> None:
        nonlocal best_weight, best_selection
        if acc_weight > best_weight + 1e-12:
            best_weight = acc_weight
            best_selection = list(current)
        if idx >= n_edges:
            return
        if (
            acc_weight
            + _matching_upper_bound(ordered, idx, n_fixtures, used_fixtures, used_teams)
            <= best_weight + 1e-12
        ):
            return
        for i in range(idx, n_edges):
            edge = ordered[i]
            if _edge_conflicts(edge, used_fixtures, used_teams):
                continue
            current.append(edge)
            used_fixtures.update((edge.fixture_a, edge.fixture_b))
            added_teams = [t for t in edge.teams if t not in used_teams]
            used_teams.update(added_teams)
            search(i + 1, acc_weight + edge.weight)
            used_teams.difference_update(added_teams)
            used_fixtures.discard(edge.fixture_a)
            used_fixtures.discard(edge.fixture_b)
            current.pop()
            if (
                acc_weight
                + _matching_upper_bound(
                    ordered, i + 1, n_fixtures, used_fixtures, used_teams
                )
                <= best_weight + 1e-12
            ):
                break

    search(0, 0.0)
    return [edge.candidate for edge in best_selection]


def match_global_two_leg_parlays(
    legs: Sequence[ParlayLegNode],
    *,
    stake_yuan: float,
    bankroll_yuan: float = 10_000.0,
    existing_prize_by_tax_group: Mapping[str, float] | None = None,
    rho_stress: float = 0.0,
    k: float = DEFAULT_K_CONSERVATIVE,
) -> list[MatchedParlayCandidate]:
    """
    在同锚候选腿集合上求解全局最大权、不共场且不共队的 2串1 匹配。

    - 仅允许相同 ``menu_batch_id``、不同 ``fixture_id``、无重合球队、无重合
      ``correlation_group`` 的腿配对；
    - 联合概率采用 ``joint_parlay_uncertainty`` 单次保守扣减；
    - 硬拦 ``(¥10,000.00, ¥12,500.00]`` 税死区与非正税后 ``EV_lower``；
    - 边权为归入 ``max(business_date_a, business_date_b)`` 计税组后的税后对数效用增量。
    """
    if (
        not math.isfinite(stake_yuan)
        or stake_yuan < BASE_TICKET_YUAN
        or not float(stake_yuan).is_integer()
        or int(stake_yuan) % BASE_TICKET_YUAN != 0
    ):
        raise ValueError(f"stake_yuan 须为 >= 2 的偶数整数元，收到 {stake_yuan}")
    if not math.isfinite(bankroll_yuan) or bankroll_yuan <= 0.0:
        raise ValueError(f"bankroll_yuan 须为正有限数，收到 {bankroll_yuan}")

    eligible = [node for node in legs if _node_eligible(node)]
    if len(eligible) < 2:  # noqa: PLR2004
        return []

    exposure = existing_prize_by_tax_group or {}
    # Collapse multiple candidate selections on the same fixture pair to the best edge.
    best_by_fixture_pair: dict[tuple[int, int], _GraphEdge] = {}
    for i in range(len(eligible)):
        for j in range(i + 1, len(eligible)):
            u = eligible[i]
            v = eligible[j]
            cand = _evaluate_pair_edge(
                u,
                v,
                stake_yuan=float(stake_yuan),
                bankroll_yuan=float(bankroll_yuan),
                existing_prize_by_tax_group=exposure,
                rho_stress=rho_stress,
                k=k,
            )
            if cand is None:
                continue
            pair_key = (
                (u.fixture_id, v.fixture_id)
                if u.fixture_id < v.fixture_id
                else (v.fixture_id, u.fixture_id)
            )
            edge = _GraphEdge(
                fixture_a=pair_key[0],
                fixture_b=pair_key[1],
                teams=_node_teams(u) | _node_teams(v),
                weight=cand.expected_after_tax_log_utility_gain,
                candidate=cand,
            )
            prev = best_by_fixture_pair.get(pair_key)
            if prev is None or (
                edge.weight,
                edge.candidate.after_tax_ev_lower,
                -edge.candidate.signal_ttl_seconds,
            ) > (
                prev.weight,
                prev.candidate.after_tax_ev_lower,
                -prev.candidate.signal_ttl_seconds,
            ):
                best_by_fixture_pair[pair_key] = edge

    return _solve_max_weight_matching(list(best_by_fixture_pair.values()))
