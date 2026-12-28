"""Only certified selections supply lower bounds to score matrix projections."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from goalx_backend.data.selection import CanonicalSelectionValuation, Selection
from goalx_backend.markets import CRS_SELECTIONS, GOALS_MARKETS, TTG_SELECTIONS
from goalx_backend.modelling.score_matrix import ScoreMatrix

__all__ = [
    "GOALS_MARKETS",
    "goals_probabilities",
    "goals_selection_grid",
    "goals_selection_rows",
]


def goals_selection_grid(market_code: str) -> tuple[str, ...]:
    """进球类玩法的官方选项网格（有序；ttg 八档 / crs 31 档）。"""
    if market_code == "ttg":
        return TTG_SELECTIONS
    if market_code == "crs":
        return CRS_SELECTIONS
    raise ValueError(f"非进球类玩法: {market_code}")


def goals_probabilities(matrix: ScoreMatrix, market_code: str) -> dict[str, float]:
    """比分矩阵 → 进球类玩法边际概率（ttg/crs 视图即时计算，不落库）。"""
    if market_code == "ttg":
        return matrix.ttg()
    if market_code == "crs":
        return matrix.crs()
    raise ValueError(f"非进球类玩法: {market_code}")


def goals_selection_rows(
    matrix: ScoreMatrix | None,
    market_code: str,
    odds: dict[str, float],
    *,
    valuations: Sequence[Selection] = (),
) -> list[dict[str, Any]]:
    """Overlay only price-matched certified selections on the diagnostic grid."""
    probs = goals_probabilities(matrix, market_code) if matrix else {}
    priced = {
        v.selection_code: v
        for v in valuations
        if isinstance(v, CanonicalSelectionValuation) and v.market_code == market_code
    }
    rows: list[dict[str, Any]] = []
    for code in goals_selection_grid(market_code):
        price = odds.get(code)
        v = priced.get(code)
        if v and v.quoted_odds != price:
            v = None
        p = v.p_hat if v else probs.get(code)
        rows.append(
            {
                "code": code,
                "odds": price,
                "probability": p,
                "p_lower": v.p_lower if v else None,
                "ev": p * price - 1
                if price is not None and price > 1 and p is not None
                else None,
                "ev_lower": v.ev_lower if v else None,
            }
        )
    return rows
