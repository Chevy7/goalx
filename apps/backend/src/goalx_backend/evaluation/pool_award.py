"""
Aggregate portfolio per game/period.

Keep the pre-sale crowd forecast isolated
from the official base and supplementary award statements. Payment research only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from goalx_backend.betting.pool_strategy import (
    POOL_UNIT_BASE_CAP,
    expected_diluted_tier_payout,
)
from goalx_backend.betting.probes import AUTO_V2_PARAMS
from goalx_backend.data.sale_clock import BEIJING
from goalx_backend.evaluation.cash_replay import Receipt
from goalx_backend.evaluation.exposure import Exposure
from goalx_backend.markets import BASE_TICKET_YUAN

type Game = Literal["ttt14", "pick9"]
type ShareSource = Literal["measured", "diagnostic_proxy_share", "none"]
_COUNT = {"ttt14": 14, "pick9": 9}


@dataclass(frozen=True)
class Bid:
    """One precommitted selection and its own identical units."""

    game: Game
    period: str
    risk: Exposure
    units: int
    share_source: ShareSource = "measured"


@dataclass(frozen=True)
class Offer:
    """One fixed selection. Forecast pool includes the anticipated promotion."""

    game: Game
    period: str
    campaign: str
    available: datetime
    decision: datetime
    events: tuple[str, ...]
    probability: float
    public_share: float
    forecast_sales: int
    forecast_pool: int
    share_source: ShareSource = "measured"
    unit_cap: float = POOL_UNIT_BASE_CAP
    bonus_1: float = 0.0
    bonus_1_cap: float | None = None
    second_tier_fund: float = 0.0
    second_tier_prob: float = 0.0
    second_tier_share: float = 0.0
    second_tier_bonus: float = 0.0
    second_tier_bonus_cap: float | None = None
    existing_group_gross: float = 0.0
    overdispersion_alpha: float = 0.0

    def select(self, *, units: int) -> Bid | None:
        """A payment screen. Only inputs available by the declared time are accepted."""
        cost = units * BASE_TICKET_YUAN
        if (
            not self.period
            or not self.campaign
            or len(self.events) != _COUNT[self.game]
            or self.available.utcoffset() is None
            or self.decision.utcoffset() is None
            or self.available > self.decision
            or not 0 < self.public_share <= 1
            or not 0 < self.probability <= 1
            or self.forecast_sales <= 0
            or self.forecast_pool <= 0
            or self.unit_cap <= 0
            or type(units) is not int
            or not 0 < cost <= AUTO_V2_PARAMS.pool_daily_cap
        ):
            return None
        m_total = self.forecast_sales / BASE_TICKET_YUAN
        ev_t1 = self.probability * expected_diluted_tier_payout(
            m_total * self.public_share,
            units,
            float(self.forecast_pool),
            self.unit_cap,
            fund_bonus=self.bonus_1,
            cap_bonus=self.bonus_1_cap,
            overdispersion_alpha=self.overdispersion_alpha,
            existing_group_gross=self.existing_group_gross,
            apply_tax=True,
        )
        ev_t2 = 0.0
        if (
            self.game == "ttt14"
            and self.second_tier_prob > 0.0
            and (self.second_tier_fund > 0.0 or self.second_tier_bonus > 0.0)
            and self.second_tier_share >= 0.0
        ):
            ev_t2 = self.second_tier_prob * expected_diluted_tier_payout(
                m_total * self.second_tier_share,
                units,
                self.second_tier_fund,
                self.unit_cap,
                fund_bonus=self.second_tier_bonus,
                cap_bonus=self.second_tier_bonus_cap,
                overdispersion_alpha=self.overdispersion_alpha,
                existing_group_gross=self.existing_group_gross,
                apply_tax=True,
            )
        if ev_t1 + ev_t2 <= cost:
            return None
        return Bid(
            self.game,
            self.period,
            Exposure(
                self.decision.astimezone(BEIJING).date(),
                self.events,
                f"{self.game}:{self.period}",
                cost,
                self.campaign,
            ),
            units,
            self.share_source,
        )


@dataclass(frozen=True)
class Tier:
    """One verified distributable fund before own sales. Others exclude our units."""

    amount: int
    others: int
    our: int
    cap: int
    roll_in: int = 0
    share_of_own_sales: float = 0.0

    def __post_init__(self) -> None:
        """Base, bonus and carry amounts must be supported by the notice."""
        if (
            any(
                type(n) is not int or n < 0
                for n in (self.amount, self.others, self.our, self.roll_in, self.cap)
            )
            or not self.cap
            or not 0 <= self.share_of_own_sales <= 1
        ):
            raise ValueError("invalid award statement")

    @property
    def carry(self) -> int:
        """Unclaimed balance for a tier subject to full zero-winner rollover."""
        return 0 if self.our + self.others else self.amount + self.roll_in

    def payment(self, stake: float) -> int:
        """Apply integer rounding and ceiling after diluting the total prize."""
        if not self.our:
            return 0
        pool = self.amount + self.roll_in + math.floor(stake * self.share_of_own_sales)
        return min(self.cap, pool // (self.our + self.others)) * self.our


@dataclass(frozen=True)
class Draw:
    """Final corrected draw and all applicable tiers from the named activity."""

    game: Game
    period: str
    campaign: str
    revision: str
    paid: date
    sales: int
    tiers: tuple[Tier, ...]
    status: Literal["final", "cancelled", "deferred"] = "final"

    def pay(self, bid: Bid, *, fee: float = 0.0) -> Receipt:
        """No inferred payment on postponement or an unverified prize statement."""
        if (self.game, self.period, self.campaign) != (
            bid.game,
            bid.period,
            bid.risk.campaign,
        ):
            raise ValueError("wrong period or campaign version")
        refund = self.status == "cancelled"
        if self.status not in ("cancelled", "final") or (not refund and not self.tiers):
            raise ValueError("pending draw")
        if (
            type(self.sales) is not int
            or self.sales < 0
            or (refund and self.tiers)
            or any(
                t.our > bid.units or t.others * BASE_TICKET_YUAN > self.sales
                for t in self.tiers
            )
        ):
            raise ValueError("inconsistent official totals")
        amount = sum(t.payment(bid.risk.stake) for t in self.tiers)
        return Receipt(
            bid.risk.tax_group,
            bid.risk,
            self.paid,
            float(amount),
            fee,
            self.revision,
            refund,
        )
