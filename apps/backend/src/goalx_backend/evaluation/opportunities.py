"""Frozen opportunity denominators for the supply and economic studies."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime

_STAGES = (
    "identity_linked",
    "sharp_quoted",
    "anchor_fresh_pit",
    "official_on_sale",
    "ticket_admissible",
)


@dataclass(frozen=True, order=True)
class Opportunity:
    """Same scheduled opportunity before source-specific losses are known."""

    week: str
    league: str
    fixture: str
    kickoff_version: str
    decision: datetime
    market: str

    def __post_init__(self) -> None:
        """An unknown time zone would corrupt the cutoff and exposure week."""
        if self.decision.utcoffset() is None or not all(
            (self.week, self.league, self.fixture, self.kickoff_version, self.market)
        ):
            raise ValueError("incomplete opportunity")


@dataclass(frozen=True)
class Supply:
    """Individual source and contract evidence. None is never a measured failure."""

    linked: bool | None
    quoted: bool | None
    fresh: bool | None
    on_sale: bool | None
    admissible: bool | None
    first_loss: str | None = None
    ticket_ids: tuple[str, ...] = ()
    selected: bool | None = None

    def stages(self) -> tuple[bool | None, ...]:
        """Five nested gates. Official status remains independent for reverse counts."""
        return (self.linked, self.quoted, self.fresh, self.on_sale, self.admissible)


def _group(
    keys: list[Opportunity], facts: Mapping[Opportunity, Supply]
) -> dict[str, object]:
    passed: Counter[str] = Counter()
    missed: Counter[str] = Counter()
    unknown: Counter[str] = Counter()
    reverse: Counter[str] = Counter()
    tickets: Counter[str] = Counter()
    for key in keys:
        fact = facts.get(key, Supply(None, None, None, None, None, "missing_receipt"))
        anchor = fact.stages()[:3]
        external = False if False in anchor else (None if None in anchor else True)
        if external is None or fact.on_sale is None:
            reverse["unknown"] += 1
        else:
            reverse[
                {
                    (True, True): "both",
                    (False, True): "official_only",
                    (True, False): "external_only",
                    (False, False): "neither",
                }[external, fact.on_sale]
            ] += 1
        for stage, ok in zip(_STAGES, fact.stages(), strict=True):
            if ok is not True:
                missed[fact.first_loss or stage] += 1
                if ok is None:
                    unknown[stage] += 1
                break
            passed[stage] += 1
        else:
            if not fact.ticket_ids:
                raise ValueError("admission requires a whole-ticket receipt")
            tickets.update(set(fact.ticket_ids))
            if fact.selected:
                passed["positive_selection"] += 1
    funnel = {}
    previous = len(keys)
    unresolved = 0
    for stage in _STAGES:
        unresolved += unknown[stage]
        n = passed[stage]
        funnel[stage] = {
            "confirmed": n,
            "unknown": unresolved,
            "eligible": previous,
            "of_total": n / len(keys) if keys and not unresolved else None,
            "of_previous": n / previous if previous and not unresolved else None,
        }
        previous = n
    return {
        "expected": len(keys),
        "funnel": funnel,
        "first_loss": dict(missed),
        "reverse": dict(reverse),
        "tickets": len(tickets),
        "positive_selections": passed["positive_selection"],
    }


def coverage(
    expected: Collection[Opportunity] | None,
    facts: Mapping[Opportunity, Supply],
    *,
    source: str,
    contract: str,
) -> dict[str, object]:
    """Count per source and contract, retaining zero-supply weeks."""
    if expected is None:
        return {"source": source, "contract": contract, "status": "unknown_schedule"}
    if len(set(expected)) != len(expected) or not set(facts) <= set(expected):
        raise ValueError("unexpected or duplicate opportunity")
    groups: dict[tuple[str, str, str], list[Opportunity]] = defaultdict(list)
    for key in sorted(expected):
        groups[(key.week, key.league, key.market)].append(key)
    return {
        "source": source,
        "contract": contract,
        "status": "measured" if expected else "not_applicable",
        "overall": _group(list(expected), facts),
        "strata": [
            {"week": week, "league": league, "market": market, **_group(keys, facts)}
            for (week, league, market), keys in groups.items()
        ],
    }
