"""Same-price official admission and after-tax risk for every executable ticket."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from goalx_backend.betting import decision, saleable, store
from goalx_backend.betting import tax_cliff as tax
from goalx_backend.betting.pricing_gate import (
    DEFAULT_K_CONSERVATIVE,
    ParlayLegCorrelationMeta,
    joint_parlay_uncertainty,
    resolve_max_pairwise_rho_stress,
)
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.data.selection import LegRef
from goalx_backend.markets import BASE_TICKET_YUAN
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.models import BetMode

_MAX_LEGS = 2


class Draft(BaseModel):
    """Refuse anonymous or legacy numeric inputs to the recommendation endpoint."""

    model_config = ConfigDict(extra="forbid")
    ticket_id: str = Field(min_length=1, max_length=120)
    legs: list[LegRef] = Field(min_length=1, max_length=_MAX_LEGS)


class PortfolioKellyRequest(BaseModel):
    """The client can identify tickets, never supply wealth, probabilities or taxes."""

    model_config = ConfigDict(extra="forbid")
    mode: BetMode = BetMode.LIVE
    tickets: list[Draft] = Field(min_length=1, max_length=24)


class TicketQuoteRequest(Draft):
    """One exact stake for the authoritative joint price."""

    mode: BetMode = BetMode.LIVE
    stake: float = Field(gt=0, multiple_of=2, le=1e9)


class Joint(BaseModel):
    """Conditional independence point model with conservative dependence sensitivity."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False)
    valuation_ids: tuple[str, ...]
    p_hat: float
    sigma_p: float
    p_lower: float
    dependence_low: float
    dependence_high: float
    dependence_assumption: str
    tax_group: str
    cliff: tax.TaxCliffEvaluation
    after_tax_lower: float
    fee_yuan: float
    rule_version: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Costs:
    """Execution assumptions for single-haircut joint parlay evaluation."""

    fee_yuan: float = 0.0
    dependence_radius: float = 0.0
    rho_stress: float = 0.0
    version: str = "fixed-2yuan-v2"

    def __post_init__(self) -> None:
        """Reject invalid fees or out-of-range dependence stress parameters."""
        if (
            self.fee_yuan < 0
            or not math.isfinite(self.fee_yuan)
            or not math.isfinite(self.dependence_radius)
            or not 0 <= self.dependence_radius <= 1
            or not math.isfinite(self.rho_stress)
            or not 0 <= self.rho_stress <= 1
        ):
            raise ValueError("invalid cost assumptions")


def decision_costs() -> Costs:
    """Unified single-haircut parlay uncertainty defaults (no double penalty)."""
    return Costs()


@dataclass(frozen=True)
class Exposure:
    """Existing live, fixed-odds exposure from the server at decision time."""

    open_bets: list[tax.OpenLiveTaxBet]

    @classmethod
    def read(cls, conn: sqlite3.Connection, mode: BetMode) -> Exposure:
        """Decisions in the paper book never consume live exposure."""
        return cls(
            [] if mode is BetMode.PAPER else store.open_live_fixed_bets_for_tax(conn)
        )

    def fixtures(self) -> set[int]:
        """Do not optimize new shared legs as independent draws."""
        return {leg.fixture_id for bet in self.open_bets for leg in bet.legs}


def _check_items(
    items: Sequence[decision.Entry],
    at: datetime,
    policy: saleable.SalePolicy,
    exposure: Exposure,
    reasons: set[str],
) -> list[Priced]:
    values: list[Priced] = []
    for e in items:
        v = e.value
        if not isinstance(v, Priced):
            raise ValueError("valuation_unavailable")
        if (
            v.decision_cutoff_utc != at
            or v.policy_version != policy.version
            or v.evidence_grade != EvidenceGrade.STRICT
            or not v.calibration_version
            or v.quoted_odds
            != e.face.menu.markets[v.market_code].prices.get(v.selection_code)
        ):
            reasons.add("stale_valuation")
        if not 0 < v.p_lower <= v.p_hat or v.p_lower * v.quoted_odds <= 1:
            reasons.add("ev_lower_non_positive")
        if v.fixture_id in exposure.fixtures():
            reasons.add("existing_fixture_exposure")
        reasons.update(v.reasons)
        values.append(v)
    if len({e.face.page.oid for e in items}) != 1 or len(
        {e.face.menu.match_id for e in items}
    ) != len(items):
        reasons.add("inconsistent_menu")
    if len(
        {team for e in items for team in (e.face.listing.home, e.face.listing.away)}
    ) != 2 * len(items):
        reasons.add("dependent_fixtures")
    return values


