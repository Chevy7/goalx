"""A comparison is an exact join, conditional diagnostics and a prospective fallback."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import (
    Design,
    Key,
    Outcome,
    Phase,
    Trial,
    assessment,
    paired,
)
from goalx_backend.modelling.market_panel import (
    Book,
    MarketBoard,
    consensus,
    devig,
    train,
)

T = datetime(2026, 1, 1, tzinfo=UTC)
BASE = (0.48, 0.3, 0.22)


def key(i: int) -> Key:
    return Key(
        str(i),
        "fixture-v1",
        T + timedelta(days=i),
        "had",
        None,
        "shin",
        "q",
        EvidenceGrade.SOURCE,
    )


def test_exact_intersection_copy_and_all_opportunity():
    board = {key(i): Outcome(BASE, i % 3) for i in range(100)}
    sheet = assessment(
        board,
        {
            "M1": dict.fromkeys(board, BASE),
            "M3": dict.fromkeys(board, BASE),
            "M4": {key(i): BASE for i in range(12)},
        },
    )
    assert sheet["common"] == 12
    assert sheet["arms"]["M4"]["fallback_count"] == 88
    assert sheet["arms"]["M4"]["all"]["n"] == 100
    matched = sheet["comparisons"]["M4/M3"]
    assert matched["effective_deviation_rate"] == 0
    assert matched["incremental_edge"] == 0
    assert matched["n"] == 12
    mismatch = replace(key(2), quote="q-1")
    with pytest.raises(ValueError, match="opportun"):
        assessment(board, {"M1": {mismatch: BASE}})
    bad = paired(
        list(board), [BASE] * 100, [(0.5, 0.28, 0.22)] * 28 + [BASE] * 72, [1] * 100
    )
    assert bad["conditional_logloss"] > 0
    assert bad["effective_deviation_rate"] == pytest.approx(0.28)
    assert bad["decision"] == "fallback"


def test_stages_are_a_loader_boundary():
    access = Access(
        frozenset({"sid:0", "sid:1"}), frozenset({"sid:1"}), {}, frozenset({"v"})
    )
    plan = Design(tuple(T + timedelta(days=n) for n in range(7)))
    trial = Trial(key(0), T - timedelta(seconds=1), T + timedelta(days=1))
    assert plan.phase(trial.key.cut) == Phase.TRAIN
    plan.authorize([trial], access, "v", Phase.TRAIN, T + timedelta(days=2))
    for fail in [
        replace(trial, ready=T + timedelta(days=3)),
        replace(trial, key=key(1)),
        replace(trial, features_at=T + timedelta(seconds=1)),
    ]:
        with pytest.raises(PermissionError):
            plan.authorize([fail], access, "v", Phase.TRAIN, T + timedelta(days=2))
    with pytest.raises(PermissionError):
        plan.authorize([trial], access, "v", Phase.SEALED, T + timedelta(days=6))


def test_market_panel_fallbacks_and_deduplication():
    odds = (2.1, 3.4, 3.75)
    for name in ("multiplicative", "power", "shin", "oo_epc"):
        probs = devig(name, odds)
        assert sum(probs) == pytest.approx(1)
        assert min(probs) > 0
    with pytest.raises(ValueError):
        devig("oo_epc", (1.0, 1.2, 3.0))

    def quotes(n: int) -> tuple[Book, ...]:
        return (
            Book("pinnacle", odds, T),
            Book("177", odds, T),
            Book("8", (2.3, 3.1, 3.4), T),
            Book("PropLine", odds, T),
            *(Book(f"srct:1x2:{v + 600}", (2.3, 3.1, 3.4), T) for v in range(n)),
        )

    def board(n: int) -> MarketBoard:
        return MarketBoard("E0", "near", "had", T, quotes(n), "game")

    base = consensus(board(0))
    assert base is not None
    result = consensus(board(5))
    assert result is not None
    assert base.probs == pytest.approx(result.probs)
    assert len(result.weights) == 2
    assert "pinnacle" in result.weights
    assert result.weights["pinnacle"] >= 0.5
    model = train(
        [
            (replace(board(5), event_id=str(i)), i % 3, T + timedelta(days=1))
            for i in range(120)
        ],
        T + timedelta(days=2),
    )
    assert model is not None
    later = replace(board(5), cut=T + timedelta(days=3))
    assert consensus(later, model) is None  # the earlier quotes expired
    later = replace(later, books=tuple(replace(b, seen=later.cut) for b in later.books))
    assert consensus(later, model) is not None
    assert devig("fl_glm", odds, model) is not None
    assert devig("band", odds, model) is not None
    with pytest.raises(PermissionError):
        train([(board(0), 0, T + timedelta(days=4))], T + timedelta(days=3))


def test_synthetic_coverage_and_realized_frequency_are_distinct():
    import numpy as np

    from goalx_backend.evaluation.reliability import (
        Observation,
        Window,
        coverage,
        measure,
    )
    from goalx_backend.modelling.calibrated import MODEL, Bucket, Estimate

    rng = np.random.default_rng(120928)
    samples = [
        (Estimate(float(p), 0.02, 1.0), 0.5) for p in rng.normal(0.5, 0.02, 4000)
    ]
    observed = coverage(samples)
    assert 0.65 < observed["one_sigma"] < 0.72
    assert 0.91 < observed["lower"] < 0.96
    with pytest.raises(ValueError):
        coverage([(samples[0][0], 1.0)] * 500)
    group = Bucket.of("had", 2.4, "top", 2, ("had",))
    design = Design(
        tuple(T + timedelta(days=n) for n in (-365, -100, 0, 400, 500, 600, 700))
    )
    access = Access(
        frozenset("sid:" + str(i) for i in range(250)),
        frozenset(),
        {},
        frozenset({"v"}),
    )
    w = Window(
        design, access, "v", "oof-1", T + timedelta(days=400), T + timedelta(days=500)
    )
    rows = [
        Observation(
            Trial(key(i), key(i).cut, key(i).cut + timedelta(hours=5)),
            T - timedelta(days=1),
            group,
            "strict",
            MODEL,
            0.48 + 0.02 * (i % 2),
            i % 2 == 0,
            (0.01 * (i % 2), 0.01 * (i % 3), 0.01 * (i % 5), 0.02 * (i % 9)),
        )
        for i in range(245)
    ]
    assert measure(rows[:50], w).candidate is None
    fit = measure(rows, w)
    assert fit.candidate is not None
    assert fit.interval is not None
    assert not fit.candidate.applicable(group, "strict", T + timedelta(days=415))
    with pytest.raises(ValueError):
        measure([*rows, rows[0]], w)
    with pytest.raises(ValueError):
        measure([replace(rows[0], model="legacy")], w)


def test_future_versions_cannot_enter_the_quote_panel_or_change_an_earlier_pick():
    early = Book("177", (1.75, 3.2, 5.4), T)
    rejected = Book("pinnacle", (9.0, 5.0, 1.25), T + timedelta(seconds=1))
    board = MarketBoard("E0", "near", "had", T, (early,), "event")
    before = consensus(board)
    assert before is not None
    assert consensus(replace(board, books=(early, rejected))) == before
    assert consensus(replace(board, books=(early, replace(rejected, seen=T)))) is None
    assert train([(board, 1, T + timedelta(hours=2))], T + timedelta(hours=3)) is None
    with pytest.raises(ValueError):
        train([(board, 1, T + timedelta(hours=2))] * 2, T + timedelta(hours=3))
    with pytest.raises(ValueError):
        devig("fl_glm", early.odds)
    with pytest.raises(ValueError):
        replace(key(0), market="hhad")
    with pytest.raises(ValueError):
        Design((T, T))
    design = Design(tuple(T + timedelta(days=n) for n in range(7)))
    with pytest.raises(PermissionError):
        design.groups([key(0), replace(key(1), sid="0")])
    with pytest.raises(PermissionError):
        design.phase(T + timedelta(days=8))


def test_transitive_week_overlap_and_identical_instants():
    from datetime import timezone

    sunday = T + timedelta(days=3, hours=18)
    a = replace(key(0), cut=sunday)
    b = replace(key(1), cut=sunday.astimezone(timezone(timedelta(hours=8))))
    across = replace(key(0), cut=sunday + timedelta(days=9))
    other = replace(key(8), cut=across.cut)
    keys = [a, b, across, other]
    report = paired(keys, [BASE] * 4, [BASE] * 4, [0] * 4)
    assert report["overall"]["clusters"] == 1
    assert paired([a, b], [BASE] * 2, [BASE] * 2, [1, 2])["overall"]["clusters"] == 1
