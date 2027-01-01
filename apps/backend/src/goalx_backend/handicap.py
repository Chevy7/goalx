"""
Canonical Asian handicap polarity value object (v4 Ticket 07 / Ex-C7).

All GoalX pricing, reconciliation, and settlement logic uses the international
/ Jingcai standard home handicap polarity:
- ``-1.0``: home team concedes 1 goal (``home_goals - 1.0`` vs ``away_goals``)
- ``+0.5``: home team receives 0.5 goal (``home_goals + 0.5`` vs ``away_goals``)
- ``0.0``: scratch / level ball (``-0.0`` normalized to ``0.0``)

Source T's internal Asian handicap feed uses the **opposite** sign convention
(``+1.0`` = home concedes 1 goal, ``-0.5`` = home receives 0.5 goal). Always lift
raw floats at ingestion/read boundaries via :meth:`HandicapLine.from_srct_concede`
or :meth:`HandicapLine.from_standard`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from goalx_backend.errors import GoalxError


class InvalidHandicapLineError(GoalxError, ValueError):
    """Raised when a handicap line is non-finite or not a quarter-goal increment."""

    default_error_code = "INVALID_HANDICAP_LINE"
    default_http_status = 422


def _validate_quarter_line(value: float) -> float:
    if isinstance(value, bool):
        raise InvalidHandicapLineError(f"boolean is not a handicap line: {value!r}")
    fval = float(value)
    if not math.isfinite(fval):
        raise InvalidHandicapLineError(f"non-finite handicap line: {value!r}")
    scaled = fval * 4.0
    if not math.isclose(scaled, round(scaled), rel_tol=0.0, abs_tol=1e-9):
        raise InvalidHandicapLineError(
            f"handicap line must be a 0.25 quarter-goal increment, got {value!r}"
        )
    normalized = round(scaled) / 4.0
    return 0.0 if normalized == 0.0 else normalized


@dataclass(frozen=True, slots=True)
class HandicapLine:
    """Immutable Asian/Jingcai handicap line in standard home polarity."""

    standard_line: float

    def __post_init__(self) -> None:
        """Validate quarter-goal precision and normalize ``-0.0`` to ``0.0``."""
        object.__setattr__(
            self, "standard_line", _validate_quarter_line(self.standard_line)
        )

    @classmethod
    def from_standard(cls, home_spread: float) -> HandicapLine:
        """Construct from international/PropLine/Jingcai standard home handicap."""
        return cls(standard_line=_validate_quarter_line(home_spread))

    @classmethod
    def from_srct_concede(cls, srct_line: float) -> HandicapLine:
        """Construct from Source T internal concede sign (``+1.0`` -> ``-1.0``)."""
        validated = _validate_quarter_line(srct_line)
        negated = -validated
        return cls(standard_line=0.0 if negated == 0.0 else negated)

    @property
    def srct_concede(self) -> float:
        """Return Source T's inverted concede representation."""
        negated = -self.standard_line
        return 0.0 if negated == 0.0 else negated

    @property
    def srct_home_concede(self) -> float:
        """Alias for :attr:`srct_concede` matching the spec contract."""
        return self.srct_concede

    def home_adjusted_margin(self, home_goals: int, away_goals: int) -> float:
        """Return ``(home_goals + standard_line) - away_goals``."""
        return (float(home_goals) + self.standard_line) - float(away_goals)


__all__ = ["HandicapLine", "InvalidHandicapLineError"]
