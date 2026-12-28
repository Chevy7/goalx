"""A development-only gate in front of the price and cash report readers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation import discovery
from goalx_backend.evaluation.cash_replay import Receipt, cashflow

type Hypothesis = Literal["move", "hhad", "lineup", "pool", "joint"]
type Report = dict[str, Any]
POWER = 0.80
MAX_SIZE = 0.05
LOW_TARGET = 20000
HIGH_TARGET = 80000


@dataclass(frozen=True)
class Stage:
    """Exact source manifest and keys before any file, cache or label is opened."""

    hypothesis: Hypothesis
    origin: str
    population: tuple[str, ...]
    equivalence_approval: str | None = None


@dataclass(frozen=True)
class Replay:
    """Same calendar and prelocked equal-budget comparator, including no-bet days."""

    days: tuple[date, ...]
    candidate: tuple[Receipt, ...]
    control: tuple[Receipt, ...]

    def reports(self) -> tuple[Report, Report]:
        """Enforce identical daily allocations before comparing payouts."""
        if _budget(self.candidate) != _budget(self.control):
            raise ValueError("unpaired opportunity budget")
        return cashflow(self.candidate, self.days), cashflow(self.control, self.days)


def _budget(rows: Sequence[Receipt]) -> dict[date, float]:
    result: dict[date, float] = {}
    for row in rows:
        day = row.exposure.day
        result[day] = result.get(day, 0.0) + row.exposure.stake
    return result


def verdict(candidate: Report, control: Report, *, target: int) -> str:
    """A statistical status. Eligibility never authorizes spending or a reveal."""
    if target not in (LOW_TARGET, HIGH_TARGET):
        raise ValueError("invalid annual target")
    stats = candidate["inference"]
    ci = stats["cash_interval"]
    if (
        ci is None
        or stats["power"] is None
        or stats["power"] < POWER
        or stats["size"] is None
        or stats["size"] > MAX_SIZE
    ):
        return "insufficient_power"
    if ci[1] <= 0:
        return "falsified"
    if (
        ci[0] <= 0
        or candidate["without_best_period"] <= 0
        or candidate["net"] <= control["net"]
        or stats["interval"][0] <= 0
    ):
        return "inconclusive"
    windows = candidate["rolling_12m"]
    if not windows:
        return "insufficient_power"
    if min(windows.values()) < target:
        return "below_target_positive"
    return "promote_to_paper_forward"


def develop(
    access: Access,
    stage: Stage,
    prices: Callable[[], Sequence[discovery.Tape]],
    outcomes: Callable[[], Replay],
) -> Report:
    """Only the registered reader of a passing family may materialize the cash stage."""
    access.require_development(stage.population, origin=stage.origin)
    if stage.hypothesis not in (
        "move",
        "hhad",
        "lineup",
        "pool",
        "joint",
    ) or not access.attempts.get("E"):
        raise PermissionError("unregistered experiment")
    result: Report = {
        "hypothesis": stage.hypothesis,
        "nominate": False,
        "budget": 0,
        "attempts": dict(access.attempts),
    }
    if stage.hypothesis in ("pool", "joint"):
        if (
            not stage.equivalence_approval
            or stage.equivalence_approval not in access.origins
        ):
            return {**result, "status": "payment_study_only"}
    else:
        first = discovery.screen(prices())
        result["prices"] = first
        if first["decision"] != "eligible_for_replay":
            return {**result, "status": first["decision"]}
    candidate, control = outcomes().reports()
    status = verdict(candidate, control, target=LOW_TARGET)
    return {
        **result,
        "cash": candidate,
        "control": control,
        "status": "development_candidate"
        if status == "promote_to_paper_forward"
        else status,
        "nominate": status == "promote_to_paper_forward",
    }
