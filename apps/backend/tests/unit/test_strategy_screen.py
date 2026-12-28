"""Ex-Q8. Keep moving probabilities, cash receipts and eligibility distinct."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from goalx_backend.evaluation.block_power import infer
from goalx_backend.evaluation.discovery import Anchor, Contract, Tape, screen
from goalx_backend.evaluation.exposure import Exposure

D = date(2026, 10, 18)
T = datetime(2026, 10, 18, 11, tzinfo=UTC)
C = Contract("42", "v", "had", "h", None, "P", "shin", "kickoff")
X = Exposure(D, ("42",), "jc:18", 2)


def test_same_line_move_is_not_clv_and_missing_is_not_zero():
    start = Anchor(C, T, 0.4)
    end = Anchor(C, T + timedelta(minutes=30), 0.42)
    tape = Tape(
        X,
        start,
        end,
        T + timedelta(minutes=31),
        2.0,
        (("177", 0.02), ("545", 0.04)),
        True,
        0.35,
        True,
    )
    one = screen([tape])
    assert one["movement"]["estimate"] == pytest.approx(0.02)
    assert one["clv"]["estimate"] == pytest.approx(-0.08)
    assert one["loss_delta"] > 0
    assert one["provenance"] == {"multi_sharp": 1}
    assert one["decision"] == "insufficient_power"
    for alias in ("srct:1x2:177", "pinnacle", "unknown"):
        proxy = replace(tape, changes=(("177", 0.02), (alias, 0.02)))
        assert proxy.provenance() == "isolated"
    moved = replace(end, contract=replace(C, market="hhad", line=-1))
    for bad in (
        moved,
        replace(end, stamp=T - timedelta(minutes=1)),
        replace(end, stamp=T + timedelta(hours=1)),
        None,
    ):
        more = screen(
            [
                tape,
                replace(
                    tape,
                    start=replace(start, stamp=T - timedelta(minutes=1)),
                    close=bad,
                    changes=(("P", 0.02), ("P", 0.02)),
                ),
            ]
        )
        assert more["missing"] == 1
        assert more["movement"]["estimate"] == pytest.approx(0.02)
        assert more["clv_bounds"] == pytest.approx((-0.29, 0.21))
        assert more["provenance"]["isolated"] == 1
    assert screen([])["decision"] == "unavailable"


def test_connected_week_bootstrap_does_not_count_calendar_or_duplicates_as_power():
    rows = [Exposure(D + timedelta(weeks=i), (str(i),), str(i), 2) for i in range(80)]
    net = [-2.0, 3.0] * 40
    report = infer(rows, net, empty_weeks=3)
    assert report["estimate"] == 0.25
    assert report["clusters"] == 80
    assert report["interval"][0] < 0.25 < report["interval"][1]
    assert 0 < report["power"] < 0.8
    assert report["mde"] > 0.03
    assert 0 < report["size"] < 0.09
    one = infer([replace(r, campaign="bonus") for r in rows], net)
    assert one["clusters"] == 1
    assert one["interval"] is None
    assert infer([], [])["estimate"] is None
    with pytest.raises(ValueError):
        infer(rows, net[:-1])


def test_grouped_complete_taxes_cross_dates_and_transition_annotations():
    from goalx_backend.evaluation.cash_replay import Receipt, cashflow

    a = Receipt("a", X, D, 6000.0, 0.2, "r1")
    b = Receipt("b", X, D, 5500.0, 0.3, "r1")
    together = cashflow([a, b], [D])
    assert together["tax"] == 2300
    assert together["net"] == 9195.5
    assert together["without_best_period"] == 0
    assert together["tax_periods"][0]["after_tax"] == 9200
    assert cashflow([replace(a, prize=10000.0)], [D])["tax"] == 0
    assert cashflow([replace(a, prize=10010.0)], [D])["tax"] == 2002
    assert (
        cashflow([a, replace(b, exposure=replace(X, tax_group="jc:19"))], [D])["tax"]
        == 0
    )
    void = replace(b, prize=0.0, refund=True)
    assert cashflow([void], [D])["net"] == -0.3
    assert cashflow([void], [D])["inference"]["estimate"] is None
    with pytest.raises(ValueError, match="duplicate"):
        cashflow([a, replace(a, revision="correction")], [D])
    old = date(2024, 8, 30)
    early = replace(a, exposure=replace(X, day=old))
    assert cashflow([early], [old])["regimes"] == {"counterfactual": 1}
    bridge = replace(early, valid_unpaid_at_transition=True)
    assert cashflow([bridge], [old])["regimes"] == {"transition": 1}
    blank = cashflow([], [D, D + timedelta(days=10)])
    assert blank["scheduled_days"] == 2
    assert blank["net"] == 0
    assert blank["inference"]["estimate"] is None


def test_public_share_is_not_the_draw_and_bonus_is_diluted():
    from goalx_backend.evaluation.pool_award import Draw, Offer, Tier

    bid = Offer(
        "ttt14",
        "301",
        "ann-9",
        T - timedelta(hours=1),
        T,
        tuple(str(i) for i in range(14)),
        0.10,
        0.005,
        10000,
        1500,
    )
    chosen = bid.select(units=2)
    assert chosen is not None
    base = Tier(3000, 8, 2, 5000000, roll_in=1000)
    bonus = Tier(1000, 3, 2, 10000)
    actual = Draw("ttt14", "301", "ann-9", "draw2", D, 12000, (base, bonus))
    got = actual.pay(chosen)
    assert got.prize == 1200
    assert (
        replace(actual, sales=22000, tiers=(replace(base, others=18), bonus))
        .pay(chosen)
        .prize
        == 800
    )
    assert bid.select(units=2) == chosen
    assert replace(actual, status="cancelled", tiers=()).pay(chosen).refund
    with pytest.raises(ValueError, match="pending"):
        replace(actual, status="deferred").pay(chosen)
    with pytest.raises(ValueError, match="version"):
        replace(actual, campaign="wrong").pay(chosen)
    assert replace(base, others=0, our=0).carry == 4000
    assert replace(bid, available=T + timedelta(seconds=1)).select(units=2) is None


def test_development_gate_runs_before_data_and_cluster_before_nomination():
    from goalx_backend.data.research_ledger import Access
    from goalx_backend.evaluation.funnel import Stage, develop

    seen = []

    def read():
        seen.append("opened")
        return []

    def results():
        pytest.fail("no closing evidence")

    one = Stage("move", "v", ("day:x",), "a", "spec", "strict_change_5m")
    evidence = Access(
        frozenset({"day:x"}),
        frozenset({"day:y"}),
        {"E": 5},
        frozenset({"v", "spec"}),
        grants=frozenset(
            {
                ("trial", one.trial, "E", one.design),
                ("scope", one.trial, "E", one.binding.origin),
            }
        ),
    )
    with pytest.raises(PermissionError):
        develop(evidence, replace(one, population=("day:y",)), read, results)
    assert not seen
    summary = develop(evidence, one, read, results)
    assert summary["status"] == "unavailable"
    assert not summary["nominate"]
    assert seen == ["opened"]


def test_capped_pool_groups_conflicting_tax_interpretations_and_calendar():
    from goalx_backend.evaluation.cash_replay import Receipt, cashflow

    a = Receipt("a", replace(X, tax_group="pick9:123", stake=10), D, 6000, 0, "a")
    b = Receipt("b", replace(X, tax_group="ttt14:123", stake=10), D, 5500, 0, "a")
    data = cashflow([a, b], [D])
    assert data["pool_grouping"] == "combined"
    assert data["tax"] == 2300
    assert data["pool_alternatives"]["separate"]["tax"] == 0
    with pytest.raises(ValueError, match="pool limit"):
        cashflow([a, replace(b, exposure=replace(b.exposure, stake=12))], [D])
    loss = Receipt(
        "c", replace(X, day=D + timedelta(days=370)), D + timedelta(days=373), 0, 2, "a"
    )
    history = cashflow([a, loss], [D, loss.exposure.day])
    assert history["loss_years"] == [2027]
    assert history["max_drawdown"] == 4
    assert list(history["rolling_12m"].values())[-1] == -4


def test_same_day_baseline_and_approval_gate(tmp_path):
    from goalx_backend.data.research_ledger import Entry, ledger
    from goalx_backend.evaluation.cash_replay import Receipt
    from goalx_backend.evaluation.funnel import Replay, Stage, develop

    a = Receipt("a", X, D, 10.0, 0.0, "r")
    with pytest.raises(ValueError, match="budget"):
        Replay((D,), (a,), ()).reports()
    first = Stage(
        "pool",
        "v",
        (f"day:{D}", "fixture:42", f"opportunity:{D}:42"),
        "a",
        "spec",
        "strict_change_5m",
    )
    path = tmp_path / "scope.sqlite"
    with ledger(path, create=True) as journal:
        journal.append(
            [
                Entry("manifest", "v", "E", (), "v"),
                Entry("manifest", "design", "E", (), "spec"),
                Entry("touch", "a", "E", first.population, "v"),
                Entry("trial", first.trial, "E", (), "spec"),
                first.binding,
                Entry(
                    "approval", "payment:" + first.binding.origin, "pool", (), "signed"
                ),
            ]
        )
    with ledger(path, readonly=True) as journal:
        evidence = journal.access()
    other = D + timedelta(days=1)
    joined = replace(
        first,
        population=(
            *first.population,
            f"day:{other}",
            "fixture:43",
            f"opportunity:{other}:43",
        ),
    )
    with pytest.raises(PermissionError, match="exposure"):
        joined.check([replace(X, day=other)])

    def denied():
        pytest.fail("payment evidence not approved")

    assert develop(evidence, first, denied, denied)["status"] == "payment_study_only"
    with pytest.raises(PermissionError, match="payment approval"):
        develop(evidence, replace(first, equivalence_approval="v"), denied, denied)
    second = replace(first, equivalence_approval="signed")
    with pytest.raises(PermissionError, match="changed population"):
        develop(evidence, replace(second, policy="confirmed_menu_5m"), denied, denied)
    with pytest.raises(PermissionError, match="calendar"):
        develop(
            evidence,
            second,
            denied,
            lambda: Replay((D + timedelta(days=1),), (a,), (a,)),
        )
    mismatch = replace(a, exposure=replace(X, events=("5",)))
    with pytest.raises(PermissionError, match="exposure"):
        develop(evidence, second, denied, lambda: Replay((D,), (mismatch,), (a,)))
    result = develop(evidence, second, denied, lambda: Replay((D,), (a,), (a,)))
    assert result["status"] == "insufficient_power"
    assert not result["nominate"]


def test_regular_menu_cannot_sign_equivalent_payment_study():
    from goalx_backend.data.research_ledger import Access
    from goalx_backend.evaluation.funnel import Stage, develop

    a = Access(frozenset({"day:x"}), frozenset(), {"E": 1}, frozenset({"menu"}))
    seen = []

    def read():
        seen.append(True)
        raise AssertionError("applicant has no approval")

    with pytest.raises(PermissionError):
        develop(
            a,
            Stage(
                "pool",
                "menu",
                ("day:x",),
                "a",
                "menu",
                "strict_change_5m",
                equivalence_approval="menu",
            ),
            read,
            read,
        )
    assert not seen
