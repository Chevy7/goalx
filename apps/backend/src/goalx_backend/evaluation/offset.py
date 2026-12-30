"""
One bounded research challenger per feature set. No sweep and no ticket access.

M3 and M4 use the same fixed M1 offset. A later untouched inner fold controls
fallback. A development signal still needs matrix, tail and calibration review.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np
from scipy.special import softmax

from goalx_backend.data import news, player_impact
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import (
    NON_INFERIOR,
    Array,
    Design,
    Key,
    Outcome,
    Phase,
    Report,
    Trial,
    Triple,
    assessment,
    paired,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.modelling.strength import Fixture, Model

_L1 = 0.02
_CAP = 0.18
_DIM = 3
_TOL = 1e-8


@dataclass(frozen=True)
class Sample:
    """One prequential fold result and its subsequently released class label."""

    trial: Trial
    baseline: Triple
    fundamentals: Triple
    features: tuple[float, ...]
    news_delta: tuple[float, ...] | None
    result: int
    lineup_delta: player_impact.LineupReplacementDelta | None = None


def _probs(grid: ScoreMatrix, line: int | None) -> Triple:
    p = grid.hhad(line) if line is not None else grid.had()
    q = p["h"], p["d"], p["a"]
    if min(q) <= 0 or not math.isclose(sum(q), 1):
        raise ValueError("unsupported class")
    return q


def project(grid: ScoreMatrix, prob: Triple, line: int | None) -> ScoreMatrix:
    """Preserve within-class ratios. The returned research grid has no approval."""
    base = _probs(grid, line)
    if min(prob) <= 0 or not math.isclose(sum(prob), 1):
        raise ValueError("invalid class update")
    weights = [p / b for p, b in zip(prob, base, strict=True)]

    def factor(margin: int) -> float:
        return weights[0 if margin > 0 else 1 if margin == 0 else 2]

    values = tuple(
        tuple(v * factor(h - a + (line or 0)) for a, v in enumerate(row))
        for h, row in enumerate(grid.grid)
    )
    if any(v < 0 or not math.isfinite(v) for row in values for v in row):
        raise ValueError("invalid scores")
    return ScoreMatrix(
        values,
        lam_home=sum(i * sum(row) for i, row in enumerate(values)),
        lam_away=sum(i * v for row in values for i, v in enumerate(row)),
    )


def sample(
    trial: Trial,
    m1: ScoreMatrix,
    model: Model,
    game: Fixture,
    result: int,
    sheet: news.Sheet | None = None,
    history: Sequence[news.Sheet] = (),
) -> Sample:
    """Compute features only from pre-cut fits, both previous games and a matched XI."""
    k = trial.key
    if k.sid != game.sid or not model.cut <= trial.features_at <= k.cut < game.kickoff:
        raise ValueError("unmatched or delayed fit")
    strength = model.predict(game)
    base = _probs(m1, k.line)
    raw = _probs(ScoreMatrix.from_lambdas(strength.home, strength.away), k.line)
    rest = []
    for club in (game.home, game.away):
        state = model.central.teams.get(club.team)
        if state is None or state.last is None:
            raise ValueError("missing rest history")
        rest.append(min(1.0, (game.kickoff - state.last).total_seconds() / 604800))
    features = (
        *(p - b for p, b in zip(raw, base, strict=True)),
        strength.variance,
        *rest,
        (k.line or 0) / 3,
    )
    shock = None
    if (
        sheet
        and sheet.sid == k.sid
        and sheet.kickoff == game.kickoff
        and all(
            p.team == (game.home.team if p.side == "home" else game.away.team)
            for p in sheet.players
        )
    ):
        shock = news.shock(sheet, history, trial.features_at)
    return Sample(trial, base, raw, features, shock, result)


def attach_player_impact(
    row: Sample,
    sheet: news.Sheet | None,
    impact_conn: sqlite3.Connection,
    *,
    effective_salestop: datetime | None = None,
) -> Sample:
    """Attach PIT-clean Source T ``srct_player_impact`` delta to an M4 sample."""
    if sheet is None or sheet.sid != row.trial.key.sid:
        return row
    delta = player_impact.query_lineup_replacement_delta(
        impact_conn,
        sheet,
        row.trial.features_at,
        effective_salestop_utc=effective_salestop,
    )
    if delta is None:
        return replace(row, lineup_delta=None)
    news_delta = row.news_delta if row.news_delta is not None else delta.as_features()
    return replace(row, news_delta=news_delta, lineup_delta=delta)


def _inputs(rows: Sequence[Sample], full: bool) -> tuple[Array, Array]:
    x = np.asarray(
        [s.features + ((s.news_delta or ()) if full else ()) for s in rows], dtype=float
    )
    q = np.asarray([s.baseline for s in rows], dtype=float)
    if (
        not np.isfinite(x).all()
        or not np.isfinite(q).all()
        or np.any(q <= 0)
        or not np.allclose(q.sum(axis=1), 1)
    ):
        raise ValueError("invalid price or feature")
    return np.clip(x, -1.0, 1.0), q


def _residual(
    train: Sequence[Sample], inner: Sequence[Sample], *, full: bool
) -> dict[Key, Triple]:
    if not train or not inner:
        return {}
    x, q = _inputs(train, full)
    y = np.eye(_DIM)[[s.result for s in train]]
    w = np.zeros((x.shape[1], _DIM))
    step = 1 / max(1.0, np.linalg.norm(x, ord=2) ** 2 / len(x))
    logq = np.log(q)
    for _ in range(120):
        error = softmax(logq + x @ w, axis=1) - y
        z = w - step * x.T @ error / len(x)
        nxt = np.sign(z) * np.maximum(abs(z) - step * _L1, 0.0)
        if np.max(abs(nxt - w)) < _TOL:
            w = nxt
            break
        w = nxt
    test, market = _inputs(inner, full)
    change = np.clip(test @ w, -_CAP, _CAP)
    p = softmax(np.log(market) + change, axis=1)
    return {
        s.trial.key: (float(a), float(b), float(c)) if delta.any() else s.baseline
        for s, (a, b, c), delta in zip(inner, p, change, strict=True)
    }


def evaluate(
    train: Sequence[Sample],
    inner: Sequence[Sample],
    plan: Design,
    access: Access,
    origin: str,
) -> Report:
    """Evaluate both residuals on later labels and retain the rejected raw arms."""
    combined = [*train, *inner]
    keys = [s.trial.key for s in combined]
    if (
        len(set(keys)) != len(keys)
        or len({(k.market, k.benchmark, k.grade) for k in keys}) != 1
        or any(s.result not in (0, 1, 2) for s in combined)
    ):
        raise ValueError("mixed or duplicated design")
    plan.groups(keys)
    for rows, stage in ((train, Phase.TRAIN), (inner, Phase.INNER)):
        plan.authorize(
            [s.trial for s in rows], access, origin, stage, plan.edges[stage]
        )
    board = {r.trial.key: Outcome(r.baseline, r.result) for r in inner}
    m1 = {r.trial.key: r.baseline for r in inner}
    m3 = _residual(train, inner, full=False)
    m4 = _residual(
        [r for r in train if r.news_delta is not None],
        [r for r in inner if r.news_delta is not None],
        full=True,
    )
    report = assessment(
        board,
        {
            "M1": m1,
            "M2": {r.trial.key: r.fundamentals for r in inner},
            "M3": m3,
            "M4": m4,
        },
    )
    activated = []
    served = {}
    for name, raw, tests in (("M3", m3, ["M3/M1"]), ("M4", m4, ["M4/M1", "M4/M3"])):
        suitable = all(
            report["comparisons"][test]["decision"] == "eligible_for_development"
            for test in tests
        )
        upper = report["arms"][name]["all"].get("overall", {}).get("upper")
        if suitable and upper is not None and upper <= NON_INFERIOR:
            activated.append(name)
        use = raw if name in activated else {}
        served[name] = paired(
            list(board),
            list(m1.values()),
            [use.get(k, v) for k, v in m1.items()],
            [r.result for r in inner],
        )
    return {**report, "activated": activated, "served": served}
