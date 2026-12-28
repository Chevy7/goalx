"""
One historical confirmation per programme, distinct from development.

Human approvals and signed artifact checksums are imported evidence. This
module neither creates approvals nor connects to an operational data source.
The workstation journal is the single authority and must not be cloned to
obtain another attempt.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import maximum_bipartite_matching

from goalx_backend.data.research_ledger import Entry, SampleTouchLedger, Status, ledger
from goalx_backend.evaluation.block_power import MIN_CLUSTERS
from goalx_backend.evaluation.funnel import Replay, registered, verdict

type Hash = Annotated[str, Field(pattern="^[0-9a-f]{64}$")]
type Name = Annotated[str, Field(min_length=1)]
type Policy = Literal["strict_change_5m", "confirmed_menu_5m"]
_PROGRAM = "quant-credibility-20261227"
_ROLES = ("G1", "G2", "G3", "development", "power")


class _Frozen(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        revalidate_instances="always",
        str_strip_whitespace=True,
    )


class Inputs(_Frozen):
    """Recomputed independently by the runner before opening the restricted reader."""

    strategy: Name
    policy: Policy
    commit: str = Field(pattern="^[0-9a-f]{40}$")
    environment: Hash
    model: Hash
    manifest: Hash
    inputs: Hash
    generation: Name


def _cluster_ceiling(days: tuple[date, ...], keys: tuple[str, ...]) -> int:
    """
    Each independent cluster needs a distinct fixture and a distinct week.

    A sparse matching bounds the count even when many games occur in one week
    and one game reappears across many weeks. Tax and campaign links may lower it.
    """
    scope = set(keys)
    calendar = {str(d): d.isocalendar()[:2] for d in days}
    weeks = {w: i for i, w in enumerate(sorted(set(calendar.values())))}
    events: dict[str, int] = {}
    rows, cols = [], []
    for key in keys:
        if not key.startswith("opportunity:"):
            continue
        day, _, game = key.removeprefix("opportunity:").partition(":")
        if (
            day not in calendar
            or not game.strip()
            or game.strip() != game
            or f"fixture:{game}" not in scope
        ):
            raise ValueError("invalid independent exposure key")
        rows.append(weeks[calendar[day]])
        cols.append(events.setdefault(game, len(events)))
    if not rows:
        return 0
    matrix = csr_matrix(
        (np.ones(len(rows), dtype=bool), (rows, cols)), shape=(len(weeks), len(events))
    )
    return int(
        np.count_nonzero(maximum_bipartite_matching(matrix, perm_type="column") >= 0)
    )


class Protocol(_Frozen):
    """Bind the opportunity manifest, budget, target, test and finite forward stop."""

    inputs: Inputs
    reservation: Name
    days: tuple[date, ...]
    keys: tuple[Name, ...]
    min_tickets: int = Field(ge=MIN_CLUSTERS)
    min_clusters: int = Field(ge=MIN_CLUSTERS)
    expected_tickets: int
    expected_clusters: int
    preflight_power: float = Field(ge=0.8, le=1)
    false_alarm: float = Field(ge=0, le=0.05)
    policy_tested: Policy
    annual_target: Literal[20000, 80000]
    bankroll: float = Field(gt=0)
    benchmark: Name
    settlement: Name
    anomaly: Literal["stop"]
    forward_start: date
    forward_end: date
    forward_limit: int = Field(gt=0)
    forward_exit: Name
    evidence: Hash
    seed: Literal[120928] = 120928
    primary: Literal["after_tax_net_less_fees"] = "after_tax_net_less_fees"
    test: Literal["two_sided_95_week_cluster_4000"] = "two_sided_95_week_cluster_4000"
    outlier_gate: Literal["positive_without_best_period"] = (
        "positive_without_best_period"
    )
    effect: Literal["roi+0.03"] = "roi+0.03"

    @model_validator(mode="after")
    def sufficient(self) -> Self:
        """Preflight uses only reviewed metadata, never any candidate's outcomes."""
        if (
            self.inputs.policy != self.policy_tested
            or not self.days
            or self.days != tuple(sorted(set(self.days)))
            or len(set(self.keys)) != len(self.keys)
            or not {f"day:{d}" for d in self.days} <= set(self.keys)
            or not self.days[-1] < self.forward_start < self.forward_end
        ):
            raise ValueError("invalid window or changed policy")
        if (
            self.expected_tickets < self.min_tickets
            or not self.min_clusters <= self.expected_clusters <= self.expected_tickets
            or self.expected_clusters > _cluster_ceiling(self.days, self.keys)
        ):
            raise ValueError("insufficient independent exposure")
        return self

    @property
    def digest(self) -> str:
        """Changing any opportunity, gate, clock or artifact invalidates approval."""
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()


