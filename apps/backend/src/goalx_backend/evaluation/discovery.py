"""Stage one. A predeclared close, same-contract moves and selection-sensitive CLV."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from statistics import fmean
from typing import Any, Literal

from goalx_backend.evaluation.block_power import infer
from goalx_backend.evaluation.exposure import Exposure
from goalx_backend.modelling.pricing_kernel import SHARP_1X2_WEIGHTS

_MIN_MOVE = 0.01
_POWER = 0.8
_MAX_SIZE = 0.05
_BOOKS = 2


@dataclass(frozen=True)
class Contract:
    """Same source family, direction, line, de-vig method and benchmark horizon."""

    event: str
    version: str
    market: str
    selection: str
    line: float | None
    source: str
    method: str
    horizon: Literal["sale_stop", "kickoff"]


@dataclass(frozen=True)
class Anchor:
    """One read from the frozen quote family."""

    contract: Contract
    stamp: datetime
    q: float

    def __post_init__(self) -> None:
        """Missing prices are not probability zero."""
        if not 0 < self.q < 1 or self.stamp.utcoffset() is None:
            raise ValueError("invalid anchor")


@dataclass(frozen=True)
class Tape:
    """One selected leg and paired pre-cut changes by independent sharp family."""

    exposure: Exposure
    start: Anchor
    close: Anchor | None
    deadline: datetime
    sp: float
    changes: tuple[tuple[str, float], ...]
    official_unchanged: bool
    signal: float
    hit: bool | None

    def __post_init__(self) -> None:
        """One common clock without post-deadline anchoring."""
        if (
            self.start.contract.event not in self.exposure.events
            or not self.start.contract.version
            or not self.start.stamp < self.deadline
            or not math.isfinite(self.sp)
            or self.sp <= 1
            or not 0 < self.signal < 1
            or any(not b or not -1 <= v <= 1 for b, v in self.changes)
        ):
            raise ValueError("invalid exposure")

    def provenance(self) -> str:
        """Collapse aliases before counting supporters or a conflicting move."""
        if not self.official_unchanged:
            return "official_changed"
        if not self.changes:
            return "missing_history"
        owners = set()
        for book, delta in self.changes:
            known = SHARP_1X2_WEIGHTS.get(book.strip().lower())
            if not known:
                continue
            if delta <= -_MIN_MOVE:
                return "adverse_or_split"
            if delta >= _MIN_MOVE:
                owners.add(known[0])
        if len(owners) >= _BOOKS:
            return "multi_sharp"
        return "isolated"

    def observed(self) -> bool:
        """Never splice a different handicap or substitute an earlier equal price."""
        return bool(
            self.close
            and self.close.contract == self.start.contract
            and self.start.stamp < self.close.stamp <= self.deadline
        )


def _decision(move: dict[str, Any], clv: dict[str, Any], missing: int) -> str:
    if move["estimate"] is None:
        return "unavailable"
    if any(r["power"] is None or r["power"] < _POWER for r in (move, clv)):
        return "insufficient_power"
    if any(r["size"] is None or r["size"] > _MAX_SIZE for r in (move, clv)):
        return "size_unverified"
    if missing:
        return "missing_anchors"
    if max(r["interval"][1] for r in (move, clv)) < 0:
        return "stop"
    supported = min(r["interval"][0] for r in (move, clv)) > 0
    return "eligible_for_replay" if supported else "inconclusive"


def screen(tapes: Sequence[Tape]) -> dict[str, Any]:
    """Each benchmark is separate. Missing outcomes stay missing."""
    contracts = {
        (c.market, c.selection, c.source, c.method, c.horizon)
        for c in (t.start.contract for t in tapes)
    }
    if len({(t.start.contract, t.start.stamp) for t in tapes}) != len(tapes):
        raise ValueError("duplicate decision")
    if len(contracts) > 1:
        raise ValueError("mixed close definitions")
    exposures = []
    moves = []
    edges = []
    losses = []
    floor = 0.0
    for t in tapes:
        if not t.observed() or not t.close:
            floor -= 1 / t.sp
            continue
        exposures.append(replace(t.exposure, stake=1.0))
        moves.append(t.close.q - t.start.q)
        edges.append(t.close.q - 1 / t.sp)
        if t.hit is not None:
            base = t.start.q if t.hit else 1 - t.start.q
            test = t.signal if t.hit else 1 - t.signal
            losses.append(math.log(base / test))
    n = len(tapes)
    missing = n - len(edges)
    movement = infer(exposures, moves)
    clv = infer(exposures, edges)
    lower = (sum(edges) + floor) / n if n else 0.0
    return {
        "n": n,
        "missing": missing,
        "missing_rate": missing / n if n else None,
        "movement": movement,
        "clv": clv,
        "loss_delta": fmean(losses) if losses else None,
        "resolved": len(losses),
        "adverse_rate": fmean(x < 0 for x in moves) if moves else None,
        "clv_bounds": (lower, lower + missing / n) if n else None,
        "provenance": dict(Counter(t.provenance() for t in tapes)),
        "decision": _decision(movement, clv, missing),
    }
