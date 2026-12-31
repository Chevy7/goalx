"""
Polymarket derivative pricing heads and deterministic UMA clause parser (Ticket 09).

Strictly pure modelling module:
- Zero SQL, zero network I/O, zero wallet/key/signing dependencies.
- Every non-``90m_3way`` contract keeps ``comparable_to_90m_had = False`` (Rule R6).
- Ambiguous lines, quarter lines without explicit split rules, integer lines without
  explicit push rules, and two-leg knockout ties without first-leg score context all
  fail closed to ``unmapped_rule`` with ``net_edge = None`` and
  ``scoring_eligible = False``.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.modelling.strength import Fixture as StrengthFixture
from goalx_backend.modelling.strength import Model as StrengthModel

DerivativeSemantics = Literal[
    "ou_90m",
    "ah_90m",
    "to_advance",
    "outright",
    "unmapped_rule",
]
PushRule = Literal["refund", "50_50", "none"]
OuSide = Literal["over", "under"]
TeamSide = Literal["h", "a"]
TieFormat = Literal["single_leg", "two_leg"]
OutrightTarget = Literal["champion", "top_4", "relegation"]

_LINE_EPS = 1e-9
_NON_3WAY_PROPS = (
    "both teams to score",
    "btts",
    "draw no bet",
    "double chance",
    "exact score",
    "correct score",
    "clean sheet",
    "corner",
    "yellow card",
    "red card",
    "booking",
    "first goal",
    "last goal",
    "anytime goalscorer",
    "goalscorer",
    "half-time",
    "halftime",
    "first half",
    "second half",
)
_REGULAR_TIME_KWS = (
    "90 minutes",
    "regular time",
    "stoppage time",
    "extra time and penalties do not count",
)
_TO_ADVANCE_KWS = (
    "to advance",
    "will advance",
    "advance to",
    "qualify",
    "next round",
    "including extra time",
    "penalty shootout",
    "extra time and penalties count",
)
_EXTRA_TIME_RE = re.compile(r"\b(?:extra\s+time|aet|overtime)\b", re.IGNORECASE)
_PENALTIES_RE = re.compile(
    r"\b(?:penalt(?:y|ies)|shootout|penalties?\s+shootout)\b", re.IGNORECASE
)
_TWO_LEG_RE = re.compile(
    r"\b(?:two[- ]leg|second[- ]leg|2nd[- ]leg|aggregate|first[- ]leg|1st[- ]leg|"
    r"leg\s*2)\b",
    re.IGNORECASE,
)
_FIRST_LEG_SCORE_RE = re.compile(
    r"\b(?:first|1st)\s+leg[:\s]+(?:score\s*)?(\d+)\s*[-–:]\s*(\d+)\b",
    re.IGNORECASE,
)
_AGG_SCORE_RE = re.compile(
    r"\bagg(?:regate)?(?:\s+score)?(?:\s+tied)?[:\s]+(\d+)\s*[-–:]\s*(\d+)\b",
    re.IGNORECASE,
)
DEFAULT_GAMMA_ET = 0.30
DEFAULT_GAMMA_ET_CI: tuple[float, float] = (0.26, 0.34)
DEFAULT_PENALTY_EDGE_SCALE = 0.02
DEFAULT_OUTRIGHT_RUNS = 20_000
DEFAULT_OUTRIGHT_SEED = 20261231
_WILSON_Z_95 = 1.959963984540054
_OUTRIGHT_KWS = (
    "win the championship",
    "win the title",
    "win the league",
    "lift the trophy",
    "outright",
    "champion",
    "top 4",
    "top four",
    "top-4",
    "relegated",
    "relegation",
)
_KNOWN_COMPETITIONS = (
    "Premier League",
    "Champions League",
    "Europa League",
    "Conference League",
    "La Liga",
    "Bundesliga",
    "Serie A",
    "Ligue 1",
    "Eredivisie",
    "Primeira Liga",
    "J1 League",
    "J2 League",
    "K League 1",
    "A-League",
    "World Cup",
    "Euro",
)
_TEAM_WILL_RE = re.compile(
    r"^\s*will\s+(.+?)\s+(?:win|finish|be\s+relegated|lift|claim)\b",
    re.IGNORECASE,
)
_TEAM_TO_RE = re.compile(
    r"^\s*(.+?)\s+to\s+(?:win|finish|be\s+relegated|lift|claim)\b",
    re.IGNORECASE,
)
_COMP_OF_RE = re.compile(
    r"\b(?:win\s+the|relegated\s+from\s+the|finish\s+in\s+the\s+top\s+(?:4|four)\s+of\s+the)\s+([A-Z][A-Za-z0-9\s\-']+?)(?:\s+(?:champion|title|league|this\s+season|outright|\?|\.)|$)",
    re.IGNORECASE,
)
_POSTPONE_SENTENCE_RE = re.compile(
    r"\b(?:postponed|abandoned|cancelled|canceled|rescheduled|48\s*hours?)\b",
    re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_OU_SIDE_LINE_RE = re.compile(
    r"\b(over|under)\s+(\d+(?:\.\d+)?)\b"
    r"(?!\s*(?:hours?|hrs?|days?|minutes?|mins?|seconds?|secs?|weeks?|%))",
    re.IGNORECASE,
)
_AH_KWS = ("asian handicap", "handicap", "spread")
_SIGNED_LINE_RE = re.compile(
    r"(?<![A-Za-z0-9.])([+-]\d+(?:\.\d+)?|(?<!\d)0(?:\.0+)?(?=\s*(?:ah|handicap|goals?|$|[,;)])))",
    re.IGNORECASE,
)
_REFUND_RE = re.compile(r"\b(?:refund(?:ed)?|void(?:ed)?|money\s+back|push\b)", re.I)
_FIFTY_FIFTY_RE = re.compile(
    r"\b(?:50[- /]?50|split\s+equally|half\s+win\s+half\s+loss)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DerivativeContractSpec:
    """Deterministic parsed derivative specification bound to UMA rules SHA-256."""

    semantics: DerivativeSemantics
    rules_hash: str
    title: str
    unmapped_reason: str | None = None
    ou_side: OuSide | None = None
    team_side: TeamSide | None = None
    line: float | None = None
    push_rule: PushRule | None = None
    tie_format: TieFormat | None = None
    has_extra_time: bool = False
    has_penalties: bool = False
    leg1_home_scored: int | None = None
    leg1_away_scored: int | None = None
    competition: str | None = None
    outright_target: OutrightTarget | None = None
    team_name: str | None = None


@dataclass(frozen=True)
class DerivativePricingResult:
    """Exact pricing head output for a non-``90m_3way`` Polymarket contract."""

    semantics: DerivativeSemantics
    comparable_to_90m_had: Literal[False]
    rules_hash: str
    line: float | None
    push_rule: PushRule | None
    fair_contract_prob: float | None
    fair_prob_ci: tuple[float, float] | None
    p_win: float | None
    p_push: float | None
    p_lose: float | None
    net_edge: float | None
    scoring_eligible: bool
    unmapped_reason: str | None = None


@dataclass(frozen=True)
class OutrightSimulationResult:
    """Read-only M2 season Monte Carlo diagnostic reference (G2 = Option A)."""

    target: OutrightTarget
    team: str
    prob_point: float
    ci_low: float
    ci_high: float
    runs: int
    seed: int
    comparable_to_90m_had: Literal[False] = False
    net_edge: None = None
    scoring_eligible: Literal[False] = False


def rules_sha256(rules_text: str) -> str:
    """Return SHA-256 hex digest of stripped UMA settlement rules text."""
    return hashlib.sha256(rules_text.strip().encode("utf-8")).hexdigest()


def _unmapped(title: str, rules_hash: str, reason: str) -> DerivativeContractSpec:
    return DerivativeContractSpec(
        semantics="unmapped_rule",
        rules_hash=rules_hash,
        title=title.strip(),
        unmapped_reason=reason,
    )


def _line_kind(line: float) -> Literal["integer", "half", "quarter"]:
    frac = abs(line) % 1.0
    if frac < _LINE_EPS or abs(frac - 1.0) < _LINE_EPS:
        return "integer"
    if abs(frac - 0.5) < _LINE_EPS:
        return "half"
    return "quarter"


def _non_postponement_text(rules_text: str) -> str:
    kept = [
        sent
        for sent in _SENTENCE_SPLIT_RE.split(rules_text)
        if sent.strip() and _POSTPONE_SENTENCE_RE.search(sent) is None
    ]
    return " ".join(kept)


def _extract_push_rule(rules_text: str) -> PushRule | None:
    """Extract integer-line push rule strictly outside postponement clauses."""
    scoped = _non_postponement_text(rules_text)
    if not scoped:
        return None
    has_refund = _REFUND_RE.search(scoped) is not None
    has_5050 = _FIFTY_FIFTY_RE.search(scoped) is not None
    if has_refund and has_5050:
        return None
    if has_refund:
        return "refund"
    if has_5050:
        return "50_50"
    return None


def _resolve_team_side_from_text(
    title: str,
    rules_text: str,
    *,
    home_team: str | None,
    away_team: str | None,
) -> TeamSide:
    title_low = title.lower()
    if away_team and away_team.strip().lower() in title_low:
        if not (home_team and home_team.strip().lower() in title_low):
            return "a"
        # Both present in title: pick the one appearing earliest before the line
        away_idx = title_low.find(away_team.strip().lower())
        home_idx = title_low.find(home_team.strip().lower())
        return "a" if away_idx < home_idx else "h"
    if home_team and home_team.strip().lower() in title_low:
        return "h"
    combined_low = f"{title_low} {rules_text.lower()}"
    if re.search(r"\baway\s+(?:team|side)\b", combined_low):
        return "a"
    return "h"


def _parse_ou_90m(
    title: str,
    rules_text: str,
    rhash: str,
) -> DerivativeContractSpec:
    match = _OU_SIDE_LINE_RE.search(title) or _OU_SIDE_LINE_RE.search(
        _non_postponement_text(rules_text)
    )
    if match is None:
        return _unmapped(title, rhash, "missing_ou_line")
    side_raw = match.group(1).lower()
    ou_side: OuSide = "over" if side_raw == "over" else "under"
    line = float(match.group(2))
    if not math.isfinite(line) or line <= 0.0:
        return _unmapped(title, rhash, "invalid_ou_line")
    kind = _line_kind(line)
    if kind == "quarter":
        return _unmapped(title, rhash, "unsupported_quarter_line")
    if kind == "integer":
        push_rule = _extract_push_rule(rules_text)
        if push_rule is None:
            return _unmapped(title, rhash, "ambiguous_integer_push_rule")
    else:
        push_rule = "none"
    return DerivativeContractSpec(
        semantics="ou_90m",
        rules_hash=rhash,
        title=title.strip(),
        ou_side=ou_side,
        line=line,
        push_rule=push_rule,
    )


def _parse_ah_90m(
    title: str,
    rules_text: str,
    rhash: str,
    *,
    home_team: str | None,
    away_team: str | None,
) -> DerivativeContractSpec:
    match = _SIGNED_LINE_RE.search(title) or _SIGNED_LINE_RE.search(
        _non_postponement_text(rules_text)
    )
    if match is None:
        return _unmapped(title, rhash, "missing_ah_line")
    line = float(match.group(1))
    if not math.isfinite(line):
        return _unmapped(title, rhash, "invalid_ah_line")
    kind = _line_kind(line)
    if kind == "quarter":
        return _unmapped(title, rhash, "unsupported_quarter_line")
    if kind == "integer":
        push_rule = _extract_push_rule(rules_text)
        if push_rule is None:
            return _unmapped(title, rhash, "ambiguous_integer_push_rule")
    else:
        push_rule = "none"
    team_side = _resolve_team_side_from_text(
        title, rules_text, home_team=home_team, away_team=away_team
    )
    return DerivativeContractSpec(
        semantics="ah_90m",
        rules_hash=rhash,
        title=title.strip(),
        team_side=team_side,
        line=line,
        push_rule=push_rule,
    )


def _parse_to_advance(
    title: str,
    rules_text: str,
    rhash: str,
    *,
    first_leg_score: tuple[int, int] | None,
    home_team: str | None,
    away_team: str | None,
) -> DerivativeContractSpec:
    combined_low = f"{title.lower()} {rules_text.lower()}"
    has_et = _EXTRA_TIME_RE.search(combined_low) is not None
    has_pen = _PENALTIES_RE.search(combined_low) is not None
    if not (has_et and has_pen):
        return _unmapped(title, rhash, "missing_et_or_penalty_clause")

    tie_format: TieFormat = (
        "two_leg" if _TWO_LEG_RE.search(combined_low) is not None else "single_leg"
    )
    leg1_h: int | None = None
    leg1_a: int | None = None
    if tie_format == "two_leg":
        if first_leg_score is not None:
            leg1_h, leg1_a = int(first_leg_score[0]), int(first_leg_score[1])
        else:
            score_match = _FIRST_LEG_SCORE_RE.search(
                rules_text
            ) or _FIRST_LEG_SCORE_RE.search(title)
            if score_match is None:
                score_match = _AGG_SCORE_RE.search(rules_text) or _AGG_SCORE_RE.search(
                    title
                )
            if score_match is not None:
                leg1_h = int(score_match.group(1))
                leg1_a = int(score_match.group(2))
        if leg1_h is None or leg1_a is None or leg1_h < 0 or leg1_a < 0:
            return _unmapped(title, rhash, "missing_first_leg_score")

    team_side = _resolve_team_side_from_text(
        title, rules_text, home_team=home_team, away_team=away_team
    )
    return DerivativeContractSpec(
        semantics="to_advance",
        rules_hash=rhash,
        title=title.strip(),
        team_side=team_side,
        tie_format=tie_format,
        has_extra_time=has_et,
        has_penalties=has_pen,
        leg1_home_scored=leg1_h,
        leg1_away_scored=leg1_a,
    )


def _detect_outright_target(combined_low: str) -> OutrightTarget | None:
    if re.search(r"\brelegat(?:ed|ion)\b", combined_low):
        return "relegation"
    if re.search(r"\btop\s*[- ]?(?:4|four)\b", combined_low):
        return "top_4"
    if re.search(
        r"\b(?:champion|championship|lift\s+the\s+trophy|win\s+the\s+"
        r"(?:league|title|championship)|outright|winner)\b",
        combined_low,
    ):
        return "champion"
    return None


def _extract_outright_competition(title: str, rules_text: str) -> str | None:
    combined_low = f"{title.lower()} {rules_text.lower()}"
    for known in _KNOWN_COMPETITIONS:
        if known.lower() in combined_low:
            return known
    comp_match = _COMP_OF_RE.search(title) or _COMP_OF_RE.search(rules_text)
    return comp_match.group(1).strip() if comp_match is not None else None


def _extract_outright_team(
    title: str, *, home_team: str | None, away_team: str | None
) -> str | None:
    for pattern in (_TEAM_WILL_RE, _TEAM_TO_RE):
        m = pattern.search(title)
        if m is not None:
            return m.group(1).strip()
    title_low = title.lower()
    if home_team and home_team.strip().lower() in title_low:
        return home_team.strip()
    if away_team and away_team.strip().lower() in title_low:
        return away_team.strip()
    return None


def _parse_outright(
    title: str,
    rules_text: str,
    rhash: str,
    *,
    home_team: str | None,
    away_team: str | None,
) -> DerivativeContractSpec:
    combined_low = f"{title.lower()} {rules_text.lower()}"
    target = _detect_outright_target(combined_low)
    if target is None:
        return _unmapped(title, rhash, "ambiguous_outright_target")
    competition = _extract_outright_competition(title, rules_text)
    team_name = _extract_outright_team(title, home_team=home_team, away_team=away_team)
    if not team_name and not competition:
        return _unmapped(title, rhash, "missing_outright_identity")
    return DerivativeContractSpec(
        semantics="outright",
        rules_hash=rhash,
        title=title.strip(),
        competition=competition,
        outright_target=target,
        team_name=team_name,
    )


def _parse_90m_derivative(
    title: str,
    rules_clean: str,
    rhash: str,
    *,
    home_team: str | None,
    away_team: str | None,
) -> DerivativeContractSpec:
    combined_low = f"{title.lower()} {rules_clean.lower()}"
    if not any(kw in combined_low for kw in _REGULAR_TIME_KWS):
        return _unmapped(title, rhash, "missing_regular_time_clause")
    if any(kw in combined_low for kw in _AH_KWS):
        return _parse_ah_90m(
            title, rules_clean, rhash, home_team=home_team, away_team=away_team
        )
    if _OU_SIDE_LINE_RE.search(combined_low) is not None or any(
        kw in combined_low for kw in ("over/under", "o/u", "total goals")
    ):
        return _parse_ou_90m(title, rules_clean, rhash)
    return _unmapped(title, rhash, "unrecognized_derivative_semantics")


def parse_derivative_contract_spec(
    title: str,
    rules_text: str,
    *,
    first_leg_score: tuple[int, int] | None = None,
    home_team: str | None = None,
    away_team: str | None = None,
) -> DerivativeContractSpec:
    """Deterministically parse UMA settlement rules into a strict derivative spec."""
    rhash = rules_sha256(rules_text)
    rules_clean = rules_text.strip()
    if not rules_clean:
        return _unmapped(title, rhash, "missing_rules_text")
    combined_low = f"{title.lower()} {rules_clean.lower()}"
    if any(kw in combined_low for kw in _NON_3WAY_PROPS):
        return _unmapped(title, rhash, "unsupported_prop")
    rules_low = rules_clean.lower()
    is_to_advance = (
        any(kw in title.lower() for kw in _TO_ADVANCE_KWS)
        or any(kw in rules_low for kw in _TO_ADVANCE_KWS)
    ) and "extra time and penalties do not count" not in rules_low
    if is_to_advance:
        return _parse_to_advance(
            title,
            rules_clean,
            rhash,
            first_leg_score=first_leg_score,
            home_team=home_team,
            away_team=away_team,
        )
    if any(kw in combined_low for kw in _OUTRIGHT_KWS):
        return _parse_outright(
            title, rules_clean, rhash, home_team=home_team, away_team=away_team
        )
    return _parse_90m_derivative(
        title, rules_clean, rhash, home_team=home_team, away_team=away_team
    )


def _settle_binary_edge(
    p_win: float,
    p_push: float,
    push_rule: PushRule,
    vwap_price: float | None,
    fee_rate: float,
) -> tuple[float | None, float | None]:
    """Compute fair contract probability and fee-adjusted net edge per $1 notional."""
    if push_rule == "50_50":
        fair_prob = p_win + 0.5 * p_push
        edge = (fair_prob - (vwap_price + fee_rate)) if vwap_price is not None else None
        return fair_prob, edge
    if push_rule == "refund":
        active = 1.0 - p_push
        if active <= 1e-12:  # noqa: PLR2004
            return None, None
        fair_prob = p_win / active
        edge = (
            (active * (fair_prob - vwap_price) - fee_rate)
            if vwap_price is not None
            else None
        )
        return fair_prob, edge
    fair_prob = p_win
    edge = (fair_prob - (vwap_price + fee_rate)) if vwap_price is not None else None
    return fair_prob, edge


def _price_ou_90m(
    spec: DerivativeContractSpec,
    matrix: ScoreMatrix,
    vwap_price: float | None,
    fee_rate: float,
) -> DerivativePricingResult:
    if spec.line is None or spec.ou_side is None or spec.push_rule is None:
        return _fail_closed_result(spec, "incomplete_ou_spec")
    p_win = 0.0
    p_push = 0.0
    p_lose = 0.0
    size = len(matrix.grid)
    for h in range(size):
        for a in range(size):
            cell_p = matrix.grid[h][a]
            diff = (
                (h + a - spec.line) if spec.ou_side == "over" else (spec.line - h - a)
            )
            if diff > _LINE_EPS:
                p_win += cell_p
            elif diff < -_LINE_EPS:
                p_lose += cell_p
            else:
                p_push += cell_p
    fair_prob, edge = _settle_binary_edge(
        p_win, p_push, spec.push_rule, vwap_price, fee_rate
    )
    return DerivativePricingResult(
        semantics="ou_90m",
        comparable_to_90m_had=False,
        rules_hash=spec.rules_hash,
        line=spec.line,
        push_rule=spec.push_rule,
        fair_contract_prob=fair_prob,
        fair_prob_ci=None,
        p_win=p_win,
        p_push=p_push,
        p_lose=p_lose,
        net_edge=edge,
        scoring_eligible=fair_prob is not None,
    )


def _price_ah_90m(
    spec: DerivativeContractSpec,
    matrix: ScoreMatrix,
    vwap_price: float | None,
    fee_rate: float,
) -> DerivativePricingResult:
    if spec.line is None or spec.team_side is None or spec.push_rule is None:
        return _fail_closed_result(spec, "incomplete_ah_spec")
    p_win = 0.0
    p_push = 0.0
    p_lose = 0.0
    size = len(matrix.grid)
    for h in range(size):
        for a in range(size):
            cell_p = matrix.grid[h][a]
            goal_diff = (h - a) if spec.team_side == "h" else (a - h)
            margin = goal_diff + spec.line
            if margin > _LINE_EPS:
                p_win += cell_p
            elif margin < -_LINE_EPS:
                p_lose += cell_p
            else:
                p_push += cell_p
    fair_prob, edge = _settle_binary_edge(
        p_win, p_push, spec.push_rule, vwap_price, fee_rate
    )
    return DerivativePricingResult(
        semantics="ah_90m",
        comparable_to_90m_had=False,
        rules_hash=spec.rules_hash,
        line=spec.line,
        push_rule=spec.push_rule,
        fair_contract_prob=fair_prob,
        fair_prob_ci=None,
        p_win=p_win,
        p_push=p_push,
        p_lose=p_lose,
        net_edge=edge,
        scoring_eligible=fair_prob is not None,
    )


def _fail_closed_result(
    spec: DerivativeContractSpec, reason: str | None = None
) -> DerivativePricingResult:
    return DerivativePricingResult(
        semantics="unmapped_rule",
        comparable_to_90m_had=False,
        rules_hash=spec.rules_hash,
        line=None,
        push_rule=None,
        fair_contract_prob=None,
        fair_prob_ci=None,
        p_win=None,
        p_push=None,
        p_lose=None,
        net_edge=None,
        scoring_eligible=False,
        unmapped_reason=reason or spec.unmapped_reason,
    )


def _advance_prob_for_gamma(
    matrix: ScoreMatrix,
    *,
    team_side: TeamSide,
    leg1_home_scored: int,
    leg1_away_scored: int,
    gamma_et: float,
    penalty_strength_s: float,
) -> tuple[float, float, float]:
    """Return ``(p_advance, p_reg_win, p_et_entry)`` for knockout tie."""
    p_reg_h = 0.0
    p_reg_d = 0.0
    p_reg_a = 0.0
    size = len(matrix.grid)
    for h in range(size):
        for a in range(size):
            cell_p = matrix.grid[h][a]
            agg_h = leg1_home_scored + h
            agg_a = leg1_away_scored + a
            if agg_h > agg_a:
                p_reg_h += cell_p
            elif agg_h < agg_a:
                p_reg_a += cell_p
            else:
                p_reg_d += cell_p

    et_matrix = ScoreMatrix.from_lambdas(
        gamma_et * matrix.lam_home,
        gamma_et * matrix.lam_away,
    )
    et_had = et_matrix.had()
    p_pen_home = 0.50 + DEFAULT_PENALTY_EDGE_SCALE * math.tanh(penalty_strength_s)
    if team_side == "h":
        p_reg_win = p_reg_h
        p_et_adv = et_had["h"] + et_had["d"] * p_pen_home
    else:
        p_reg_win = p_reg_a
        p_et_adv = et_had["a"] + et_had["d"] * (1.0 - p_pen_home)
    return p_reg_win + p_reg_d * p_et_adv, p_reg_win, p_reg_d


def _price_to_advance(
    spec: DerivativeContractSpec,
    matrix: ScoreMatrix,
    vwap_price: float | None,
    fee_rate: float,
    *,
    gamma_et: float,
    gamma_et_ci: tuple[float, float],
    penalty_strength_s: float,
) -> DerivativePricingResult:
    if not (spec.has_extra_time and spec.has_penalties):
        return _fail_closed_result(spec, "missing_et_or_penalty_clause")
    if spec.tie_format == "two_leg" and (
        spec.leg1_home_scored is None or spec.leg1_away_scored is None
    ):
        return _fail_closed_result(spec, "missing_first_leg_score")
    leg1_h = spec.leg1_home_scored or 0
    leg1_a = spec.leg1_away_scored or 0
    side: TeamSide = spec.team_side or "h"
    p_adv, p_reg_win, p_et_entry = _advance_prob_for_gamma(
        matrix,
        team_side=side,
        leg1_home_scored=leg1_h,
        leg1_away_scored=leg1_a,
        gamma_et=gamma_et,
        penalty_strength_s=penalty_strength_s,
    )
    p_lo, _, _ = _advance_prob_for_gamma(
        matrix,
        team_side=side,
        leg1_home_scored=leg1_h,
        leg1_away_scored=leg1_a,
        gamma_et=gamma_et_ci[0],
        penalty_strength_s=penalty_strength_s,
    )
    p_hi, _, _ = _advance_prob_for_gamma(
        matrix,
        team_side=side,
        leg1_home_scored=leg1_h,
        leg1_away_scored=leg1_a,
        gamma_et=gamma_et_ci[1],
        penalty_strength_s=penalty_strength_s,
    )
    ci_low = min(p_adv, p_lo, p_hi)
    ci_high = max(p_adv, p_lo, p_hi)
    edge = (p_adv - (vwap_price + fee_rate)) if vwap_price is not None else None
    return DerivativePricingResult(
        semantics="to_advance",
        comparable_to_90m_had=False,
        rules_hash=spec.rules_hash,
        line=None,
        push_rule="none",
        fair_contract_prob=p_adv,
        fair_prob_ci=(ci_low, ci_high),
        p_win=p_reg_win,
        p_push=p_et_entry,
        p_lose=max(0.0, 1.0 - p_reg_win - p_et_entry),
        net_edge=edge,
        scoring_eligible=True,
    )


def _wilson_ci_95(p_hat: float, n: int) -> tuple[float, float]:
    """Closed-form 95% Wilson score confidence interval bounded inside ``[0, 1]``."""
    z2 = _WILSON_Z_95 * _WILSON_Z_95
    denom = 1.0 + z2 / n
    center = (p_hat + z2 / (2.0 * n)) / denom
    half = (
        _WILSON_Z_95 * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * n)) / n) / denom
    )
    return max(0.0, center - half), min(1.0, center + half)


def simulate_outright_probabilities(  # noqa: PLR0913
    model: StrengthModel,
    remaining_fixtures: Sequence[StrengthFixture],
    *,
    target_team: str,
    target: OutrightTarget,
    current_points: Mapping[str, int] | None = None,
    current_goal_diff: Mapping[str, int] | None = None,
    runs: int = DEFAULT_OUTRIGHT_RUNS,
    seed: int = DEFAULT_OUTRIGHT_SEED,
    top_n: int = 4,
    relegation_spots: int = 3,
) -> OutrightSimulationResult:
    """Vectorized seeded Poisson season MC over M2 ratings (G2 = Option A)."""
    if runs <= 0:
        raise ValueError(f"runs 须为正整数，收到 {runs}")
    if top_n <= 0 or relegation_spots <= 0:
        raise ValueError("top_n 与 relegation_spots 须为正整数")

    pts_map = current_points or {}
    gd_map = current_goal_diff or {}
    team_set = {target_team}
    team_set.update(pts_map.keys())
    team_set.update(gd_map.keys())
    for fx in remaining_fixtures:
        team_set.add(fx.home.team)
        team_set.add(fx.away.team)
    teams = sorted(team_set)
    n_teams = len(teams)
    team_idx = {name: i for i, name in enumerate(teams)}
    t_idx = team_idx[target_team]

    base_pts = np.array([int(pts_map.get(t, 0)) for t in teams], dtype=np.int32)
    base_gd = np.array([int(gd_map.get(t, 0)) for t in teams], dtype=np.int32)
    points = np.broadcast_to(base_pts[None, :], (runs, n_teams)).copy()
    gd = np.broadcast_to(base_gd[None, :], (runs, n_teams)).copy()

    rng = np.random.default_rng(seed)
    ordered_fixtures = sorted(remaining_fixtures, key=lambda f: (f.kickoff, f.sid))
    for fx in ordered_fixtures:
        pred = model.predict(fx)
        g_h = rng.poisson(pred.home, size=runs).astype(np.int32)
        g_a = rng.poisson(pred.away, size=runs).astype(np.int32)
        hi = team_idx[fx.home.team]
        ai = team_idx[fx.away.team]
        home_win = g_h > g_a
        away_win = g_a > g_h
        draw = g_h == g_a
        points[:, hi] += 3 * home_win + draw
        points[:, ai] += 3 * away_win + draw
        diff = g_h - g_a
        gd[:, hi] += diff
        gd[:, ai] -= diff

    tie_break = rng.random((runs, n_teams))
    score = points.astype(np.float64) * 1_000_000.0 + gd.astype(np.float64) * 100.0
    score += tie_break

    target_scores = score[:, [t_idx]]
    if target == "champion":
        hits = np.sum(score > target_scores, axis=1) == 0
    elif target == "top_4":
        hits = np.sum(score > target_scores, axis=1) < min(top_n, n_teams)
    else:
        hits = np.sum(score < target_scores, axis=1) < min(relegation_spots, n_teams)

    prob = float(np.mean(hits))
    ci_low, ci_high = _wilson_ci_95(prob, runs)
    return OutrightSimulationResult(
        target=target,
        team=target_team,
        prob_point=prob,
        ci_low=ci_low,
        ci_high=ci_high,
        runs=runs,
        seed=seed,
        comparable_to_90m_had=False,
        net_edge=None,
        scoring_eligible=False,
    )


def price_polymarket_derivative(  # noqa: PLR0913
    spec: DerivativeContractSpec,
    *,
    score_matrix: ScoreMatrix | None = None,
    vwap_price: float | None = None,
    fee_rate: float = 0.0,
    gamma_et: float = DEFAULT_GAMMA_ET,
    gamma_et_ci: tuple[float, float] = DEFAULT_GAMMA_ET_CI,
    penalty_strength_s: float = 0.0,
    outright_result: OutrightSimulationResult | None = None,
) -> DerivativePricingResult:
    """Price a parsed non-``90m_3way`` derivative contract strictly under Rule R6."""
    eff_fee = max(0.0, fee_rate)
    if spec.semantics == "outright":
        # G2 = Option A: outright stays diagnostic-only; never emit net_edge or score.
        return DerivativePricingResult(
            semantics="outright",
            comparable_to_90m_had=False,
            rules_hash=spec.rules_hash,
            line=None,
            push_rule=None,
            fair_contract_prob=(
                outright_result.prob_point if outright_result is not None else None
            ),
            fair_prob_ci=(
                (outright_result.ci_low, outright_result.ci_high)
                if outright_result is not None
                else None
            ),
            p_win=None,
            p_push=None,
            p_lose=None,
            net_edge=None,
            scoring_eligible=False,
        )
    if spec.semantics not in {"ou_90m", "ah_90m", "to_advance"}:
        return _fail_closed_result(spec)
    if score_matrix is None:
        return _fail_closed_result(spec, "missing_score_matrix")
    if spec.semantics == "ou_90m":
        return _price_ou_90m(spec, score_matrix, vwap_price, eff_fee)
    if spec.semantics == "ah_90m":
        return _price_ah_90m(spec, score_matrix, vwap_price, eff_fee)
    return _price_to_advance(
        spec,
        score_matrix,
        vwap_price,
        eff_fee,
        gamma_et=gamma_et,
        gamma_et_ci=gamma_et_ci,
        penalty_strength_s=penalty_strength_s,
    )
