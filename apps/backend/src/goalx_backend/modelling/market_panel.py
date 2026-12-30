"""
M0. Source-specific odds conversion and trailing bookmaker reliability.

The two probability transforms OO-EPC and FL-GLM follow algorithms 5 and 6
of https://arxiv.org/abs/2604.17194. They have no acceptance privileges.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.special import logsumexp

from goalx_backend import odds_math
from goalx_backend.modelling.pricing_kernel import (
    COPY_CORR_THRESHOLD,
    SHARP_1X2_WEIGHTS,
)

type Triple = tuple[float, float, float]
type Segment = tuple[str, str, str]
_MIN_TRAIN = 100
_MIN_BOOK = 30
_OUTCOMES = 3
_COPY_CORR = COPY_CORR_THRESHOLD
_BANDS = (2.0, 4.0, 8.0)
_SHARP = frozenset(("pinnacle", "crown_fallback", "sbobet_fallback"))


@dataclass(frozen=True)
class Book:
    """One atomic three-way price."""

    name: str
    odds: Triple
    seen: datetime

    @property
    def owner(self) -> str | None:
        """Only registered bookmaker feeds have a vote, once per real book."""
        key = self.name.strip().lower()
        if key in SHARP_1X2_WEIGHTS:
            return SHARP_1X2_WEIGHTS[key][0]
        if key in {"8", "bet365"}:
            return "srct:1x2:8"
        return (
            key
            if key.startswith("srct:1x2:") and key.removeprefix("srct:1x2:").isdecimal()
            else None
        )


@dataclass(frozen=True)
class MarketBoard:
    """All quotes for one fixture, time and market."""

    league: str
    horizon: str
    market: str
    cut: datetime
    books: tuple[Book, ...]
    event_id: str

    @property
    def segment(self) -> Segment:
        """One fitting population. No pooling across markets."""
        return self.league, self.horizon, self.market

    def prices(self) -> dict[str, Book]:
        """Latest quote per owner. Conflicting simultaneous versions abstain."""
        latest: dict[str, Book] = {}
        conflicts = set()
        if self.cut.utcoffset() is None:
            raise ValueError("invalid board cut")
        available = [
            b
            for b in self.books
            if b.seen.utcoffset() is not None
            and self.cut - timedelta(minutes=30) <= b.seen <= self.cut
        ]
        for b in sorted(available, key=lambda x: x.seen):
            name = b.owner
            if not name:
                continue
            old = latest.get(name)
            if old and old.seen == b.seen and old.odds != b.odds:
                conflicts.add(name)
            elif old is None or b.seen > old.seen:
                conflicts.discard(name)
            latest[name] = b
        return {
            k: b for k, b in latest.items() if k not in conflicts and _valid(b.odds)
        }


@dataclass(frozen=True)
class Skill:
    """Frozen trailing GLM, odds-band residuals and loss/correlation estimates."""

    segment: Segment
    as_of: datetime
    beta: float
    correction: tuple[float, ...]
    precision: dict[str, float]
    correlations: dict[tuple[str, str], float]


@dataclass(frozen=True)
class Consensus:
    """Normalized family weights after synchronization suppression."""

    probs: Triple
    weights: dict[str, float]


def _valid(odds: Triple) -> bool:
    return len(odds) == _OUTCOMES and all(math.isfinite(o) and o > 1 for o in odds)


def _band(o: float) -> int:
    return sum(o >= b for b in _BANDS)


def _normal(values: Sequence[float]) -> Triple:
    a, b, c = values
    scale = a + b + c
    return float(a / scale), float(b / scale), float(c / scale)


def devig(name: str, odds: Triple, model: Skill | None = None) -> Triple:
    """Fair three-way probabilities. Unknown and untrained methods fail closed."""
    if not _valid(odds):
        raise ValueError("invalid three-way odds")
    methods = {
        "multiplicative": odds_math.normalized_implied,
        "shin": odds_math.shin_implied,
        "power": odds_math.power_implied,
    }
    if name in methods:
        return _normal(methods[name](odds))
    if name == "oo_epc":
        inverse = [1 / o for o in odds]
        scale = [math.sqrt(1 - x) for x in inverse]
        z = (sum(inverse) - 1) / sum(scale)
        adjusted = [x - z * s for x, s in zip(inverse, scale, strict=True)]
        return _normal(adjusted if min(adjusted) > 0 else inverse)
    if model and name == "fl_glm":
        return _normal([o ** (-model.beta) for o in odds])
    if model and name == "band":
        return _normal([math.exp(model.correction[_band(o)]) / o for o in odds])
    raise ValueError("method not fitted")


def _independent(prices: dict[str, Book], model: Skill | None) -> list[str]:
    keep = []
    for k in sorted(prices, key=lambda k: (k not in _SHARP, k != "pinnacle", k)):

        def copied(j: str, key: str = k) -> bool:
            same = prices[key].odds == prices[j].odds and abs(
                prices[key].seen - prices[j].seen
            ) <= timedelta(minutes=1)
            return same or bool(
                model and model.correlations.get((key, j), 0.0) >= _COPY_CORR
            )

        if not any(copied(j) for j in keep):
            keep.append(k)
    return keep


def consensus(board: MarketBoard, model: Skill | None = None) -> Consensus | None:
    """Synchronized prices get one vote. Soft mass is capped at sharp mass."""
    if model and (model.segment != board.segment or model.as_of >= board.cut):
        raise PermissionError("wrong segment or in-sample weights")
    prices = board.prices()
    owners = _independent(prices, model)
    raw = {k: (model.precision.get(k, 1.0) if model else 1.0) for k in owners}
    sharp = sum(w for k, w in raw.items() if k in _SHARP)
    if not sharp:
        return None
    soft = sum(raw.values()) - sharp
    if soft > sharp:
        for k in raw.keys() - _SHARP:
            raw[k] *= sharp / soft
    total = sum(raw.values())
    weights = {k: v / total for k, v in raw.items()}
    rows = [devig("shin", prices[k].odds) for k in owners]
    return Consensus(
        _normal(
            [
                sum(w * p[i] for w, p in zip(weights.values(), rows, strict=True))
                for i in range(3)
            ]
        ),
        weights,
    )


def _skill(
    residuals: dict[str, dict[int, np.ndarray]],
) -> tuple[dict[str, float], dict[tuple[str, str], float]]:
    prec = {}
    corr = {}
    for k, errors in residuals.items():
        if len(errors) < _MIN_BOOK:
            continue
        # Shrunk inverse Brier risk with a unit-scale pooled prior.
        prec[k] = (len(errors) + _MIN_BOOK) / (
            sum(float(e @ e) for e in errors.values()) + _MIN_BOOK
        )
        for j in prec.keys() - {k}:
            overlap = sorted(errors.keys() & residuals[j].keys())
            if len(overlap) < _MIN_BOOK:
                continue
            a, b = (np.concatenate([residuals[q][i] for i in overlap]) for q in (k, j))
            if a.std() and b.std():
                corr[k, j] = corr[j, k] = float(np.corrcoef(a, b)[0, 1])
    return prec, corr


def _training_segment(history: Sequence[tuple[MarketBoard, int, datetime]]) -> Segment:
    ids = {board.event_id for board, _, _ in history}
    if not all(ids) or len(ids) != len(history):
        raise ValueError("repeated or missing training event")
    return history[0][0].segment


def train(
    history: Sequence[tuple[MarketBoard, int, datetime]], before: datetime
) -> Skill | None:
    """Only resolved earlier games. Use the anchor once per game for odds bias."""
    if not history:
        return None
    segment = _training_segment(history)
    residuals: dict[str, dict[int, np.ndarray]] = defaultdict(dict)
    features = []
    y = []
    expected = np.zeros(len(_BANDS) + 1)
    hit = np.zeros_like(expected)
    for i, (board, label, ready) in enumerate(history):
        if (
            not board.cut < ready < before
            or board.segment != segment
            or label not in (0, 1, 2)
        ):
            raise PermissionError("late outcome or mixed training segment")
        prices = board.prices()
        for owner, b in prices.items():
            residuals[owner][i] = np.asarray(devig("shin", b.odds)) - np.eye(3)[label]
        if "pinnacle" not in prices:
            continue
        odds = prices["pinnacle"].odds
        features.append(odds)
        y.append(label)
        for j, v in enumerate(devig("multiplicative", odds)):
            expected[_band(odds[j])] += v
            hit[_band(odds[j])] += int(j == label)
    if len(y) < _MIN_TRAIN:
        return None
    logp = -np.log(features)

    def nll(beta: float) -> float:
        return float(
            (logsumexp(beta * logp, axis=1) - beta * logp[np.arange(len(y)), y]).mean()
        )

    fit = minimize_scalar(nll, bounds=(0.5, 2.0), method="bounded")
    if not fit.success:
        return None
    precision, corr = _skill(residuals)
    return Skill(
        segment,
        before,
        float(fit.x),
        tuple(np.log((hit + 10) / (expected + 10))),
        precision,
        corr,
    )
