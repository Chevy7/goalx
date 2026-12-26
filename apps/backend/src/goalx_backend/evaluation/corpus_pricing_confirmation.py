"""
Sealed 10-year pre-SaleStop confirmation runner comparing PricingKernel vs Shin 1X2.

Evaluates splits ``2016-2024`` (train/dev sealed window), ``2025`` (validation),
and ``2026`` (holdout) strictly using quotes published and observed at or before
``SaleStop`` (22:00 CST). Zero SQL lives in this module; all corpus reads come
from ``goalx_backend.data.kernel_reads``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger

from goalx_backend.betting.pricing_gate import compute_ev_lower
from goalx_backend.data import jc_hhad_features, kernel_reads
from goalx_backend.evaluation.live_pricing import build_market_bundle
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling.pricing_kernel import (
    DEFAULT_K_CONSERVATIVE,
    market_sigma,
    solve_pricing_kernel,
)

_EPS = 1e-12
_TIE_EPS = 1e-9
_PROGRESS_EVERY = 2000


def _split_bucket(year: int) -> str:
    if year <= 2024:  # noqa: PLR2004
        return "2016-2024"
    if year == 2025:  # noqa: PLR2004
        return "2025"
    return "2026"


def _outcome_index(home_goals: int, away_goals: int) -> int:
    if home_goals > away_goals:
        return 0
    if home_goals == away_goals:
        return 1
    return 2


def _hhad_outcome_index(home_goals: int, away_goals: int, goal_line: float) -> int:
    adj = home_goals + goal_line
    if adj > away_goals + _TIE_EPS:
        return 0
    if abs(adj - away_goals) <= _TIE_EPS:
        return 1
    return 2


def _ece_from_samples(samples: list[tuple[float, int]], bins: int = 10) -> float:
    if not samples:
        return 0.0
    total = len(samples)
    ece = 0.0
    for idx in range(bins):
        lo = idx / bins
        hi = (idx + 1) / bins
        bucket = [
            (p, y)
            for p, y in samples
            if (lo <= p < hi) or (idx == bins - 1 and p == 1.0)
        ]
        if not bucket:
            continue
        avg_p = sum(p for p, _ in bucket) / len(bucket)
        avg_y = sum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(avg_p - avg_y)
    return ece


@dataclass
class _MarketAccum:
    n: int = 0
    log_loss_sum: float = 0.0
    brier_sum: float = 0.0
    top_samples: list[tuple[float, int]] = field(default_factory=list)
    bet_count: int = 0
    profit_sum: float = 0.0

    def add(self, probs: tuple[float, float, float], outcome: int) -> None:
        self.n += 1
        p_y = max(_EPS, min(1.0 - _EPS, probs[outcome]))
        self.log_loss_sum -= math.log(p_y)
        self.brier_sum += sum(
            (probs[i] - (1.0 if i == outcome else 0.0)) ** 2 for i in range(3)
        )
        best_i = max(range(3), key=lambda i: probs[i])
        self.top_samples.append((probs[best_i], 1 if best_i == outcome else 0))

    def add_bet(self, ev_lower: float, odds: float, won: bool) -> None:
        if ev_lower > 0.0:
            self.bet_count += 1
            self.profit_sum += (odds - 1.0) if won else -1.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "log_loss": round(self.log_loss_sum / self.n, 5) if self.n else None,
            "brier": round(self.brier_sum / self.n, 5) if self.n else None,
            "ece": round(_ece_from_samples(self.top_samples), 5) if self.n else None,
            "gated_bets": self.bet_count,
            "gated_flat_roi": (
                round(self.profit_sum / self.bet_count, 5) if self.bet_count else None
            ),
        }


def _evaluate_match(
    match: kernel_reads.SealedConfirmationMatch,
    accum: dict[str, dict[str, _MarketAccum]],
    provenance_counts: dict[str, dict[str, int]],
) -> None:
    bucket = _split_bucket(match.season_year)
    full_bundle = build_market_bundle(
        match.sid,
        match.market_inputs,
        decision_clock=match.salestop_utc,
        salestop_utc=match.salestop_utc,
    )
    kernel = solve_pricing_kernel(full_bundle)
    if kernel is None:
        return
    p_key = (
        match.pit_provenance
        if match.pit_provenance in provenance_counts[bucket]
        else "historical_published_cut"
    )
    provenance_counts[bucket][p_key] += 1

    had_out = _outcome_index(match.home_goals, match.away_goals)
    k_had = kernel.matrix.had()
    k_had_t = (float(k_had["h"]), float(k_had["d"]), float(k_had["a"]))
    accum[bucket]["kernel_had"].add(k_had_t, had_out)
    if match.jc_had_odds is not None:
        sigma_h = market_sigma(kernel.sigma_p, "had")
        for idx, odds_val in enumerate(match.jc_had_odds):
            _, _, ev_lo = compute_ev_lower(
                k_had_t[idx], sigma_h, odds_val, k=DEFAULT_K_CONSERVATIVE
            )
            accum[bucket]["kernel_had"].add_bet(ev_lo, odds_val, idx == had_out)

    if kernel.consensus_1x2 is not None:
        c = kernel.consensus_1x2
        accum[bucket]["shin_1x2_had"].add((c["h"], c["d"], c["a"]), had_out)

    if match.jc_hhad_goal_line is not None and match.jc_hhad_odds is not None:
        gl = match.jc_hhad_goal_line
        hhad_out = _hhad_outcome_index(match.home_goals, match.away_goals, gl)
        k_hhad = kernel.matrix.hhad(gl)
        k_hhad_t = tuple(float(k_hhad[s]) for s in SELECTIONS)
        accum[bucket]["kernel_hhad"].add(
            (k_hhad_t[0], k_hhad_t[1], k_hhad_t[2]), hhad_out
        )
        sigma_hh = market_sigma(kernel.sigma_p, "hhad")
        for idx, odds_val in enumerate(match.jc_hhad_odds):
            _, _, ev_lo = compute_ev_lower(
                k_hhad_t[idx], sigma_hh, odds_val, k=DEFAULT_K_CONSERVATIVE
            )
            accum[bucket]["kernel_hhad"].add_bet(ev_lo, odds_val, idx == hhad_out)


def run_corpus_pricing_confirmation(
    duck_con: kernel_reads.DuckCon | None,
    *,
    research_db_path: Path | None = None,
    jc_to_sid: Mapping[str, str] | None = None,
    swapped_jc_ids: AbstractSet[str] = frozenset(),
    limit: int | None = None,
) -> dict[str, Any]:
    """Run sealed 10-year pre-``SaleStop`` PricingKernel vs 1X2-Shin confirmation."""
    links: Mapping[str, str]
    swapped: AbstractSet[str]
    if jc_to_sid is not None:
        links = jc_to_sid
        swapped = swapped_jc_ids
    elif research_db_path is not None and research_db_path.is_file():
        loaded_links, loaded_swapped, _audit = jc_hhad_features.load_bridge_sets(
            research_db_path
        )
        links = loaded_links
        swapped = loaded_swapped
    else:
        links = {}
        swapped = frozenset()

    matches = kernel_reads.fetch_sealed_confirmation_inputs(
        duck_con, jc_to_sid=links, swapped_jc_ids=swapped, limit=limit
    )
    splits: dict[str, dict[str, _MarketAccum]] = {
        name: {
            "kernel_had": _MarketAccum(),
            "shin_1x2_had": _MarketAccum(),
            "kernel_hhad": _MarketAccum(),
        }
        for name in ("2016-2024", "2025", "2026")
    }
    provenance_counts: dict[str, dict[str, int]] = {
        name: {"live_observed_pit": 0, "historical_published_cut": 0}
        for name in ("2016-2024", "2025", "2026")
    }
    for idx, match in enumerate(matches, start=1):
        _evaluate_match(match, splits, provenance_counts)
        if idx % _PROGRESS_EVERY == 0:
            logger.info("pricing-confirm progress: {}/{}", idx, len(matches))

    return {
        "matches_loaded": len(matches),
        "limit": limit,
        "salestop_cutoff_rule": "22:00 CST (sale_clock.sale_stop_ms)",
        "splits": {
            split_name: {
                **{k: v.to_dict() for k, v in metrics.items()},
                "pit_provenance": provenance_counts[split_name],
            }
            for split_name, metrics in splits.items()
        },
    }


__all__ = ["run_corpus_pricing_confirmation"]
