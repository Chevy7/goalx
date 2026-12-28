"""A development-only gate in front of the price and cash report readers."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from goalx_backend.data.research_ledger import Access, Entry
from goalx_backend.evaluation import discovery
from goalx_backend.evaluation.cash_replay import Receipt, cashflow
from goalx_backend.evaluation.exposure import Exposure

type Hypothesis = Literal["move", "hhad", "lineup", "pool", "joint"]
type Report = dict[str, Any]
POWER = 0.80
MAX_SIZE = 0.05
LOW_TARGET = 20000
HIGH_TARGET = 80000


def registered(scope: set[str], exposure: Exposure) -> bool:
    """A known game cannot be moved to any other approved sales day."""
    day = exposure.day
    return f"day:{day}" in scope and all(
        f"fixture:{event}" in scope and f"opportunity:{day}:{event}" in scope
        for event in exposure.events
    )


@dataclass(frozen=True)
class Stage:
    """Exact source manifest and keys before any file, cache or label is opened."""

    hypothesis: Hypothesis
    origin: str
    population: tuple[str, ...]
    version: str
    design: str
    policy: Literal["strict_change_5m", "confirmed_menu_5m"]
    equivalence_approval: str | None = None

    @property
    def trial(self) -> str:
        """Identical family spelling to the registered design."""
        name = {"joint": "double", "hhad": "integer"}.get(
            self.hypothesis, self.hypothesis
        )
        return f"{self.version}:E:{name}"

    @property
    def binding(self) -> Entry:
        """Changing the reader's data, keys or policy requires a distinct trial."""
        raw = json.dumps(
            [
                self.trial,
                self.hypothesis,
                self.policy,
                self.design,
                self.origin,
                sorted(self.population),
            ]
        )
        return Entry(
            "scope", self.trial, "E", (), hashlib.sha256(raw.encode()).hexdigest()
        )

    def authorize(self, access: Access) -> bool:
        """Check exact trial membership and, when needed, signed payment equivalence."""
        access.require_development(self.population, origin=self.origin)
        claims = {
            ("trial", self.trial, "E", self.design),
            ("scope", self.trial, "E", self.binding.origin),
        }
        if self.design not in access.origins or not claims <= access.grants:
            raise PermissionError("unregistered experiment or changed population")
        if self.hypothesis not in ("pool", "joint"):
            return True
        if not self.equivalence_approval:
            return False
        signature = (
            "approval",
            "payment:" + self.binding.origin,
            self.hypothesis,
            self.equivalence_approval,
        )
        if signature not in access.grants:
            raise PermissionError("missing payment approval")
        return True

    def check(
        self, exposures: Sequence[Exposure], days: Sequence[date] | None = None
    ) -> None:
        """Reject returned fixtures and dates outside the approved population."""
        allowed = set(self.population)
        scoped_days = {k for k in allowed if k.startswith("day:")}
        if days is not None and {f"day:{d}" for d in days} != scoped_days:
            raise PermissionError("wrong calendar")
        for x in exposures:
            if not registered(allowed, x):
                raise PermissionError("unexpected exposure")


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
    qualified = stage.authorize(access)
    result: Report = {
        "hypothesis": stage.hypothesis,
        "nominate": False,
        "budget": 0,
        "attempts": dict(access.attempts),
    }
    if not qualified:
        return {**result, "status": "payment_study_only"}
    if stage.hypothesis not in ("pool", "joint"):
        tapes = prices()
        stage.check([t.exposure for t in tapes])
        first = discovery.screen(tapes)
        result["prices"] = first
        if stage.hypothesis == "move" and any(
            t.provenance() != "multi_sharp" for t in tapes
        ):
            return {**result, "status": "provenance_unverified"}
        if first["decision"] != "eligible_for_replay":
            return {**result, "status": first["decision"]}
    replay = outcomes()
    stage.check([r.exposure for r in (*replay.candidate, *replay.control)], replay.days)
    candidate, control = replay.reports()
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
