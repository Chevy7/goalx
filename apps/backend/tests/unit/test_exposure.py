"""Ex-Q10, no outcomes. Compare the optimizer to exhaustive small searches."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from itertools import combinations

import pytest

from goalx_backend.evaluation import exposure as ex
from goalx_backend.evaluation import menu_capacity as mc


def _brute(edges):
    return max(
        k
        for k in range(1 + len(edges))
        for subset in combinations(edges, k)
        if len({v for pair in subset for v in pair}) == 2 * k
    )


def test_general_matching_and_duplicate_quotes():
    graph = list(combinations("abcd", 2))
    for length in range(len(graph) + 1):
        for subset in combinations(graph, length):
            assert ex.disjoint(subset) == _brute(subset)
    assert ex.disjoint([("a", "b"), ("b", "a"), ("a", "c"), ("b", "d")]) == 2
    with pytest.raises(ValueError, match="fixture"):
        ex.disjoint([("a", "a")])
    assert ex.effective([3, 3, 5, 3, 3]) == pytest.approx(4.74, abs=0.005)
    assert ex.effective([1, 3, 5, 3, 3]) == pytest.approx(4.25, abs=0.005)
    assert ex.effective([9, 0, 0]) == 1
    assert ex.effective([0, 0]) is None
    with pytest.raises(ValueError, match="invalid"):
        ex.effective([-1])


def test_dependencies_cross_calendar_weeks():
    first = ex.Exposure(date(2026, 11, 1), ("a", "b"), "group", 2)
    second = ex.Exposure(date(2026, 11, 3), ("c",), "group", 4)
    third = ex.Exposure(date(2026, 11, 10), ("d", "a"), "other", 6, "bonus")
    fourth = ex.Exposure(date(2026, 11, 17), ("x",), "new", 2, "bonus")
    tickets = [first, second, third, fourth]
    weeks = [x.week for x in tickets]
    assert ex.clusters(tickets) == [[0, 1, 2, 3]]
    assert ex.exposure_summary(tickets, weeks)["largest_stake_fraction"] == 1.0
    assert ex.exposure_summary([], weeks)["ticket_weighted_weeks"] is None
    assert ex.exposure_summary([], weeks)["clusters"] == 0
    with pytest.raises(ValueError, match="denominator"):
        ex.exposure_summary(tickets, [weeks[0]])
    with pytest.raises(ValueError, match="incomplete"):
        replace(third, events=("x", "x"))
    with pytest.raises(ValueError, match="block size"):
        ex.clusters(tickets, weeks_per_block=0)


def test_exact_power_grouped_ties_and_mde():
    p = ex.exact_power([Decimal("4")] * 5)
    assert p.size == pytest.approx(0.5**5)
    assert p.power == pytest.approx(0.515**5)
    assert p.critical_cents == 2000
    assert p.minimum_edge == pytest.approx(2 * 0.8**0.2 - 1)
    assert ex.exact_power([Decimal("4")]).critical_cents is None
    assert ex.design_size(1, 0.03) == 6870
    with pytest.raises(ValueError, match="infeasible"):
        ex.exact_power([Decimal("2.01")])
    with pytest.raises(ValueError, match="cents"):
        ex.exact_power([Decimal("2.121")])
    with pytest.raises(ValueError, match="invalid"):
        ex.exact_power([])
    with pytest.raises(ValueError, match="invalid"):
        ex.design_size(1, 0)


def test_daily_selection_cannot_read_the_next_price():
    r = {
        "day": "2026-11-01",
        "week": "2026-W44",
        "a": "1",
        "b": "2",
        "code_a": "a",
        "code_b": "b",
        "pick_a": "h",
        "pick_b": "a",
        "sp_a": "1.25",
        "sp_b": "1.60",
        "sp": "2.00",
        "observation": "page",
        "age": "3600",
        "lag": "30",
        "aligned": "True",
        "pinnacle": "False",
        "base_prize": "4.00",
        "post": "off",
        "plus5": "unknown",
        "bracket": "unseen",
    }
    a = mc.Offer.from_row(r)
    b = mc.Offer.from_row(
        {**r, "b": "3", "code_b": "c", "pinnacle": "True", "post": "same"}
    )
    assert a == mc.Offer.from_row({**r, "post": "same", "bracket": "stable5"})
    assert mc.daily([b, a]) == [a]
    assert mc.daily([x for x in (a, b) if x.proxy]) == [b]
    assert mc.capacity([a, b], [a.week])["disjoint"] == 1
    for change in ({"age": "-1"}, {"b": "1"}, {"aligned": ""}, {"base_prize": "4.01"}):
        with pytest.raises(ValueError):
            mc.Offer.from_row({**r, **change})


def test_frozen_manifest_joint_gates_and_week_report(tmp_path):
    import csv

    from goalx_backend.data.research_ledger import Access
    from goalx_backend.evaluation.research_intake import digest

    pairs = [
        {
            "day": "2026-11-01",
            "week": "2026-W44",
            "a": "1",
            "b": "2",
            "code_a": "a",
            "code_b": "b",
            "pick_a": "h",
            "pick_b": "a",
            "sp_a": "1.25",
            "sp_b": "1.60",
            "sp": "2.00",
            "observation": "page",
            "age": "3600",
            "lag": "30",
            "aligned": "True",
            "pinnacle": "True",
            "base_prize": "4.00",
            "post": "same",
            "plus5": "unknown",
            "bracket": "short_only",
            "one_menu": "True",
            "one_external": "True",
            "before": "False",
            "manual": "True",
            "mixed": "True",
        }
    ]
    calendar = [{"编号日": "2026-11-01", "周": "2026-W44", "首要说明": "有双腿外盘"}]
    roster = [{"mid": f"{i}", "fid": f"{i}", "day": "2026-11-01"} for i in (1, 2)]
    for name, rows in {
        "days": calendar,
        "fixtures": roster,
        "pairs": pairs,
        "weeks": [{"周": "2026-W44"}],
        "sources": [{"id": "page"}],
    }.items():
        with (tmp_path / (name + ".csv")).open("w") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    (tmp_path / "report.md").write_text("development only")
    manifest = tmp_path / "SHA256SUMS"
    manifest.write_text("".join(f"{digest(p)}  {p.name}\n" for p in tmp_path.iterdir()))
    access = Access(
        frozenset({"day:2026-11-01", "jc:1", "jc:2", "fixture:1", "fixture:2"}),
        frozenset(),
        {},
        frozenset({digest(manifest)}),
    )
    report = mc.audit(tmp_path, access)
    assert report["days"] == 1
    assert report["eligible_for_confirmation"] is False
    with pytest.raises(PermissionError):
        mc.audit(tmp_path, replace(access, reserved=frozenset({"jc:1"})))
    with pytest.raises(PermissionError):
        mc.audit(tmp_path, replace(access, origins=frozenset()))
    (tmp_path / "pairs.csv").write_text("corrupt")
    with pytest.raises(ValueError, match="unverified"):
        mc.audit(tmp_path, access)