def evaluate(
    items: Sequence[decision.Entry],
    at: datetime,
    stake: float,
    exposure: Exposure,
    *,
    costs: Costs | None = None,
    policy: saleable.SalePolicy = saleable.STRICT,
) -> Joint:
    """Apply the single and joint gates. Each leg's calibrated haircut enters once."""
    costs = costs or decision_costs()
    if (
        not items
        or len(items) > _MAX_LEGS
        or stake < BASE_TICKET_YUAN
        or at.utcoffset() is None
    ):
        raise ValueError("invalid_ticket")
    legs = [e.leg() for e in items]
    verdict = saleable.admit_ticket(
        int(at.timestamp() * 1000),
        legs,
        {e.value.fixture_id: e.face.menu for e in items},
        policy,
        proofs={e.value.fixture_id: e.proof for e in items},
    )
    reasons = set(verdict.problems)
    values = _check_items(items, at, policy, exposure, reasons)
    group = max(e.face.listing.business_date for e in items)
    existing = tax.compute_conditional_tax_group_prize(
        exposure.open_bets,
        target_tax_group=group,
        draft_legs=[
            tax.TaxLegRef(
                leg.fixture_id, leg.market_code, leg.selection_code, leg.goal_line
            )
            for leg in legs
        ],
    )
    eff_rho_stress = (
        resolve_max_pairwise_rho_stress(
            [
                ParlayLegCorrelationMeta(
                    fixture_id=e.value.fixture_id,
                    competition=e.face.competition,
                    business_date=e.face.listing.business_date,
                    calibration_cell_key=e.calibration_cell_key,
                )
                for e in items
            ],
            explicit_rho_stress=costs.rho_stress,
        )
        if len(items) > 1
        else costs.rho_stress
    )
    est = joint_parlay_uncertainty(
        [v.p_hat for v in values],
        [v.sigma_p for v in values],
        rho_stress=eff_rho_stress,
        k=DEFAULT_K_CONSERVATIVE,
    )
    point = est.p_joint
    sigma = est.sigma_joint
    if len(items) == 1:
        low = min(values[0].p_lower, est.p_joint_lower)
        high = low
    else:
        radius = costs.dependence_radius
        low = max(0.0, min(point, est.p_joint_lower - radius))
        high = min(*(v.p_hat for v in values), 1.0, est.p_joint_lower + radius)
    cliff = tax.evaluate_tax_cliff(
        [v.quoted_odds for v in values],
        stake,
        same_group_existing_prize=existing,
        conservative_prob=low,
    )
    if cliff.zone != "tax_free":
        reasons.add("tax_exposure_blocked")
    net = low * cliff.net_payout_after_tax / stake - 1 - costs.fee_yuan / stake
    if net <= 0:
        reasons.add("after_tax_ev_non_positive")
    return Joint(
        valuation_ids=tuple(v.valuation_id for v in values),
        p_hat=point,
        sigma_p=sigma,
        p_lower=low,
        dependence_low=low,
        dependence_high=high,
        dependence_assumption="single"
        if len(items) == 1
        else "joint_parlay_uncertainty, delta-method correlation stress",
        tax_group=group,
        cliff=cliff,
        after_tax_lower=net,
        fee_yuan=costs.fee_yuan,
        rule_version=costs.version,
        reasons=tuple(sorted(reasons)),
    )


def resolve(book: decision.Book, draft: Draft) -> list[decision.Entry]:
    """A stale leg invalidates the entire ticket, including positive companions."""
    result: list[decision.Entry] = []
    for ref in draft.legs:
        entry = decision.resolve(book, ref)
        if not entry:
            raise ValueError("revaluation_required")
        result.append(entry)
    return result


_MULTI_LEG_FIXTURE_THRESHOLD = 2


def _available_balance(conn: sqlite3.Connection, mode: BetMode) -> float | None:
    if mode is BetMode.LIVE:
        return store.bankroll_balance(conn)
    live_balance = store.bankroll_balance(conn)
    if live_balance is not None and live_balance >= BASE_TICKET_YUAN:
        return live_balance
    from goalx_backend.betting import account  # noqa: PLC0415

    return account.paper_account_face(conn).bankroll_now


