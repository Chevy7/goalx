"""Development-only pricing diagnostics. Never opens a sealed confirmation window."""

from __future__ import annotations

import math
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from goalx_backend.data import jc_hhad_features, kernel_reads
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.live_pricing import build_market_bundle
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling.pricing_kernel import (
    SHARP_AH_OU_WEIGHTS,
    solve_pricing_kernel,
)
from goalx_backend.odds_math import power_implied

_EPS = 1e-12
_TIE_EPS = 1e-9
_PROGRESS_EVERY = 2000
_HALF_GOAL = 0.5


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

    def add(self, probs: tuple[float, float, float], outcome: int) -> None:
        self.n += 1
        p_y = max(_EPS, min(1.0 - _EPS, probs[outcome]))
        self.log_loss_sum -= math.log(p_y)
        self.brier_sum += sum(
            (probs[i] - (1.0 if i == outcome else 0.0)) ** 2 for i in range(3)
        )
        best_i = max(range(3), key=lambda i: probs[i])
        self.top_samples.append((probs[best_i], 1 if best_i == outcome else 0))

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "log_loss": round(self.log_loss_sum / self.n, 5) if self.n else None,
            "brier": round(self.brier_sum / self.n, 5) if self.n else None,
            "ece": round(_ece_from_samples(self.top_samples), 5) if self.n else None,
        }


def hhad_benchmark(
    quotes: tuple[kernel_reads.RawLineQuote, ...],
    goal_line: float,
) -> tuple[float, float, float] | None:
    """Difference two half-line tails from one sharp book on the same observation."""
    tails: dict[tuple[str, datetime], dict[float, float]] = {}
    for quote in quotes:
        book = quote.bookmaker_id.lower().strip()
        if book not in SHARP_AH_OU_WEIGHTS or abs(quote.line - goal_line) != _HALF_GOAL:
            continue
        tails.setdefault((book, quote.observed_at), {})[quote.line] = power_implied(
            (quote.side_a_odds, quote.side_b_odds)
        )[0]
    for key in sorted(
        tails, key=lambda k: (SHARP_AH_OU_WEIGHTS[k[0]][1], k[1]), reverse=True
    ):
        h = tails[key].get(goal_line - 0.5)
        hd = tails[key].get(goal_line + 0.5)
        if h is not None and hd is not None and h < hd:
            return h, hd - h, 1 - hd
    return None


def _evaluate_match(
    match: kernel_reads.SealedConfirmationMatch,
    accum: dict[str, dict[str, _MarketAccum]],
    provenance_counts: dict[str, dict[str, int]],
) -> None:
    bucket = _split_bucket(match.season_year)
    kernel = solve_pricing_kernel(
        build_market_bundle(
            match.sid,
            match.market_inputs,
            decision_clock=match.salestop_utc,
            salestop_utc=match.salestop_utc,
        )
    )
    if kernel is None:
        return
    p_key = (
        "live_observed_pit"
        if match.evidence_grade == EvidenceGrade.STRICT
        else "historical_published_cut"
    )
    provenance_counts[bucket][p_key] += 1
    metrics = accum[bucket]
    if kernel.consensus_1x2 is not None and match.jc_had_odds is not None:
        had_out = _outcome_index(match.home_goals, match.away_goals)
        k, c = kernel.matrix.had(), kernel.consensus_1x2
        metrics["diagnostic_had"].add((k["h"], k["d"], k["a"]), had_out)
        if all(kernel.verdict("had", code).identifiable for code in SELECTIONS):
            metrics["kernel_had"].add((k["h"], k["d"], k["a"]), had_out)
            metrics["shin_1x2_had"].add((c["h"], c["d"], c["a"]), had_out)
    gl = match.jc_hhad_goal_line
    if gl is not None:
        baseline = hhad_benchmark(match.market_inputs.quotes_ah, gl)
        if baseline is None or not all(
            kernel.verdict("hhad", code, gl).identifiable for code in SELECTIONS
        ):
            return
        outcome = _hhad_outcome_index(match.home_goals, match.away_goals, gl)
        h, d, a = (float(kernel.matrix.hhad(gl)[s]) for s in SELECTIONS)
        metrics["kernel_hhad"].add((h, d, a), outcome)
        metrics["sharp_ah_hhad"].add(baseline, outcome)


def run_corpus_pricing_confirmation(
    duck_con: kernel_reads.DuckCon | None,
    *,
    research_db_path: Path | None = None,
    access: Access | None = None,
    jc_to_sid: Mapping[str, str] | None = None,
    swapped_jc_ids: AbstractSet[str] = frozenset(),
    limit: int | None = None,
    evidence_grade: EvidenceGrade = EvidenceGrade.STRICT,
) -> dict[str, Any]:
    """Compare like-for-like prices in a single declared evidence population."""
    links: Mapping[str, str]
    swapped: AbstractSet[str]
    allowed = access.development_pairs() if access else frozenset()
    if not allowed:
        links = {}
        swapped = frozenset()
    elif jc_to_sid is not None:
        links = {mid: sid for mid, sid in jc_to_sid.items() if (mid, sid) in allowed}
        swapped = swapped_jc_ids
    elif research_db_path is not None and research_db_path.is_file():
        loaded_links, loaded_swapped, _audit = jc_hhad_features.load_bridge_sets(
            research_db_path, allowed_sids=frozenset(sid for _, sid in allowed)
        )
        links = {mid: sid for mid, sid in loaded_links.items() if (mid, sid) in allowed}
        swapped = loaded_swapped
    else:
        links = {}
        swapped = frozenset()

    matches = kernel_reads.fetch_sealed_confirmation_inputs(
        duck_con,
        jc_to_sid=links,
        swapped_jc_ids=swapped,
        limit=limit,
        evidence_grade=evidence_grade,
    )
    splits: dict[str, dict[str, _MarketAccum]] = {
        name: {
            "diagnostic_had": _MarketAccum(),
            "kernel_had": _MarketAccum(),
            "shin_1x2_had": _MarketAccum(),
            "kernel_hhad": _MarketAccum(),
            "sharp_ah_hhad": _MarketAccum(),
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
        "title": f"{evidence_grade.value} · pricing development diagnostics",
        "evidence_grade": evidence_grade.value,
        "purpose": "development_only",
        "can_promote": False,
        "attempts_by_family": access.attempts if access else None,
        "eligibility": "development_allow_list"
        if allowed
        else "no_authorized_development_set",
        "matches_requested": len(links),
        "matches_loaded": len(matches),
        "limit": limit,
        "salestop_cutoff_rule": "min(kickoff - 60min, sale day 22:00 Asia/Shanghai)",
        "splits": {
            split_name: {
                "evidence_grade": evidence_grade.value,
                **{k: v.to_dict() for k, v in metrics.items()},
                "pit_provenance": provenance_counts[split_name],
            }
            for split_name, metrics in splits.items()
        },
    }


__all__ = ["run_corpus_pricing_confirmation"]
