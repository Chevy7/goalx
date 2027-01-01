"""Exact-denominator, forward-only comparisons for M0 through M4."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray

from goalx_backend.data.pit import EvidenceGrade, utc_time
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.exposure import Exposure, clusters

type Triple = tuple[float, float, float]
type Array = NDArray[np.float64]
type Report = dict[str, Any]
_DEVIATION = 0.005
_MIN_WEEKS = 30
_MAX_ECE = 0.03
NON_INFERIOR = 0.001
_FAMILY = 32
_LOW_SLOPE = 0.5
_HIGH_SLOPE = 1.5
_BINS = 10
_DRAWS = 2000

#: Default conservative G3 sealed holdout start (UTC). Callers with a
#: pre-registered Design override this via ``--sealed-start`` or ``design_edges``.
DEFAULT_G3_SEALED_START = datetime(2026, 7, 1, tzinfo=UTC)


class Phase(IntEnum):
    """Later phases never enter an earlier fit."""

    TRAIN = 1
    INNER = 2
    CALIBRATION = 3
    DEVELOPMENT = 4
    SEALED = 5
    FORWARD = 6


@dataclass(frozen=True)
class Key:
    """Complete opportunity identity. A changed line or price starts a new unit."""

    sid: str
    version: str
    cut: datetime
    market: Literal["had", "hhad"]
    line: int | None
    benchmark: str
    quote: str
    grade: EvidenceGrade

    def __post_init__(self) -> None:
        """Reject malformed or ambiguous design inputs before opening data."""
        if (
            not all((self.sid, self.version, self.benchmark, self.quote))
            or utc_time(self.cut) is None
            or self.grade not in (EvidenceGrade.STRICT, EvidenceGrade.SOURCE)
            or self.market not in {"had", "hhad"}
            or (self.market == "had") != (self.line is None)
            or (self.line is not None and type(self.line) is not int)
        ):
            raise ValueError("invalid comparison key")


@dataclass(frozen=True)
class Trial:
    """Metadata available before materializing labels, features or cached fits."""

    key: Key
    features_at: datetime
    ready: datetime | None


@dataclass(frozen=True)
class Design:
    """Seven UTC boundaries, half-open windows. The reveal protocol is separate."""

    edges: tuple[datetime, ...]

    def __post_init__(self) -> None:
        """Reject malformed or ambiguous design inputs before opening data."""
        if (
            len(self.edges) != len(Phase) + 1
            or any(utc_time(t) is None for t in self.edges)
            or tuple(sorted(set(self.edges))) != self.edges
        ):
            raise ValueError("overlapping or invalid stages")

    def phase(self, cut: datetime) -> Phase:
        """Reject rather than clip an out-of-design timestamp."""
        for p in Phase:
            if self.edges[p - 1] <= cut < self.edges[p]:
                return p
        raise PermissionError("outside design")

    def authorize(
        self,
        trials: Sequence[Trial],
        access: Access,
        origin: str,
        stage: Phase,
        before: datetime,
    ) -> None:
        """Enforce the earlier stage, registered input, label purge and OOF timing."""
        if stage >= Phase.SEALED or utc_time(before) is None:
            raise PermissionError("sealed and forward stages cannot be loaded here")
        access.require_development(["sid:" + t.key.sid for t in trials], origin=origin)
        if len({t.key.grade for t in trials}) != 1:
            raise PermissionError("mixed evidence tiers")
        for t in trials:
            if (
                self.phase(t.key.cut) != stage
                or utc_time(t.features_at) is None
                or t.features_at > t.key.cut
                or t.ready is None
                or utc_time(t.ready) is None
                or not t.key.cut < t.ready < before
            ):
                raise PermissionError("wrong phase, delayed label or future feature")

    def groups(self, keys: Sequence[Key]) -> dict[str, Phase]:
        """Call on the opportunity manifest so all beats of an event stay together."""
        result: dict[str, Phase] = {}
        for k in keys:
            if result.setdefault(k.sid, self.phase(k.cut)) != self.phase(k.cut):
                raise PermissionError("one event straddles a split")
        return result


@dataclass(frozen=True)
class Outcome:
    """Frozen fallback and the subsequently resolved home/draw/away class."""

    baseline: Triple
    result: int


def _array(probs: Sequence[Triple]) -> Array:
    p = np.asarray(probs, dtype=float)
    if (
        p.shape != (len(probs), 3)
        or not np.all(np.isfinite(p))
        or np.any(p <= 0)
        or not np.allclose(p.sum(axis=1), 1, rtol=0, atol=1e-8)
    ):
        raise ValueError("incomplete or invalid probability vector")
    return p


def _loss(p: Array, y: Array) -> tuple[Array, Array]:
    return -(np.log(p) * y).sum(axis=1), np.square(
        np.cumsum(p - y, axis=1)[:, :-1]
    ).mean(axis=1)


def _metrics(p: Array, y: Array) -> Report:
    ll, rps = _loss(p, y)
    idx = np.minimum(_BINS - 1, (p * _BINS).astype(int))
    ece = sum(abs(float((p - y)[idx == i].sum())) for i in range(_BINS)) / p.size
    return {
        "n": len(p),
        "logloss": float(ll.mean()),
        "rps": float(rps.mean()),
        "brier": float(((p - y) ** 2).sum(axis=1).mean()),
        "ece": ece,
    }


def _blocks(keys: Sequence[Key], loss: Array) -> Report:
    # Folds and weeks use UTC. Shared fixtures connect all of their weeks.
    panel = [Exposure(k.cut.astimezone(UTC).date(), (k.sid,), k.sid, 1.0) for k in keys]
    blocks = clusters(panel)
    blocks.sort(key=lambda group: min(panel[i].day for i in group))
    totals = np.asarray([sum(loss[i] for i in group) for group in blocks])
    counts = np.asarray([len(group) for group in blocks])
    n = len(blocks)
    if n <= 1:
        return {"clusters": n, "interval": None, "upper": None}
    rng = np.random.default_rng(120928)
    picks = rng.integers(n, size=(_DRAWS, n))
    draws = totals[picks].sum(axis=1) / counts[picks].sum(axis=1)
    lo, hi, upper = np.quantile(draws, [0.025, 0.975, 1 - 0.05 / _FAMILY])
    return {
        "clusters": n,
        "interval": [float(lo), float(hi)],
        "upper": float(upper) if n >= _MIN_WEEKS else None,
    }


def _deviations(keys: Sequence[Key], p: Array, q: Array, y: Array) -> Report:
    delta = p - q
    rows = np.arange(len(keys)), np.argmax(abs(delta), axis=1)
    x = delta[rows]
    residual = (y - q)[rows]
    mask = abs(x) > _DEVIATION
    if not mask.any():
        return {
            "effective_deviation_rate": 0.0,
            "direction": None,
            "slope": None,
            "conditional_logloss": None,
            "conditional_rps": None,
            "bands": [],
            "decision": "copy",
            "incremental_edge": 0.0,
        }
    loss, r = _loss(p, y)
    l0, r0 = _loss(q, y)
    selected = [k for k, use in zip(keys, mask, strict=True) if use]
    x, residual = x[mask], residual[mask]
    bin_id = np.digitize(abs(x), [0.01, 0.02, 0.05])
    bands = []
    for i in np.unique(bin_id):
        m = bin_id == i
        bands.append(
            {
                "bin": int(i),
                "n": int(sum(m)),
                "step": float(abs(x[m]).mean()),
                "residual": float(np.mean(residual[m] * np.sign(x[m]))),
            }
        )
    return {
        "effective_deviation_rate": float(np.mean(mask)),
        "direction": float(np.mean(x * residual > 0)),
        "slope": float(x @ residual / (x @ x)),
        "bands": bands,
        "conditional_logloss": float((loss - l0)[mask].mean()),
        "conditional_rps": float((r - r0)[mask].mean()),
        "conditional": _blocks(selected, (loss - l0)[mask]),
        "incremental_edge": None,
    }


def paired(
    keys: Sequence[Key],
    base: Sequence[Triple],
    raw: Sequence[Triple],
    results: Sequence[int],
) -> Report:
    """Keep raw scores regardless of the prospective deployment decision."""
    if not keys:
        return {"n": 0, "decision": "unavailable", "incremental_edge": None}
    if (
        len(set(keys)) != len(keys)
        or len({(k.market, k.grade, k.benchmark) for k in keys}) != 1
        or not len(base) == len(raw) == len(results) == len(keys)
        or any(i not in (0, 1, 2) for i in results)
    ):
        raise ValueError("unpaired or mixed comparisons")
    p, q = _array(raw), _array(base)
    y = np.eye(3)[list(results)]
    ll, rps = _loss(p, y)
    base_ll, base_rps = _loss(q, y)
    report = _metrics(p, y)
    blocks = _blocks(keys, ll - base_ll)
    report.update(
        overall=blocks,
        delta_logloss=float((ll - base_ll).mean()),
        delta_rps=float((rps - base_rps).mean()),
        **_deviations(keys, p, q, y),
    )
    if report.get("decision") == "copy":
        return report
    bound = report["conditional"]["upper"]
    success = (
        bound is not None
        and bound < 0
        and blocks["upper"] is not None
        and blocks["upper"] <= NON_INFERIOR
        and report["ece"] <= _MAX_ECE
        and _LOW_SLOPE <= report["slope"] <= _HIGH_SLOPE
    )
    report["decision"] = "eligible_for_development" if success else "fallback"
    return report


def assessment(
    board: Mapping[Key, Outcome],
    arms: Mapping[str, Mapping[Key, Triple]],
    *,
    include_endogenous_challenger: bool = False,
) -> Report:
    """Common panel, all opportunities under frozen fallback, and pairwise ablations."""
    common = set(board)
    for raw in arms.values():
        if not raw.keys() <= board.keys():
            raise ValueError("prediction outside opportunity manifest")
        common.intersection_update(raw)
    shared = [k for k in board if k in common]

    def compare(
        keys: list[Key], raw: Mapping[Key, Triple], ref: Mapping[Key, Triple]
    ) -> Report:
        return paired(
            keys,
            [ref[k] for k in keys],
            [raw[k] for k in keys],
            [board[k].result for k in keys],
        )

    baseline = {k: v.baseline for k, v in board.items()}
    reports = {}
    for name, raw in arms.items():
        reports[name] = {
            "raw_count": len(raw),
            "fallback_count": len(board) - len(raw),
            "common": compare(shared, raw, baseline),
            "all": compare(list(board), {**baseline, **raw}, baseline),
        }
    comparisons = {}
    for left, right in (
        ("M4", "M3"),
        ("M4", "M1"),
        ("M3", "M1"),
        ("M1", "M0"),
        ("M2", "M1"),
    ):
        if left in arms and right in arms:
            keys = [k for k in board if k in arms[left] and k in arms[right]]
            comparisons[f"{left}/{right}"] = compare(keys, arms[left], arms[right])
    out: Report = {
        "common": len(shared) if arms else 0,
        "opportunities": len(board),
        "arms": reports,
        "comparisons": comparisons,
    }
    if include_endogenous_challenger:
        out["endogenous_challenger_enabled"] = True
    return out
