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


def test_promoted_newcomer_prior_and_lower_division_arrival():
    """Ex-V4-6: newly promoted club gets calibrated negative prior & higher variance."""
    envs = {
        "TOP": Environment(tempo=1.35, drift=0.01, level=0.2, promoted_prior=-0.22),
        "TIER2": Environment(tempo=1.20, drift=0.01, level=-0.3),
        "TOP_MILD": Environment(
            tempo=1.35, drift=0.01, level=0.2, promoted_prior=-0.12
        ),
    }
    returner = Club(team="Mid", division="TOP")
    newcomer = Club(team="Rookie", division="TOP", promoted=True)
    lower_club = Club(team="Climber", division="TIER2")
    climbed = Club(team="Climber", division="TOP", promoted=True)

    # Train Climber briefly in tier 2 so it arrives from a lower division.
    t2_rows = [
        Completed(
            game=Fixture(
                sid=f"t2-{i}",
                home=lower_club,
                away=Club(team="T2Opp", division="TIER2"),
                league="TIER2",
                season="24",
                kickoff=T + D * i,
            ),
            goals=(1, 1),
            released=T + D * (i + 1),
        )
        for i in range(0, 21, 7)
    ]
    model = fit(t2_rows, envs, T + 30 * D)

    # Compare newcomer vs non-promoted returner in the same top-flight fixture.
    vs_mid = Fixture(
        sid="p-mid",
        home=returner,
        away=Club(team="Peer", division="TOP"),
        league="TOP",
        season="25",
        kickoff=T + 40 * D,
    )
    vs_new = Fixture(
        sid="p-new",
        home=newcomer,
        away=Club(team="Peer", division="TOP"),
        league="TOP",
        season="25",
        kickoff=T + 40 * D,
    )
    vs_climber = Fixture(
        sid="p-climb",
        home=climbed,
        away=Club(team="Peer", division="TOP"),
        league="TOP",
        season="25",
        kickoff=T + 40 * D,
    )
    pred_mid = model.predict(vs_mid)
    pred_new = model.predict(vs_new)
    pred_climber = model.predict(vs_climber)

    # Newcomer scores fewer goals, concedes more, and has strictly higher variance.
    assert pred_new.home < pred_mid.home
    assert pred_new.away > pred_mid.away
    assert pred_new.variance > pred_mid.variance
    assert pred_new.home / pred_mid.home == pytest.approx(
        0.8025, rel=0.01
    )  # exp(-0.22)

    # Competition-calibrated offset: steeper league prior produces larger penalty.
    pred_mild = model.predict(
        Fixture(
            sid="p-mild",
            home=Club(team="RookieMild", division="TOP_MILD", promoted=True),
            away=Club(team="PeerMild", division="TOP_MILD"),
            league="TOP_MILD",
            season="25",
            kickoff=T + 40 * D,
        )
    )
    assert pred_new.home < pred_mild.home

    # Club arriving from lower division gets negative prior + elevated variance.
    assert pred_climber.home < pred_mid.home
    assert pred_climber.away > pred_mid.away
    assert pred_climber.variance > pred_mid.variance


def test_dynamic_per_competition_hfa_and_cup_partial_pooling():
    """Ex-V4-6: per-Competition HFA evolves dynamically & pools low-sample cups."""
    envs = {
        "STRONG_HFA": Environment(
            tempo=1.30, drift=0.01, hfa_decay=0.70, hfa_pool_weight=4.0
        ),
        "WEAK_HFA": Environment(
            tempo=1.30, drift=0.01, hfa_decay=0.70, hfa_pool_weight=4.0
        ),
        "NEW_CUP": Environment(
            tempo=1.30, drift=0.01, hfa_decay=0.70, hfa_pool_weight=6.0
        ),
    }
    rows: list[Completed] = []
    # 20 home-dominant fixtures in STRONG_HFA vs 20 away-heavy fixtures in WEAK_HFA.
    for i in range(20):
        sh_h = Club(team=f"SH{i % 4}", division="STRONG_HFA")
        sh_a = Club(team=f"SH{(i + 1) % 4}", division="STRONG_HFA")
        rows.append(
            Completed(
                game=Fixture(
                    sid=f"sh-{i}",
                    home=sh_h,
                    away=sh_a,
                    league="STRONG_HFA",
                    season="24",
                    kickoff=T + D * i,
                ),
                goals=(3, 0),
                released=T + D * (i + 1),
            )
        )
        wh_h = Club(team=f"WH{i % 4}", division="WEAK_HFA")
        wh_a = Club(team=f"WH{(i + 1) % 4}", division="WEAK_HFA")
        rows.append(
            Completed(
                game=Fixture(
                    sid=f"wh-{i}",
                    home=wh_h,
                    away=wh_a,
                    league="WEAK_HFA",
                    season="24",
                    kickoff=T + D * i,
                ),
                goals=(0, 3),
                released=T + D * (i + 1),
            )
        )
    # One fluke away win in NEW_CUP should be heavily pooled toward the global prior.
    rows.append(
        Completed(
            game=Fixture(
                sid="cup-0",
                home=Club(team="CH", division="NEW_CUP"),
                away=Club(team="CA", division="NEW_CUP"),
                league="NEW_CUP",
                season="24",
                kickoff=T + 15 * D,
            ),
            goals=(0, 4),
            released=T + 16 * D,
        )
    )
    model = fit(rows, envs, T + 30 * D)
    hfa_strong = model.central.hfa("STRONG_HFA", envs)
    hfa_weak = model.central.hfa("WEAK_HFA", envs)
    hfa_cup = model.central.hfa("NEW_CUP", envs)
    global_hfa = model.central.global_hfa

    # Per-competition HFA diverges based on competition history.
    assert hfa_strong > global_hfa > hfa_weak
    # Low-sample cup is heavily shrunk toward global neutral HFA prior.
    assert hfa_weak < hfa_cup < hfa_strong
    assert abs(hfa_cup - global_hfa) < abs(hfa_weak - global_hfa)

    # Zero-sample unseen league returns global prior, not static +0.15.
    envs_zero = {**envs, "ZERO_CUP": Environment(tempo=1.30, drift=0.01)}
    rows_strong_only = [r for r in rows if r.game.league == "STRONG_HFA"]
    model_strong = fit(rows_strong_only, envs_zero, T + 30 * D)
    assert model_strong.central.hfa("ZERO_CUP", envs_zero) == pytest.approx(
        model_strong.central.global_hfa
    )
    assert model_strong.central.global_hfa > 0.15

    # Seasonal decay shrinks STRONG_HFA toward global prior in the next season.
    next_season_game = Fixture(
        sid="sh-next",
        home=Club(team="NewSH1", division="STRONG_HFA"),
        away=Club(team="NewSH2", division="STRONG_HFA"),
        league="STRONG_HFA",
        season="25",
        kickoff=T + 60 * D,
    )
    next_pred = model_strong.predict(next_season_game)
    same_season_pred = model_strong.predict(
        next_season_game.model_copy(update={"sid": "sh-same", "season": "24"})
    )
    assert next_pred.home < same_season_pred.home
    # Summer window variance jump preserved for returning clubs across season roll.
    returning_next = Fixture(
        sid="sh-ret-next",
        home=Club(team="SH0", division="STRONG_HFA"),
        away=Club(team="SH1", division="STRONG_HFA"),
        league="STRONG_HFA",
        season="25",
        kickoff=T + 60 * D,
    )
    assert (
        model_strong.predict(returning_next).variance
        > model_strong.predict(
            returning_next.model_copy(update={"sid": "sh-ret-same", "season": "24"})
        ).variance
    )
