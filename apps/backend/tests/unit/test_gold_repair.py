"""批 3 差分纯函数面：行差分归类 + 滚动特征前后传播。"""

from __future__ import annotations

from typing import Any

import pytest

from goalx_backend.data.gold_repair import _classify, _rolling_diff, _row_diff


def _row(sid: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "sid": sid,
        "league": "英超",
        "kickoff": "2024-10-01 20:00:00",
        "home": "甲",
        "away": "乙",
        "home_goals": 1,
        "away_goals": 0,
        "xg_home": 1.2,
        "xg_away": 0.8,
        "xg_source": "understat",
        "fd_shots_home": 12,
        "fd_shots_away": 8,
        "fd_sot_home": 5,
        "fd_sot_away": 3,
        "elo_home_pre": 1500.0,
        "elo_away_pre": 1450.0,
        "admin_excluded": False,
        "version": "x",
    }
    base.update(over)
    return base


def test_row_diff_and_classify() -> None:
    before = _row("s1")
    after = _row("s1", xg_home=2.0)
    diffs = _row_diff(before, after)
    assert set(diffs) == {"xg_home"}
    assert diffs["xg_home"] == {"before": 1.2, "after": 2.0}
    assert _classify(diffs) == "xg_changed"
    assert _classify(_row_diff(_row("s1"), _row("s1", xg_source=None))) == "xg_dropped"
    flip = _row_diff(_row("s1"), _row("s1", admin_excluded=True))
    assert _classify(flip) == "admin_flag_flip"
    fd = _row_diff(_row("s1"), _row("s1", fd_shots_home=21, psc_home=2.5))
    assert _classify(fd) == "fd_stats_changed"
    # 版本戳不进差分
    assert _row_diff(_row("s1"), _row("s1", version="y")) == {}


def test_rolling_diff_propagates_xg_change() -> None:
    """xG 修正沿滚动窗传播：两队反复对垒，赛前窗满 3 样本后的场看到差。"""
    rows_before = [_row(f"s{i}", kickoff=f"2024-10-0{i} 20:00:00") for i in range(1, 6)]
    # s1 的 xG 修正（错场修正形态）：understat 双侧换值
    rows_after = [
        _row("s1", kickoff="2024-10-01 20:00:00", xg_home=2.4, xg_away=0.2),
        *rows_before[1:],
    ]
    diff = _rolling_diff(rows_before, rows_after)
    # 滚动窗最少 3 样本（MIN_XG_SAMPLES）且双侧窗须同时有值（_diff 语义）：
    # 甲/乙同阵对垒，s4/s5 的赛前窗含 s1 赛后值 → 两场看到差；s1 自身
    # 特征在其赛前（窗空）不变，s2/s3 窗不满两侧皆 None 也不变
    assert diff["sids_changed"] == 2
    assert set(diff["changed_by_sid"]) == {"s4", "s5"}
    delta = diff["changed_by_sid"]["s4"]["xg_for_diff"]
    assert delta["before"] == pytest.approx(1.2 - 0.8)
    assert delta["after"] == pytest.approx(
        (2.4 + 1.2 + 1.2) / 3 - (0.2 + 0.8 + 0.8) / 3
    )


def test_trim_for_repo_does_not_mutate_input() -> None:
    """correctness F3 回归：裁剪视图不得改穿调用方 report（共享嵌套账体）。"""
    from goalx_backend.data.gold_repair import trim_for_repo

    ledger_dropped = [{"match_id": str(i)} for i in range(150)]
    report = {
        "understat_ledger": {"rows": 150, "paired": {}, "dropped": ledger_dropped},
        "changed_by_sid": {},
    }
    trimmed = trim_for_repo(report)
    assert len(trimmed["understat_ledger"]["dropped"]) == 100
    assert trimmed["understat_ledger"]["dropped_total"] == 150
    assert len(report["understat_ledger"]["dropped"]) == 150  # 原件不动
