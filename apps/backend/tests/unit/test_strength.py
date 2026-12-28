"""Zero price inputs and prequential ablations in the research-only challenger."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from goalx_backend.modelling.strength import (
    Club,
    Completed,
    Environment,
    Fixture,
    Process,
    fit,
)

T = datetime(2025, 1, 1, tzinfo=UTC)
D = timedelta(days=1)
A = Club(team="Ajax", division="NL")
B = Club(team="Arsenal", division="PL")


def game(n: int, home=A, away=B, league="CL", season="25"):
    return Fixture(
        sid=str(n),
        home=home,
        away=away,
        league=league,
        season=season,
        kickoff=T + D * n,
    )


def result(n: int, **kw):
    return Completed(game=game(n), goals=(2, 0), released=T + D * (n + 1), **kw)


ENV = {
    "NL": Environment(tempo=1.55, drift=0.014, level=-0.15),
    "PL": Environment(tempo=1.2, drift=0.009, level=0.15),
    "CL": Environment(tempo=1.3, drift=0.01),
}


def test_no_odds_or_future_labels_and_no_cross_league_guess():
    with pytest.raises(ValidationError, match="odds"):
        Fixture.model_validate({**game(8).model_dump(), "odds": [1, 2, 3]})
    unknown = dict(ENV)
    unknown["PL"] = Environment(tempo=1.2, drift=0.01)
    with pytest.raises(ValueError, match="scale"):
        fit([], unknown, T).predict(game(1))
    neutral = fit([], ENV, T).predict(game(8))
    assert neutral.home < neutral.away
    assert fit([result(0)], ENV, T).predict(game(8)) == neutral
    assert fit([result(0)], ENV, T + D * 2).predict(game(8)).home > neutral.home
    with pytest.raises(ValueError, match="duplicate"):
        fit([result(1), result(1)], ENV, T + D * 4)
    with pytest.raises(ValueError, match="cut"):
        fit([], ENV, T + D * 4).predict(game(2))


def test_dynamic_state_weekly_refit_and_bilateral_process():
    cut = T + 60 * D
    rows = [
        result(i, process=Process(effective=(0.2, 2.0), published=T + 55 * D))
        for i in range(0, 50, 7)
    ]
    delayed = fit(rows, ENV, cut - 9 * D)
    goals = fit([result(i) for i in range(0, 50, 7)], ENV, cut - 9 * D)
    assert delayed.predict(game(70)) == goals.predict(game(70))
    model = fit(rows, ENV, cut, draws=12)
    rates = model.predict(game(70))
    assert rates.away > goals.predict(game(70)).away
    assert len(set(rates.draws)) > 1
    assert all(h > 0 and a > 0 for h, a in rates.draws)
    moved = A.model_copy(update={"revision": "coach-2"})
    assert model.predict(game(70, home=moved)).variance > rates.variance
    assert model.predict(game(70, season="26")).variance > rates.variance
    promoted = A.model_copy(update={"division": "PL", "promoted": True})
    assert model.predict(game(70, home=promoted)).variance > rates.variance
    assert model.predict(game(70)) == rates


def test_legacy_analyst_and_fusion_sweep_cannot_activate():
    from goalx_backend import tasks

    assert tasks.scout_line() == {
        "status": "observer_only",
        "calls": 0,
        "fusion": "retired",
    }


def test_frozen_offset_copy_out_of_sample_and_consistency():
    from dataclasses import replace

    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.data.research_ledger import Access
    from goalx_backend.evaluation.challenge import Design, Key, Trial
    from goalx_backend.evaluation.offset import evaluate, project, sample
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    model = fit([result(i) for i in range(0, 50, 7)], ENV, T + 59 * D, draws=4)
    matrix = ScoreMatrix.from_lambdas(1.5, 1.2)

    def row(i):
        cut = T + (60 + i) * D
        k = Key(str(61 + i), "v1", cut, "had", None, "dc", "v", EvidenceGrade.STRICT)
        return sample(Trial(k, cut, cut + 2 * D), matrix, model, game(61 + i), i % 3)

    rows = [row(i) for i in (*range(30), *range(40, 55))]
    access = Access(
        frozenset(f"sid:{r.trial.key.sid}" for r in rows),
        frozenset(),
        {},
        frozenset({"panel"}),
    )
    plan = Design(tuple(T + D * (60 + n * 40) for n in range(7)))
    train = [replace(r, features=(0.0,) * len(r.features)) for r in rows[:30]]
    same = evaluate(train, rows[30:], plan, access, "panel")
    assert same["comparisons"]["M3/M1"]["decision"] == "copy"
    assert same["comparisons"]["M4/M3"]["n"] == 0
    assert same["activated"] == []
    failed = evaluate(
        [replace(r, result=0) for r in rows[:30]],
        [replace(r, result=2) for r in rows[30:]],
        plan,
        access,
        "panel",
    )
    assert failed["comparisons"]["M3/M1"]["conditional_logloss"] > 0
    assert failed["activated"] == []
    assert failed["served"]["M3"]["incremental_edge"] == 0
    with pytest.raises(PermissionError, match="label"):
        evaluate(
            [replace(r, trial=replace(r.trial, ready=T + 115 * D)) for r in train],
            rows[30:],
            plan,
            access,
            "panel",
        )
    update = project(matrix, (0.48, 0.3, 0.22), None)
    assert update.had()["h"] == pytest.approx(0.48)
    assert update.had()["h"] == pytest.approx(
        update.hhad(-1)["h"] + update.hhad(-1)["d"]
    )
    with pytest.raises(ValueError):
        project(matrix, (-0.1, 0.8, 0.3), None)