def _check(store: SampleTouchLedger, plan: Protocol) -> None:
    if store.record("reveal", _PROGRAM):
        raise PermissionError("confirmation spent")
    reservation = store.record("reserve", plan.reservation)
    if not reservation or set(plan.keys) != set(reservation.aliases):
        raise PermissionError("reservation mismatch")
    access = store.access()
    if plan.inputs.manifest not in access.origins or any(
        access.status(k) != Status.RESERVED for k in plan.keys
    ):
        raise PermissionError("unregistered or contaminated population")
    for role in _ROLES:
        proof = store.record("approval", role + ":" + plan.digest)
        if not proof or proof.family != role or proof.origin != plan.evidence:
            raise PermissionError("missing or changed approval: " + role)


def freeze(path: Path, plan: Protocol) -> str:
    """Pin a single strategy after signed approval. No access to confirmation data."""
    plan = Protocol.model_validate(plan)
    with ledger(path) as store:
        _check(store, plan)
        store.append(
            [Entry("freeze", _PROGRAM, plan.digest, plan.keys, plan.model_dump_json())]
        )
    return plan.digest


def _claim(path: Path, plan: Protocol, actual: Inputs) -> None:
    if plan.inputs != actual:
        raise PermissionError("frozen artifact mismatch")
    with ledger(path) as store:
        frozen = store.record("freeze", _PROGRAM)
        if (
            not frozen
            or frozen.family != plan.digest
            or frozen.origin != plan.model_dump_json()
        ):
            raise PermissionError("unregistered or changed confirmation")
        _check(store, plan)
        store.append(
            [Entry("reveal", _PROGRAM, plan.inputs.strategy, plan.keys, plan.digest)]
        )
    # Committed before control crosses the first potentially observable boundary.


def _evaluate(plan: Protocol, data: Replay) -> dict[str, Any]:
    if data.days != plan.days:
        raise ValueError("different opportunity calendar")
    scope = set(plan.keys)
    for r in (*data.candidate, *data.control):
        if not registered(scope, r.exposure):
            raise ValueError("unregistered event")
    candidate, control = data.reports()
    if max(candidate["required_capital"], control["required_capital"]) > plan.bankroll:
        raise ValueError("capital limit")
    small = (
        candidate["decisions"] < plan.min_tickets
        or candidate["inference"]["clusters"] < plan.min_clusters
    )
    targets = {
        str(t): (
            "insufficient_power" if small else verdict(candidate, control, target=t)
        )
        for t in (20000, 80000)
    }
    return {
        "status": targets[str(plan.annual_target)],
        "targets": targets,
        "candidate": candidate,
        "control": control,
        "net_delta": round(candidate["net"] - control["net"], 2),
        "budget": 0,
        "protocol": plan.digest,
    }


def _finish(path: Path, plan: Protocol, out: dict[str, Any]) -> dict[str, Any]:
    payload = json.dumps(out, allow_nan=False, sort_keys=True)
    with ledger(path) as store:
        store.append([Entry("report", _PROGRAM, plan.digest, (), payload)])
    return json.loads(payload)


def run_once(
    path: Path, plan: Protocol, actual: Inputs, read_only: Callable[[], Replay]
) -> dict[str, Any]:
    """Spend before the read. Failures, including an unrecorded crash, cannot retry."""
    _claim(path, plan, actual)
    try:
        output = _evaluate(plan, read_only())
    except Exception as exc:
        _finish(
            path,
            plan,
            {
                "status": "aborted",
                "reason": type(exc).__name__,
                "protocol": plan.digest,
                "budget": 0,
            },
        )
        raise
    return _finish(path, plan, output)


def report(path: Path) -> dict[str, Any] | None:
    """Inspect frozen results only. Never reconstruct a missing result by rerunning."""
    with ledger(path, readonly=True) as store:
        out = store.record("report", _PROGRAM)
        if out:
            return json.loads(out.origin)
        if store.record("reveal", _PROGRAM):
            return {"status": "consumed_without_report", "budget": 0}
    return None
