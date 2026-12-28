"""An interrupted or concurrent reveal is still a reveal."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from goalx_backend.data.research_ledger import Entry, Status, ledger
from goalx_backend.evaluation.confirmation import (
    Inputs,
    Protocol,
    freeze,
    report,
    run_once,
)
from goalx_backend.evaluation.funnel import Replay, verdict

D = date(2023, 1, 1)
H = "1" * 64
INPUT = Inputs(
    strategy="weekly",
    policy="strict_change_5m",
    commit="2" * 40,
    environment=H,
    model=H,
    manifest=H,
    inputs=H,
    generation="v1",
)
DAYS = tuple(D + timedelta(weeks=n) for n in range(60))
SCOPE = (
    tuple("day:" + d.isoformat() for d in DAYS)
    + tuple(f"fixture:{n}" for n in range(60))
    + tuple(f"opportunity:{day}:{n}" for n, day in enumerate(DAYS))
)


def protocol():
    return Protocol(
        inputs=INPUT,
        reservation="independent",
        days=DAYS,
        keys=SCOPE,
        min_tickets=40,
        min_clusters=30,
        expected_tickets=45,
        expected_clusters=35,
        preflight_power=0.85,
        false_alarm=0.025,
        policy_tested=INPUT.policy,
        annual_target=20000,
        bankroll=200,
        benchmark="equal daily",
        settlement="v1",
        anomaly="stop",
        forward_start=date(2027, 1, 1),
        forward_end=date(2027, 4, 1),
        forward_limit=10,
        forward_exit="drift",
        evidence=H,
    )


def prepare(p: Path, plan: Protocol, *, signed=True):
    with ledger(p, create=True) as store:
        store.append(
            [
                Entry("coverage", "all", "all", plan.keys, H),
                Entry("manifest", "v1", "all", (), H),
            ]
        )
        store.reserve(plan.reservation, plan.keys, history_receipt="all")
        if signed:
            store.append(
                [
                    Entry("approval", role + ":" + plan.digest, role, (), H)
                    for role in ("G1", "G2", "G3", "development", "power")
                ]
            )


def test_fail_closed_before_first_read_and_recover_only_unchanged_plan(tmp_path):
    p = tmp_path / "claims.sqlite"
    plan = protocol()
    prepare(p, plan)
    replay = Replay(DAYS, (), ())
    freeze(p, plan)
    with pytest.raises(PermissionError):
        run_once(p, plan, INPUT.model_copy(update={"commit": "0" * 40}), lambda: replay)
    with pytest.raises(PermissionError):
        run_once(
            p, plan.model_copy(update={"benchmark": "other"}), INPUT, lambda: replay
        )
    assert report(p) is None
    got = run_once(p, plan, INPUT, lambda: replay)
    assert got["status"] == "insufficient_power"
    assert got == report(p)
    with pytest.raises(PermissionError):
        run_once(p, plan, INPUT, lambda: replay)
    with ledger(p, readonly=True) as journal:
        assert journal.access().status(SCOPE[0]) == Status.CONTAMINATED


def test_preflight_human_review_and_post_freeze_alias_leak(tmp_path):
    p = tmp_path / "claims.sqlite"
    plan = protocol()
    prepare(p, plan, signed=False)
    with pytest.raises(PermissionError, match="approval"):
        freeze(p, plan)
    for changes in (
        {"preflight_power": 0.2},
        {"min_clusters": 1},
        {"policy_tested": "other"},
        {"expected_tickets": 5},
    ):
        with pytest.raises(ValidationError):
            Protocol.model_validate({**plan.model_dump(), **changes})
    p = tmp_path / "leak.sqlite"
    prepare(p, plan)
    freeze(p, plan)
    with ledger(p) as store:
        store.append(
            [
                Entry("alias", "m", "all", ("fixture:59", "jc:5"), H),
                Entry("touch", "dev", "all", ("jc:5",), H),
            ]
        )
    with pytest.raises(PermissionError, match="contaminated"):
        run_once(p, plan, INPUT, lambda: pytest.fail("opened"))


def test_read_crash_and_parallel_processes_have_no_retry(tmp_path):
    plan = protocol()
    p = tmp_path / "claims.sqlite"
    prepare(p, plan)
    freeze(p, plan)
    calls = []

    def read():
        calls.append(1)
        raise RuntimeError("sensitive post-read error")

    def try_reveal():
        try:
            run_once(p, plan, INPUT, read)
        except PermissionError:
            return "denied"
        except RuntimeError:
            return "crashed"

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(try_reveal) for _ in range(2)]
    assert sorted(t.result() for t in tasks) == ["crashed", "denied"]
    assert calls == [1]
    assert try_reveal() == "denied"
    output = report(p)
    assert output
    assert output["status"] == "aborted"
    assert "sensitive" not in str(output)


def test_wrong_day_fails_permanently(tmp_path):
    plan = protocol()
    p = tmp_path / "claims.sqlite"
    prepare(p, plan)
    freeze(p, plan)
    with pytest.raises(ValueError, match="calendar"):
        run_once(p, plan, INPUT, lambda: Replay(DAYS[:-1], (), ()))
    with pytest.raises(PermissionError):
        run_once(p, plan, INPUT, lambda: Replay(DAYS, (), ()))


@pytest.mark.parametrize(
    ("ci", "annual", "status"),
    [
        ((-100, 400), 21000, "inconclusive"),
        ((-400, -10), 21000, "falsified"),
        ((1, 100), 12000, "below_target_positive"),
        ((1, 100), 21000, "promote_to_paper_forward"),
    ],
)
def test_verdict(ci, annual, status):
    data = {
        "inference": {
            "cash_interval": ci,
            "interval": (0.01, 0.02),
            "size": 0.023,
            "power": 0.81,
        },
        "without_best_period": 10,
        "net": 200,
        "rolling_12m": {"2026-01-01": annual},
    }
    assert verdict(data, {"net": 20}, target=20000) == status
    assert verdict(data, {"net": 20}, target=80000) != "promote_to_paper_forward"


def test_complete_60_week_report_cannot_be_read_as_an_execution_receipt(tmp_path):
    from goalx_backend.evaluation.cash_replay import Receipt
    from goalx_backend.evaluation.exposure import Exposure

    p = tmp_path / "claims.sqlite"
    plan = protocol()
    prepare(p, plan)
    freeze(p, plan)
    rows = tuple(
        Receipt(
            str(n),
            Exposure(day, (str(n),), f"jc:{day}", 2.0),
            day,
            4.0 if n % 3 else 0.0,
            0.0,
            "v1",
        )
        for n, day in enumerate(DAYS)
    )
    control = tuple(Receipt(r.order, r.exposure, r.paid, 0.0, 0.0, "v1") for r in rows)
    obj = run_once(p, plan, INPUT, lambda: Replay(DAYS, rows, control))
    assert obj["status"] == "insufficient_power"
    assert obj["budget"] == 0
    assert obj["candidate"]["inference"]["clusters"] == 60
    assert obj["candidate"]["acceptance_capacity"] is None
    assert obj["candidate"]["net"] == 40
    assert len(obj["candidate"]["tax_periods"]) == 60
    assert obj == report(p)


def test_separate_losses_are_not_released_capital_or_extra_decisions(tmp_path):
    from dataclasses import replace

    from goalx_backend.evaluation.cash_replay import Receipt, cashflow
    from goalx_backend.evaluation.exposure import Exposure

    first = Receipt("a", Exposure(DAYS[0], ("0",), "jc:x", 2), DAYS[0], 0, 0.3, "v")
    second = Receipt("b", Exposure(DAYS[1], ("1",), "jc:y", 2), DAYS[1], 0, 0.1, "v")
    p = tmp_path / "claims.sqlite"
    plan = protocol().model_copy(update={"bankroll": 4.0})
    prepare(p, plan)
    freeze(p, plan)
    rows = (first, second)
    with pytest.raises(ValueError, match="capital limit"):
        run_once(p, plan, INPUT, lambda: Replay(DAYS, rows, rows))
    assert cashflow(rows, DAYS)["required_capital"] == pytest.approx(4.4)
    split = cashflow([first, replace(first, order="c")], DAYS)
    assert split["exposure"]["tickets"] == 2
    assert split["decisions"] == 1


@pytest.mark.parametrize("count", [0, 1, 34])
def test_insufficient_fixture_capacity_cannot_consume_confirmation(tmp_path, count):
    p = tmp_path / "preflight.sqlite"
    good = protocol()
    keys = SCOPE[: len(DAYS)] + tuple(f"fixture:{i}" for i in range(count))
    if count:
        keys += tuple(f"opportunity:{day}:{n % count}" for n, day in enumerate(DAYS))
    plan = good.model_copy(update={"keys": keys})
    prepare(p, plan)
    with pytest.raises(ValidationError, match="independent exposure"):
        freeze(p, plan)
    with ledger(p, readonly=True) as journal:
        assert journal.record("freeze", "quant-credibility-20261227") is None
        assert journal.access().status(keys[0]) == Status.RESERVED


def test_early_fixtures_do_not_fabricate_later_coverage():
    # 60 games and 60 weeks. All but one game appear only in the first week.
    keys = (
        SCOPE[: 2 * len(DAYS)]
        + tuple(f"opportunity:{DAYS[0]}:{i}" for i in range(len(DAYS)))
        + tuple(f"opportunity:{day}:0" for day in DAYS[1:])
    )
    with pytest.raises(ValidationError, match="independent exposure"):
        Protocol.model_validate({**protocol().model_dump(), "keys": keys})


def test_approved_days_and_fixtures_cannot_be_crossed(tmp_path):
    from goalx_backend.evaluation.cash_replay import Receipt
    from goalx_backend.evaluation.exposure import Exposure

    p = tmp_path / "cross.sqlite"
    good = protocol()
    prepare(p, good)
    freeze(p, good)
    wrong = Receipt("b", Exposure(DAYS[0], ("1",), "jc:x", 2), DAYS[0], 1, 0, "v")
    with pytest.raises(ValueError, match="unregistered event"):
        run_once(p, good, INPUT, lambda: Replay(DAYS, (wrong,), (wrong,)))
