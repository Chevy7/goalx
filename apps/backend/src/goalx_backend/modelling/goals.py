"""
进球类玩法（ttg/crs）概率推导与保守下界 EV_lower（票 wb-04 / WC-02 / WC-04，ADR-0006）。

口径（与词典 model-prob / ev-lower 词条一致，转写不简化）：

- 概率来源：比分矩阵（canonical 10×10）推导的玩法边际视图——ttg 八档
  （0..7+，「7+」归并尾部）与 crs 31 档（28 精确比分 + 胜/平/负其他）。
  同一场比赛的 ttg 与 crs 出自同一矩阵，隐含概率必然一致（这正是
  ADR-0006 选矩阵为 canonical 的理由）；单市场独立建模会破坏一致性，
  不允许。
- EV 与保守下界 EV_lower：
  点估计 EV = 模型概率 × 竞彩价 − 1；
  保守下界 EV_lower = p_lower × 竞彩价 − 1，其中 p_lower 扣除多项式/泊松
  有效样本量 N_eff=300（随赛事流动性层级乘子缩放）标准误，使长尾低概率高赔项
  （如 CRS 4:2 @80.00，p=0.015 → p_lower≈0.008，EV_lower≈-36%）自然获得更宽的相对
  置信惩罚，屏蔽尾部噪声假阳性。
"""

from __future__ import annotations

import math
from typing import Any

from goalx_backend import odds_math as om
from goalx_backend.data.leagues import (
    COMPETITION_SIGMA_MULTIPLIER,
    CompetitionLiquidityTier,
)
from goalx_backend.markets import CRS_SELECTIONS, GOALS_MARKETS, TTG_SELECTIONS
from goalx_backend.modelling.score_matrix import ScoreMatrix

GOALS_EFFECTIVE_N: float = 300.0

__all__ = [
    "GOALS_EFFECTIVE_N",
    "GOALS_MARKETS",
    "conservative_goals_prob_lower",
    "goals_ev_lower",
    "goals_probabilities",
    "goals_selection_grid",
    "goals_selection_rows",
    "tier_multiplier_for",
]


def tier_multiplier_for(tier: CompetitionLiquidityTier | str | None) -> float:
    """Resolve liquidity-tier uncertainty multiplier (1.0 / 1.25 / 1.50)."""
    if tier in COMPETITION_SIGMA_MULTIPLIER:
        return COMPETITION_SIGMA_MULTIPLIER[tier]  # type: ignore[index]
    return 1.0


def conservative_goals_prob_lower(
    prob: float,
    *,
    tier_multiplier: float = 1.0,
    effective_n: float = GOALS_EFFECTIVE_N,
) -> float:
    """
    保守概率下界 ``p_lower = max(0, p - m_tier * sqrt(p*(1-p)/N_eff))``。

    对长尾小概率格（如 p=0.015），相对不确定度 ``sigma/p`` 随 ``1/sqrt(p)`` 自然放大，
    有效阻断高赔尾部假阳性（Ex-A4：p=0.015 -> p_lower≈0.008）。
    """
    if not math.isfinite(prob) or prob <= 0.0:
        return 0.0
    clamped = min(1.0, prob)
    mult = max(1.0, tier_multiplier) if math.isfinite(tier_multiplier) else 1.0
    n_eff = max(1.0, effective_n)
    sigma = mult * math.sqrt(clamped * (1.0 - clamped) / n_eff)
    return max(0.0, clamped - sigma)


def goals_ev_lower(
    prob: float,
    odds: float | None,
    *,
    tier_multiplier: float = 1.0,
) -> float | None:
    """计算进球/比分保守下界 ``EV_lower = p_lower * odds - 1``（无报价返回 None）。"""
    if odds is None or not math.isfinite(odds) or odds <= 1.0:
        return None
    p_low = conservative_goals_prob_lower(prob, tier_multiplier=tier_multiplier)
    return round(om.expected_value(p_low, odds), 6)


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
    matrix: ScoreMatrix,
    market_code: str,
    odds: dict[str, float],
    *,
    tier_multiplier: float = 1.0,
) -> list[dict[str, Any]]:
    """
    一个进球玩法在一个 as-of 的选项行列表（票 wb-04 / WC-02 / WC-04）。

    每行 ``{"code", "odds", "probability", "p_lower", "ev", "ev_lower"}``。
    """
    grid = goals_selection_grid(market_code)
    probs = goals_probabilities(matrix, market_code)
    rows: list[dict[str, Any]] = []
    for code in grid:
        price = odds.get(code)
        prob = probs.get(code, 0.0)
        p_low = conservative_goals_prob_lower(prob, tier_multiplier=tier_multiplier)
        valid_price = price is not None and price > 1.0
        rows.append(
            {
                "code": code,
                "odds": price,
                "probability": round(prob, 6),
                "p_lower": round(p_low, 6),
                "ev": round(om.expected_value(prob, price), 6) if valid_price else None,  # type: ignore[arg-type]
                "ev_lower": (
                    round(om.expected_value(p_low, price), 6) if valid_price else None  # type: ignore[arg-type]
                ),
            }
        )
    return rows