def _validate_portfolio_result(
    result: tax.PortfolioKellyResponse, balance: float
) -> None:
    if result.total_stake > balance:
        raise ValueError("insufficient_funds")
    if result.total_stake > 0.0 and result.expected_after_tax_log_growth <= 0.0:
        raise ValueError("non_positive_portfolio_utility")
    for allocation in result.allocations:
        if allocation.recommended_stake <= 0.0:
            continue
        if (
            allocation.recommended_stake < BASE_TICKET_YUAN
            or not float(allocation.recommended_stake).is_integer()
            or int(allocation.recommended_stake) % BASE_TICKET_YUAN != 0
        ):
            raise ValueError("invalid_stake_increment")
        if allocation.dead_zone_blocked:
            raise ValueError("dead_zone_allocation_blocked")


def _build_portfolio_inputs(
    *,
    request: PortfolioKellyRequest,
    book: decision.Book,
    at: datetime,
    exposure: Exposure,
    costs: Costs,
) -> tuple[list[tax.PortfolioTicketInput], dict[int, ScoreMatrix]]:
    inputs: list[tax.PortfolioTicketInput] = []
    leg_keys_by_fixture: dict[int, set[tuple[str, str, float | None]]] = {}
    candidate_matrices: dict[int, ScoreMatrix] = {}
    for draft in request.tickets:
        items = resolve(book, draft)
        joint = evaluate(items, at, BASE_TICKET_YUAN, exposure, costs=costs)
        if joint.reasons:
            raise ValueError(",".join(joint.reasons))
        priced_items = [e for e in items if isinstance(e.value, Priced)]
        for e in priced_items:
            v = e.value
            if isinstance(v, Priced):
                leg_keys_by_fixture.setdefault(v.fixture_id, set()).add(
                    (v.market_code, v.selection_code, v.goal_line)
                )
                if e.reference and e.reference.kernel is not None:
                    candidate_matrices[v.fixture_id] = e.reference.kernel.matrix
        inputs.append(
            tax.PortfolioTicketInput(
                ticket_id=draft.ticket_id,
                tax_group=joint.tax_group,
                correlation_group=draft.ticket_id,
                leg_odds=[r.quoted_odds for r in draft.legs],
                p_hat=joint.p_hat,
                sigma_p=joint.sigma_p,
                p_lower=joint.p_lower,
                existing_group_prize=0.0
                if exposure.open_bets
                else joint.cliff.same_group_existing_prize,
                legs=tuple(
                    tax.TaxLegRef(
                        fixture_id=e.value.fixture_id,
                        market_code=e.value.market_code,
                        selection_code=e.value.selection_code,
                        goal_line=e.value.goal_line,
                    )
                    for e in items
                ),
                leg_probs=tuple(
                    e.value.p_lower for e in priced_items if isinstance(e.value, Priced)
                ),
            )
        )
    for bet in exposure.open_bets:
        for leg in bet.legs:
            leg_keys_by_fixture.setdefault(leg.fixture_id, set()).add(
                (leg.market_code, leg.selection_code, leg.goal_line)
            )
    score_matrices = {
        fid: mat
        for fid, mat in candidate_matrices.items()
        if len(leg_keys_by_fixture.get(fid, ())) >= _MULTI_LEG_FIXTURE_THRESHOLD
    }
    return inputs, score_matrices


def recommend(
    conn: sqlite3.Connection,
    request: PortfolioKellyRequest,
    at: datetime,
    *,
    costs: Costs | None = None,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> tax.PortfolioKellyResponse:
    """Revalue every member and optimize via the discrete outcome state-tree."""
    costs = costs or decision_costs()
    if len({d.ticket_id for d in request.tickets}) != len(request.tickets):
        raise ValueError("duplicate_ticket")
    for draft in request.tickets:
        if len({leg.fixture_id for leg in draft.legs}) != len(draft.legs):
            raise ValueError("SAME_FIXTURE_LEGS")
    all_legs = sorted(
        {leg.fixture_id for draft in request.tickets for leg in draft.legs}
    )
    book = (
        decision.read_book(conn, at, all_legs, loaded_calibration=loaded_calibration)
        if loaded_calibration is not None
        else decision.read_book(conn, at, all_legs)
    )
    exposure = Exposure.read(conn, request.mode)
    inputs, score_matrices = _build_portfolio_inputs(
        request=request, book=book, at=at, exposure=exposure, costs=costs
    )
    balance = _available_balance(conn, request.mode)
    if balance is None or balance < BASE_TICKET_YUAN:
        raise ValueError("available_balance_missing")
    if costs.fee_yuan:
        raise ValueError("nonzero_fees_require_allocation_model")
    result = tax.concurrent_portfolio_kelly(
        bankroll=balance,
        tickets=inputs,
        open_bets=exposure.open_bets,
        score_matrices=score_matrices or None,
    )
    _validate_portfolio_result(result, balance)
    return result
