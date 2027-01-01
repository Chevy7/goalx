"""Value objects shared by list, detail, ticket and research readers."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from goalx_backend.data.pit import EvidenceGrade

type Market = Literal["had", "hhad", "ttg", "crs", "hafu"]


class LegRef(BaseModel):
    """Identifiers for server revaluation. No client probability can authorize a bet."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    fixture_id: int = Field(gt=0)
    market_code: Market
    selection_code: str = Field(min_length=1, max_length=16)
    goal_line: float | None = None
    valuation_id: str = Field(min_length=1, max_length=128)
    quoted_odds: float = Field(gt=1)


class _Identity(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    fixture_id: int
    market_code: Market
    selection_code: str
    goal_line: float | None
    valuation_id: str
    quote_version: str
    calibration_version: str | None
    policy_version: str
    evidence_grade: EvidenceGrade
    model_version: str
    data_version: str
    decision_cutoff_utc: AwareDatetime
    quote_published_at_utc: AwareDatetime | None
    local_received_at_utc: AwareDatetime
    quote_confirmed_at_utc: AwareDatetime | None
    reference_anchor_at_utc: AwareDatetime | None
    ticket_accepted_at_utc: None = None
    effective_salestop_utc: AwareDatetime
    reasons: tuple[str, ...]


class DiagnosticMarketReference(BaseModel):
    """Read-only diagnostic consensus reference attached exclusively to Unpriced."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    scope: Literal["diagnostic_only_never_actionable"] = (
        "diagnostic_only_never_actionable"
    )
    consensus_prob_point: float | None = Field(default=None, gt=0, lt=1)
    raw_price_delta_pct: float | None = None
    anchor_book_count: int = Field(default=0, ge=0)
    blocking_reason_code: str = Field(min_length=1)
    reference_source: str | None = None
    outage_alert: bool = False


class Unpriced(_Identity):
    """Abstention retains the evidence identity and cannot be used as a zero price."""

    status: Literal["unpriced"]
    diagnostic_reference: DiagnosticMarketReference | None = None


class CanonicalSelectionValuation(_Identity):
    """The only priced, versioned fixed-odds selection consumed by the application."""

    status: Literal["priced"]
    identifiable: Literal[True] = True
    quoted_odds: float = Field(gt=1)
    p_hat: float = Field(gt=0, lt=1)
    sigma_p: float = Field(ge=0, le=0.5)
    p_feasible_min: float = Field(ge=0, le=1)
    p_lower: float = Field(ge=0, le=1)
    ev_point: float
    ev_lower: float
    ev_upper: float
    single_eligible: bool
    parlay_eligible: bool

    def ref(self) -> LegRef:
        """Take an immutable pointer with an exact price for stale-quote detection."""
        return LegRef.model_validate(self.model_dump(include=set(LegRef.model_fields)))


type Selection = Annotated[
    CanonicalSelectionValuation | Unpriced, Field(discriminator="status")
]
