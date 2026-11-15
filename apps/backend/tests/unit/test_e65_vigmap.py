"""E-65 有效抽水地图语义单测（feature-mining 票 32；冻结协议钉值）。

被测面=docs/plans/feature-mining-20261115/research/32-e65-vigmap/e65_common.py
的纯函数接缝——prereg-29 E-65 段冻结值与实现层备案（e65_common 头注）的
回归钉：复现门金值常量、名义 13% 基准、赔率带切点（半开边界归属）、
有效抽水公式（Σ 隐含−1）、年提取（北京墙钟）、分位统计、供给门槛与
描述表地板、isCancel 旗解析。外部 DB/语料不在单测面（真库金值=
复现门 01_gate.py 的工作面）。
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_DIR = _REPO / "docs/plans/feature-mining-20261115/research/32-e65-vigmap"
sys.path.insert(0, str(_DIR))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ec = _load("e65_common")


# —— 复现门金值钉值（改动即冻结面漂移，必须过人裁） ——


def test_gate_gold_values_pinned() -> None:
    assert ec.GOLD_BOOK_CLOSE_ROWS == 8_470_926
    assert ec.GOLD_INVALID_ODDS_ROWS == 64
    assert ec.GOLD_EQUAL_KICKOFF_PAIRS == 20_941
    assert ec.GOLD_COVERAGE_MIN == 0.987


def test_frozen_protocol_constants() -> None:
    assert ec.NOMINAL_VIG == 0.13
    assert ec.CONSENSUS_MIN_BOOKS == 5
    assert ec.SUPPLY_N_FLOOR == 200
    assert ec.ANALYSIS_DAY == "2026-11-15"
    assert ec.PLAYTYPES == ("had", "hhad", "ttg")
    assert ec.TTG_OUTCOMES == ("0", "1", "2", "3", "4", "5", "6", "7")
    assert len(ec.TOP8_BOOK_NAMES) == 8
    assert ec.BAND_EDGES == (1.50, 2.00, 2.50, 3.50, 5.00)
    assert ec.BAND_LABELS == (
        "fav≤1.50",
        "1.50-2.00",
        "2.00-2.50",
        "2.50-3.50",
        "3.50-5.00",
        ">5.00",
    )


# —— 有效抽水公式（Σ(JC 隐含)−1；prereg 字面） ——


def test_book_vig_known_triple() -> None:
    # 1.93/3.20/3.35：隐含和=1.129142…（JC had 典型账面）→ vig≈12.91%
    vig = ec.book_vig((1.93, 3.20, 3.35))
    implied = sum(1.0 / o for o in (1.93, 3.20, 3.35))
    assert vig == pytest.approx(implied - 1.0)
    assert vig == pytest.approx(0.129142, abs=1e-6)


def test_book_vig_ttg_eight_legs() -> None:
    # 八档全 4.0：隐含和=2.0 → vig=100%
    assert ec.book_vig((4.0,) * 8) == pytest.approx(1.0)
    # 平账面（隐含和恰 1）→ 0
    assert ec.book_vig((2.0, 4.0, 4.0)) == pytest.approx(0.0)
    # 低于公平的账面数学上可为负（恒等式钉值，不作判读）
    assert ec.book_vig((3.0, 3.0, 3.0)) == pytest.approx(0.0)


def test_book_vig_matches_nominal_band() -> None:
    # 名义 13% 量级锚：典型 JC had 账面 vig 落在 13% 附近（描述性参照）
    assert ec.book_vig((1.93, 3.20, 3.35)) - ec.NOMINAL_VIG == pytest.approx(
        -0.000858, abs=1e-6
    )


# —— 赔率带（热门腿价，(lo, hi] 半开；首带含 1.50） ——


def test_band_boundaries() -> None:
    assert ec.band_of(1.50) == "fav≤1.50"
    assert ec.band_of(1.49) == "fav≤1.50"
    assert ec.band_of(1.51) == "1.50-2.00"
    assert ec.band_of(2.00) == "1.50-2.00"
    assert ec.band_of(2.01) == "2.00-2.50"
    assert ec.band_of(2.50) == "2.00-2.50"
    assert ec.band_of(2.51) == "2.50-3.50"
    assert ec.band_of(3.50) == "2.50-3.50"
    assert ec.band_of(3.51) == "3.50-5.00"
    assert ec.band_of(5.00) == "3.50-5.00"
    assert ec.band_of(5.01) == ">5.00"
    assert ec.band_of(100.0) == ">5.00"


def test_favourite_odds_is_min_leg() -> None:
    assert ec.favourite_odds((3.4, 1.9, 3.8)) == 1.9
    assert ec.favourite_odds((4.1, 6.2, 3.9, 5.5, 7.0, 3.3, 9.0, 12.0)) == 3.3


# —— 年（北京 naive 墙钟 → 日历年） ——


def test_year_of_beijing_wall_clock() -> None:
    assert ec.year_of("2021-01-15 03:45:00") == 2021
    assert ec.year_of("2020-12-31 23:59:00") == 2020
    assert ec.year_of("2017-10-26 22:59:57") == 2017


# —— 分位统计（线性插值，numpy 默认式） ——


def test_quantile_linear_known_values() -> None:
    assert ec.quantile_linear([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    assert ec.quantile_linear([1.0, 2.0, 3.0, 4.0], 0.25) == pytest.approx(1.75)
    assert ec.quantile_linear([1.0, 2.0, 3.0, 4.0], 0.75) == pytest.approx(3.25)
    assert ec.quantile_linear([5.0], 0.5) == pytest.approx(5.0)
    assert ec.quantile_linear([0.1, 0.9], 0.5) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        ec.quantile_linear([], 0.5)


def test_cell_stats_known_vector() -> None:
    stats = ec.cell_stats([0.10, 0.12, 0.13, 0.15, 0.20])
    assert stats["n"] == 5
    assert stats["mean"] == pytest.approx(0.14)
    assert stats["median"] == pytest.approx(0.13)
    assert stats["p25"] == pytest.approx(0.12)
    assert stats["p75"] == pytest.approx(0.15)


def test_cell_stats_matches_numpy_percentile() -> None:
    vals = [0.08, 0.11, 0.129, 0.13, 0.135, 0.16, 0.22, 0.31]
    stats = ec.cell_stats(vals)
    import numpy as np

    arr = np.array(sorted(vals))
    assert stats["median"] == pytest.approx(float(np.percentile(arr, 50)))
    assert stats["p25"] == pytest.approx(float(np.percentile(arr, 25)))
    assert stats["p75"] == pytest.approx(float(np.percentile(arr, 75)))
    assert stats["mean"] == pytest.approx(float(arr.mean()))
    assert math.isclose(stats["mean"], sum(vals) / len(vals))


# —— 供给门槛与展示地板（机械，与 p 无关） ——


def test_consensus_gate_five_books() -> None:
    assert ec.meets_consensus_gate(0) is False
    assert ec.meets_consensus_gate(4) is False
    assert ec.meets_consensus_gate(5) is True
    assert ec.meets_consensus_gate(8) is True


def test_display_floor_200() -> None:
    assert ec.meets_display_floor(0) is False
    assert ec.meets_display_floor(199) is False
    assert ec.meets_display_floor(200) is True


# —— 桥 meta isCancel 旗（缺省 0；坏 JSON 容错） ——


def test_parse_cancel_flag() -> None:
    assert ec.parse_cancel('{"is_cancel": 1}') == 1
    assert ec.parse_cancel('{"method": "name_day"}') == 0
    assert ec.parse_cancel("") == 0
    assert ec.parse_cancel(None) == 0
    assert ec.parse_cancel("not-json") == 0


# —— 格键（玩法×赔率带×联赛×年；prereg 冻结轴序） ——


def test_cell_key_axis_order() -> None:
    assert ec.cell_key("had", "1.50-2.00", "英超", 2021) == (
        "had",
        "1.50-2.00",
        "英超",
        2021,
    )
