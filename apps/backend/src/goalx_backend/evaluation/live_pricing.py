"""
Live PricingKernel orchestration for ``/today`` and ``/{fixture_id}/research``.

Connects data-owned strict-PIT DuckDB reads (``data.kernel_reads``) with the
pure domain math kernel (``modelling.pricing_kernel``) and admission gate
(``betting.pricing_gate``). Zero SQL lives in this module.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from goalx_backend.betting.pricing_gate import (
    SelectionCandidate,
    compute_ev_lower,
    evaluate_selection_admission,
)
from goalx_backend.data import (
    fixtures as fx_store,
)
from goalx_backend.data import (
    kernel_reads,
    mapping,
    quote_evidence,
    sale_clock,
    today,
)
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.data.today import (
    EvIntervalView,
    HhadCrossLineView,
    TodayFixtureView,
    TrajectoryPointView,
)
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling.pricing_kernel import (
    DEFAULT_K_CONSERVATIVE,
    Book1X2Quote,
    BookLineQuote,
    FundamentalResidualInput,
    MarketQuotesBundle,
    PricingKernelResult,
    market_sigma,
    solve_pricing_kernel,
)

_CROSS_LINE_DIFF_MIN = 0.15
_CROSS_LINE_DIFF_MAX = 0.85
_TRAJECTORY_MAX_POINTS = 48
_RESEARCH_TIMELINE_MAX_POINTS = 120
_WEATHER_RAIN_TAU_DELTA = -0.08
_WEATHER_WIND_TAU_DELTA = -0.05
_ADVERSE_DRIFT_THRESHOLD = 0.03
_ADVERSE_MIN_STALE_MINUTES = 15


class ResearchViewTarget[TLab, TTimeline, TAnchor, TCard](Protocol):
    """Structural contract for ``api.fixtures.FixtureResearchView``."""

    fixture_id: int
    home_team: str
    away_team: str
    kickoff_utc: str
    timeline: list[TTimeline]
    timeline_anchors: list[TAnchor]
    kernel_lab: TLab | None
    half_npxg_card: TCard


@dataclass(frozen=True)
class ResearchViewBuilders[TLab, TStep, TTimeline, TAnchor, TCard, TLineup]:
    """Typed Pydantic view constructors injected from ``api.fixtures``."""

    lab: Callable[..., TLab]
    step: Callable[..., TStep]
    timeline: Callable[..., TTimeline]
    anchor: Callable[..., TAnchor]
    half_card: Callable[..., TCard]
    lineup: Callable[..., TLineup]


@dataclass(frozen=True)
class _EvIntervalContext:
    fixture_id: int
    as_of_utc: datetime
    salestop_utc: datetime | None
    had_odds: dict[str, float | None]
    hhad_goal_line: float | None
    hhad_odds: dict[str, tuple[float, str]]
    adverse_drift: float | None
    drift_sel: str | None
    is_open: bool
    competition_tier: CompetitionLiquidityTier = "tier1"


def _parse_utc(raw: str | datetime) -> datetime:
    if isinstance(raw, datetime):
        return (
            raw.astimezone(UTC) if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
        )
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return (
        parsed.astimezone(UTC)
        if parsed.tzinfo is not None
        else parsed.replace(tzinfo=UTC)
    )


def _salestop_from_kickoff(kickoff_utc: str) -> datetime | None:
    ko = fx_store.kickoff_to_utc(kickoff_utc)
    if ko is None:
        return None
    stop_ms = sale_clock.sale_stop_ms(int(ko.timestamp() * 1000.0))
    return datetime.fromtimestamp(stop_ms / 1000.0, tz=UTC)


def build_market_bundle(
    fixture_key: str,
    inputs: kernel_reads.KernelMarketInputs,
    *,
    decision_clock: datetime,
    salestop_utc: datetime | None = None,
    competition_tier: CompetitionLiquidityTier = "tier1",
    kickoff_utc: datetime | None = None,
) -> MarketQuotesBundle:
    """Convert ``kernel_reads.KernelMarketInputs`` into a ``MarketQuotesBundle``."""
    return MarketQuotesBundle(
        fixture_key=fixture_key,
        decision_clock=decision_clock,
        salestop_utc=salestop_utc,
        competition_tier=competition_tier,
        kickoff_utc=kickoff_utc,
        quotes_1x2=tuple(
            Book1X2Quote(
                bookmaker_id=q.bookmaker_id,
                home_odds=q.home_odds,
                draw_odds=q.draw_odds,
                away_odds=q.away_odds,
                observed_at=q.observed_at,
            )
            for q in inputs.quotes_1x2
        ),
        quotes_ah=tuple(
            BookLineQuote(
                bookmaker_id=q.bookmaker_id,
                line=q.line,
                side_a_odds=q.side_a_odds,
                side_b_odds=q.side_b_odds,
                observed_at=q.observed_at,
            )
            for q in inputs.quotes_ah
        ),
        quotes_ou=tuple(
            BookLineQuote(
                bookmaker_id=q.bookmaker_id,
                line=q.line,
                side_a_odds=q.side_a_odds,
                side_b_odds=q.side_b_odds,
                observed_at=q.observed_at,
            )
            for q in inputs.quotes_ou
        ),
    )


def _sharp_ah_reference_line(
    inputs: kernel_reads.KernelMarketInputs,
) -> float | None:
    """Select Pinnacle (47) -> Crown (3) -> median AH line (in kernel sign)."""
    pin = [q.line for q in inputs.quotes_ah if q.bookmaker_id.endswith(":47")]
    if pin:
        return round(sorted(pin)[len(pin) // 2], 2)
    crown = [q.line for q in inputs.quotes_ah if q.bookmaker_id.endswith(":3")]
    if crown:
        return round(sorted(crown)[len(crown) // 2], 2)
    if inputs.quotes_ah:
        all_lines = sorted(q.line for q in inputs.quotes_ah)
        return round(all_lines[len(all_lines) // 2], 2)
    return None


def _adverse_trap_from_row(row: TodayFixtureView) -> tuple[bool, float | None]:
    sl = row.stale_line
    if sl is None or sl.drift is None:
        return False, None
    is_trap = (
        sl.drift <= -_ADVERSE_DRIFT_THRESHOLD
        and sl.minutes_since_move >= _ADVERSE_MIN_STALE_MINUTES
    )
    return is_trap, sl.drift


def _jc_selection_prob_events(
    jc_history: Sequence[sqlite3.Row],
    *,
    selection: str = "h",
    as_of_utc: datetime,
    since_utc: datetime | None = None,
) -> list[tuple[datetime, float]]:
    events: list[tuple[datetime, float]] = []
    for row in jc_history:
        if str(row["selection_code"]) != selection:
            continue
        odds_val = float(row["odds"])
        if not math.isfinite(odds_val) or odds_val <= 1.0:
            continue
        obs_str = str(row["observed_at"] or row["captured_at"])
        obs_dt = fx_store.kickoff_to_utc(obs_str)
        if obs_dt is None or obs_dt > as_of_utc:
            continue
        if since_utc is not None and obs_dt < since_utc:
            continue
        events.append((obs_dt, round(1.0 / odds_val, 4)))
    return events


def _jc_home_prob_events(
    jc_history: Sequence[sqlite3.Row],
    *,
    as_of_utc: datetime,
    since_utc: datetime | None = None,
) -> list[tuple[datetime, float]]:
    return _jc_selection_prob_events(
        jc_history, selection="h", as_of_utc=as_of_utc, since_utc=since_utc
    )


def _sharp_tick_prob(
    tick: kernel_reads.SharpTimelineTick, selection: str
) -> float | None:
    if selection == "d":
        return tick.draw_prob
    if selection == "a":
        return tick.away_prob
    return tick.home_prob


def _merge_trajectory_24h(
    sharp_ticks: Sequence[kernel_reads.SharpTimelineTick],
    jc_history: Sequence[sqlite3.Row],
    *,
    as_of_utc: datetime,
    selection: str = "h",
) -> list[TrajectoryPointView]:
    events: list[tuple[datetime, float | None, float | None]] = [
        (tick.at, sp, None)
        for tick in sharp_ticks
        if tick.kind in ("pinnacle_1x2", "crown_1x2")
        and (sp := _sharp_tick_prob(tick, selection)) is not None
    ]
    for obs_dt, prob in _jc_selection_prob_events(
        jc_history,
        selection=selection,
        as_of_utc=as_of_utc,
        since_utc=as_of_utc - timedelta(hours=24),
    ):
        events.append((obs_dt, None, prob))
    if not events:
        return []
    events.sort(key=lambda item: item[0])
    last_sharp: float | None = None
    last_jc: float | None = None
    merged: list[TrajectoryPointView] = []
    for dt, sp, jp in events:
        last_sharp = sp if sp is not None else last_sharp
        last_jc = jp if jp is not None else last_jc
        merged.append(
            TrajectoryPointView(
                t=dt.isoformat(timespec="seconds"),
                sharp_prob=last_sharp,
                jc_prob=last_jc,
            )
        )
    return today.downsample_evenly(merged, _TRAJECTORY_MAX_POINTS)


def _best_hhad_cross_line(
    kernel: PricingKernelResult,
    *,
    goal_line: float,
    hhad_odds: dict[str, tuple[float, str]],
    sharp_ah_line: float | None,
) -> HhadCrossLineView | None:
    probs = kernel.matrix.hhad(goal_line)
    sigma = market_sigma(kernel.sigma_p, "hhad")
    triple = today.SelectionTriple(
        **{s: hhad_odds.get(s, (None,))[0] for s in SELECTIONS}
    )
    best_sel: str | None = None
    best_ev_lo: float | None = None
    best_ev_hi: float | None = None
    best_p: float | None = None
    for sel in SELECTIONS:
        entry = hhad_odds.get(sel)
        if entry is None or entry[0] <= 1.0:
            continue
        p_pt = float(probs[sel])
        _, _, ev_lo = compute_ev_lower(p_pt, sigma, entry[0], k=DEFAULT_K_CONSERVATIVE)
        ev_hi = min(1.0, p_pt + DEFAULT_K_CONSERVATIVE * sigma) * entry[0] - 1.0
        if best_ev_lo is None or ev_lo > best_ev_lo:
            best_sel = sel
            best_ev_lo = ev_lo
            best_ev_hi = ev_hi
            best_p = p_pt
    cross_window = (
        sharp_ah_line is not None
        and best_ev_lo is not None
        and best_ev_lo > 0.0
        and _CROSS_LINE_DIFF_MIN
        <= abs(sharp_ah_line - goal_line)
        <= _CROSS_LINE_DIFF_MAX
    )
    return HhadCrossLineView(
        goal_line=goal_line,
        jc_odds=triple,
        sharp_ah_line=sharp_ah_line,
        sharp_anchor_tier=kernel.anchor_tier,
        cross_line_window=cross_window,
        best_selection=best_sel.upper() if best_sel is not None else None,
        p_point=round(best_p, 4) if best_p is not None else None,
        sigma_p=round(sigma, 4),
        ev_lower=round(best_ev_lo, 4) if best_ev_lo is not None else None,
        ev_upper=round(best_ev_hi, 4) if best_ev_hi is not None else None,
    )


def _best_ev_interval(
    kernel: PricingKernelResult,
    ctx: _EvIntervalContext,
) -> EvIntervalView | None:
    best_view: EvIntervalView | None = None
    candidates: list[tuple[str, str, float, float, float | None]] = []
    had_probs = kernel.matrix.had()
    for sel in SELECTIONS:
        odds_val = ctx.had_odds.get(sel)
        if odds_val is not None and odds_val > 1.0:
            candidates.append(("had", sel, odds_val, float(had_probs[sel]), None))
    if ctx.hhad_goal_line is not None:
        hhad_probs = kernel.matrix.hhad(ctx.hhad_goal_line)
        for sel in SELECTIONS:
            entry = ctx.hhad_odds.get(sel)
            if entry is not None and entry[0] > 1.0:
                candidates.append(
                    ("hhad", sel, entry[0], float(hhad_probs[sel]), ctx.hhad_goal_line)
                )
    for market_code, sel, odds_val, p_pt, gl in candidates:
        sigma = market_sigma(kernel.sigma_p, market_code)
        drift_for_sel = ctx.adverse_drift if ctx.drift_sel == sel else None
        decision = evaluate_selection_admission(
            SelectionCandidate(
                fixture_id=str(ctx.fixture_id),
                market_code=market_code,
                selection_code=sel,
                odds=odds_val,
                p_point=p_pt,
                sigma_p=sigma,
                decision_clock=ctx.as_of_utc,
                quote_observed_at=kernel.effective_cutoff,
                salestop_utc=ctx.salestop_utc,
                sharp_quote_age_minutes=kernel.max_quote_age_minutes,
                anchor_tier=kernel.anchor_tier,
                is_open=ctx.is_open,
                identity_confirmed=True,
                sharp_prob_drift=drift_for_sel,
                goal_line=gl,
                competition_tier=ctx.competition_tier,
            ),
            k=DEFAULT_K_CONSERVATIVE,
        )
        ev_upper = min(1.0, p_pt + DEFAULT_K_CONSERVATIVE * sigma) * odds_val - 1.0
        view = EvIntervalView(
            selection=sel,
            market_code=market_code,
            ev_point=round(decision.ev_point, 4),
            ev_lower=round(decision.ev_lower, 4),
            ev_upper=round(ev_upper, 4),
            sigma_p=round(sigma, 4),
            eligible=decision.admitted,
            adverse_selection_trap=decision.adverse_selection_flag,
            reject_reason=(decision.reason_codes[0] if decision.reason_codes else None),
        )
        if best_view is None or view.ev_lower > best_view.ev_lower:
            best_view = view
    return best_view


def enrich_today_fixtures_with_kernel(  # noqa: C901, PLR0912, PLR0915
    conn: sqlite3.Connection,
    duck_con: kernel_reads.DuckCon | None,
    rows: list[TodayFixtureView],
    *,
    as_of: datetime | str,
) -> None:
    """Enrich ``TodayFixtureView`` rows with PricingKernel and 24h trajectory."""
    if not rows:
        return
    as_of_utc = _parse_utc(as_of)
    as_of_iso = as_of_utc.isoformat(timespec="seconds")
    sid_by_fx: dict[int, str | None] = {}
    cuts: dict[str, datetime] = {}
    for row in rows:
        stop = _salestop_from_kickoff(row.kickoff_utc)
        if stop is None:
            continue
        cut = min(as_of_utc, stop)
        sid = mapping.srct_sid_for_fixture_strict(
            conn, row.fixture_id, as_of=cut.isoformat()
        )
        sid_by_fx[row.fixture_id] = sid
        if sid:
            cuts[sid] = min(cut, cuts.get(sid, cut))
    sids = sorted({s for s in sid_by_fx.values() if s})
    if not sids:
        return

    seasons = quote_evidence.candidate_seasons_for_kickoffs(
        [row.kickoff_utc for row in rows], as_of_iso=as_of_iso
    )
    markets_bulk = kernel_reads.fetch_kernel_market_inputs_bulk(
        duck_con, sids, as_of_utc=as_of_utc, seasons=seasons, cutoff_by_sid=cuts
    )
    intraday = kernel_reads.decision_market_inputs(
        conn, {fid: cuts[s] for fid, s in sid_by_fx.items() if s}
    )
    trajs_bulk = kernel_reads.fetch_sharp_trajectories_bulk(
        duck_con,
        sids,
        as_of_utc=as_of_utc,
        since_utc=as_of_utc - timedelta(hours=24),
        seasons=seasons,
        cutoff_by_sid=cuts,
    )
    confirmed_sids = kernel_reads.fetch_lineup_confirmed_sids_bulk(
        duck_con, sids, as_of_utc=as_of_utc
    )
    for row in rows:
        sid = sid_by_fx.get(row.fixture_id)
        if sid is None:
            continue
        if sid in confirmed_sids:
            row.lineup_confirmed = True
        jc_hist = fx_store.odds_history(conn, row.fixture_id, "had", source="sporttery")
        row.trajectory_24h = _merge_trajectory_24h(
            trajs_bulk.get(sid, ()), jc_hist, as_of_utc=cuts[sid]
        )
        inputs = intraday.get(row.fixture_id, markets_bulk.get(sid))
        if inputs is None:
            continue
        salestop_utc = _salestop_from_kickoff(row.kickoff_utc)
        ko_utc = fx_store.kickoff_to_utc(row.kickoff_utc)
        comp_tier = classify_competition_liquidity_tier(row.competition, row.tier)
        row.competition_liquidity_tier = comp_tier
        kernel = solve_pricing_kernel(
            build_market_bundle(
                str(row.fixture_id),
                inputs,
                decision_clock=as_of_utc,
                salestop_utc=salestop_utc,
                competition_tier=comp_tier,
                kickoff_utc=ko_utc,
            ),
            allow_soft_fallback=True,
        )
        if kernel is None:
            continue
        had_fair = kernel.matrix.had()
        row.fair_prob = today.SelectionTriple(
            **{s: round(float(had_fair[s]), 4) for s in SELECTIONS}
        )
        row.anchor_tier = kernel.anchor_tier
        hhad_ev = fx_store.latest_odds_evidence_asof(
            conn, row.fixture_id, "hhad", as_of_iso, source="sporttery"
        )
        hhad_odds = fx_store.latest_odds_by_selection_asof(
            conn, row.fixture_id, "hhad", "sporttery", as_of_iso
        )
        goal_line = today.extract_goal_line(hhad_ev)
        sharp_ah_line = _sharp_ah_reference_line(inputs)
        if goal_line is not None and hhad_odds:
            row.hhad_cross_line = _best_hhad_cross_line(
                kernel,
                goal_line=goal_line,
                hhad_odds=hhad_odds,
                sharp_ah_line=sharp_ah_line,
            )
            if row.hhad_cross_line is not None and row.sporttery_listing is not None:
                row.sporttery_listing.hhad_goal_line = goal_line
                row.sporttery_listing.hhad_odds = row.hhad_cross_line.jc_odds
        _, drift = _adverse_trap_from_row(row)
        drift_sel = row.stale_line.drift_selection if row.stale_line else None
        is_open = (
            row.had_quote.sale_state == "on_sale"
            if row.had_quote is not None and row.had_quote.sale_state is not None
            else True
        )
        ev_iv = _best_ev_interval(
            kernel,
            _EvIntervalContext(
                fixture_id=row.fixture_id,
                as_of_utc=as_of_utc,
                salestop_utc=salestop_utc,
                had_odds={"h": row.jc_odds.h, "d": row.jc_odds.d, "a": row.jc_odds.a},
                hhad_goal_line=goal_line,
                hhad_odds=hhad_odds,
                adverse_drift=drift,
                drift_sel=drift_sel,
                is_open=is_open,
                competition_tier=comp_tier,
            ),
        )
        if ev_iv is not None:
            row.ev_interval = ev_iv
            row.adverse_selection_trap = ev_iv.adverse_selection_trap
        # MD-03 / Ex-7: 24h 双轨火花线跟随头条候选方向（无候选回退 had/h）
        raw_sel = row.ev_interval.selection.lower() if row.ev_interval else "h"
        if raw_sel == "d":
            row.trajectory_selection = "d"
            traj_sel = "d"
        elif raw_sel == "a":
            row.trajectory_selection = "a"
            traj_sel = "a"
        else:
            row.trajectory_selection = "h"
            traj_sel = "h"
        raw_mkt = row.ev_interval.market_code.lower() if row.ev_interval else "had"
        if raw_mkt == "hhad":
            row.trajectory_market = "hhad"
            hhad_hist = fx_store.odds_history(
                conn, row.fixture_id, "hhad", source="sporttery"
            )
            row.trajectory_24h = _merge_trajectory_24h(
                (), hhad_hist, as_of_utc=as_of_utc, selection=traj_sel
            )
        else:
            row.trajectory_market = "had"
            if traj_sel != "h":
                row.trajectory_24h = _merge_trajectory_24h(
                    trajs_bulk.get(sid, ()),
                    jc_hist,
                    as_of_utc=as_of_utc,
                    selection=traj_sel,
                )


def _residual_from_deep_context(
    ctx: kernel_reads.DeepMatchContext,
) -> FundamentalResidualInput:
    delta_tau = 0.0
    if (
        ctx.effective_precipitation_mm is not None
        and ctx.effective_precipitation_mm >= 2.0  # noqa: PLR2004
    ):
        delta_tau += _WEATHER_RAIN_TAU_DELTA
    if (
        ctx.effective_wind_gusts_kmh is not None
        and ctx.effective_wind_gusts_kmh >= 35.0  # noqa: PLR2004
    ):
        delta_tau += _WEATHER_WIND_TAU_DELTA
    return FundamentalResidualInput(
        delta_s=0.0,
        delta_tau=delta_tau,
        source="weather" if delta_tau != 0.0 else "none",
    )


def _timeline_events(
    sharp_ticks: Sequence[kernel_reads.SharpTimelineTick],
    jc_history: Sequence[sqlite3.Row],
    as_of_utc: datetime,
) -> list[tuple[datetime, str, float]]:
    events: list[tuple[datetime, str, float]] = []
    for tick in sharp_ticks:
        if tick.kind == "pinnacle_1x2" and tick.home_prob is not None:
            events.append((tick.at, "pin", tick.home_prob))
        elif tick.kind == "crown_1x2" and tick.home_prob is not None:
            events.append((tick.at, "crown", tick.home_prob))
        elif tick.kind in ("pinnacle_ah", "crown_ah") and tick.ah_line is not None:
            events.append((tick.at, "ah", tick.ah_line))
    events.extend(
        (dt, "jc", prob)
        for dt, prob in _jc_home_prob_events(jc_history, as_of_utc=as_of_utc)
    )
    events.sort(key=lambda item: item[0])
    return events


def _merge_research_timeline[TTimeline](
    sharp_ticks: Sequence[kernel_reads.SharpTimelineTick],
    jc_history: Sequence[sqlite3.Row],
    *,
    as_of_utc: datetime,
    timeline_cls: Callable[..., TTimeline],
) -> list[TTimeline]:
    events = _timeline_events(sharp_ticks, jc_history, as_of_utc)
    if not events:
        return []
    state: dict[str, float | None] = {
        "pin": None,
        "crown": None,
        "jc": None,
        "ah": None,
    }
    merged: list[TTimeline] = []
    for dt, kind, val in events:
        state[kind] = val
        merged.append(
            timeline_cls(
                captured_at=dt.isoformat(timespec="seconds"),
                pinnacle_prob=state["pin"],
                crown_prob=state["crown"],
                jc_prob=state["jc"],
                sharp_ah_line=state["ah"],
            )
        )
    return today.downsample_evenly(merged, _RESEARCH_TIMELINE_MAX_POINTS)


def _build_kernel_lab_view[TLab, TStep](
    kernel: PricingKernelResult,
    *,
    hhad_goal_line: float | None,
    lab_cls: Callable[..., TLab],
    step_cls: Callable[..., TStep],
) -> TLab:
    size = len(kernel.matrix.grid)
    grid_7x7 = [
        [
            round(kernel.matrix.grid[h][a], 5)
            for a in range(min(7, len(kernel.matrix.grid[h])))
        ]
        for h in range(min(7, size))
    ]
    raw_margins: dict[str, float] = {str(d): 0.0 for d in range(-4, 5)}
    for h in range(size):
        for a in range(len(kernel.matrix.grid[h])):
            diff = max(-4, min(4, h - a))
            raw_margins[str(diff)] += kernel.matrix.grid[h][a]
    margins = {k: round(v, 5) for k, v in raw_margins.items()}
    base_s = round(kernel.s - kernel.applied_delta_s, 4)
    base_tau = round(kernel.tau - kernel.applied_delta_tau, 4)
    return lab_cls(
        lam_home=round(kernel.lam_home, 4),
        lam_away=round(kernel.lam_away, 4),
        rho=round(kernel.rho, 4),
        alpha_ht=round(kernel.alpha_ht, 4),
        ht_source=kernel.ht_source,
        sigma_p=round(kernel.sigma_p, 4),
        grid_7x7=grid_7x7,
        skellam_margins=margins,
        hhad_goal_line=hhad_goal_line,
        waterfall=[
            step_cls(
                label=f"市场隐含锚 ({kernel.anchor_tier})",
                delta_s=base_s,
                delta_tau=base_tau,
                kind="prior",
            ),
            step_cls(
                label="基本面残差",
                delta_s=0.0,
                delta_tau=0.0,
                kind="fundamental",
            ),
            step_cls(
                label="天气/阵容微调",
                delta_s=round(kernel.applied_delta_s, 4),
                delta_tau=round(kernel.applied_delta_tau, 4),
                kind="lineup_weather",
            ),
            step_cls(
                label="合计强度 (s, τ)",
                delta_s=round(kernel.s, 4),
                delta_tau=round(kernel.tau, 4),
                kind="total",
            ),
        ],
    )


def enrich_fixture_research_with_kernel[
    TLab,
    TStep,
    TTimeline,
    TAnchor,
    TCard,
    TLineup,
](
    conn: sqlite3.Connection,
    duck_con: kernel_reads.DuckCon | None,
    view: ResearchViewTarget[TLab, TTimeline, TAnchor, TCard],
    *,
    sid: str | None,
    as_of: datetime | str,
    builders: ResearchViewBuilders[TLab, TStep, TTimeline, TAnchor, TCard, TLineup],
) -> dict[str, float] | None:
    """Populate PricingKernel lab, half npxG card, and multi-market timeline."""
    salestop_utc = _salestop_from_kickoff(view.kickoff_utc)
    if salestop_utc is None:
        return None
    as_of_utc = min(_parse_utc(as_of), salestop_utc)
    as_of_iso = as_of_utc.isoformat(timespec="seconds")
    ko_utc = fx_store.kickoff_to_utc(view.kickoff_utc) or as_of_utc
    ctx = kernel_reads.fetch_deep_match_context(
        duck_con,
        sid=sid,
        fixture_key=str(view.fixture_id),
        home_names=[view.home_team],
        away_names=[view.away_team],
        kickoff_utc=ko_utc,
        as_of_utc=as_of_utc,
    )
    view.half_npxg_card = builders.half_card(
        home_h1_npxg=ctx.home_h1_npxg,
        home_h2_npxg=ctx.home_h2_npxg,
        away_h1_npxg=ctx.away_h1_npxg,
        away_h2_npxg=ctx.away_h2_npxg,
        home_red_minutes=ctx.home_red_minutes,
        away_red_minutes=ctx.away_red_minutes,
        lineup_value_drop_pct=ctx.lineup_value_drop_pct,
        lineup_status=ctx.lineup_status,
        home_lineup=[
            builders.lineup(
                name=p.name,
                expected_value_eur=p.expected_value_eur,
                position=p.position,
                is_starter=p.is_starter,
            )
            for p in ctx.home_lineup
        ],
        away_lineup=[
            builders.lineup(
                name=p.name,
                expected_value_eur=p.expected_value_eur,
                position=p.position,
                is_starter=p.is_starter,
            )
            for p in ctx.away_lineup
        ],
        injuries=list(ctx.injuries),
        weather_summary=ctx.weather_summary,
    )
    if ctx.injuries:
        view.timeline_anchors.append(
            builders.anchor(
                at=as_of_iso,
                label=f"伤停 {len(ctx.injuries)} 人",
                kind="injury_alert",
            )
        )
    if (
        sid is None
        or mapping.srct_sid_for_fixture_strict(conn, view.fixture_id, as_of=as_of_iso)
        != sid
    ):
        return None
    sharp_ticks = kernel_reads.fetch_sharp_trajectories_bulk(
        duck_con, [sid], as_of_utc=as_of_utc
    ).get(sid, ())
    jc_hist = fx_store.odds_history(conn, view.fixture_id, "had", source="sporttery")
    merged_tl = _merge_research_timeline(
        sharp_ticks, jc_hist, as_of_utc=as_of_utc, timeline_cls=builders.timeline
    )
    if merged_tl:
        view.timeline = merged_tl
    inputs = kernel_reads.decision_market_inputs(
        conn, {view.fixture_id: as_of_utc}
    ).get(view.fixture_id)
    if inputs is None:
        inputs = kernel_reads.fetch_kernel_market_inputs_bulk(
            duck_con, [sid], as_of_utc=as_of_utc
        ).get(sid)
    if inputs is None:
        return None
    kernel = solve_pricing_kernel(
        build_market_bundle(
            str(view.fixture_id),
            inputs,
            decision_clock=as_of_utc,
            salestop_utc=salestop_utc,
        ),
        residual=_residual_from_deep_context(ctx),
    )
    if kernel is None:
        return None
    hhad_ev = fx_store.latest_odds_evidence_asof(
        conn, view.fixture_id, "hhad", as_of_iso, source="sporttery"
    )
    view.kernel_lab = _build_kernel_lab_view(
        kernel,
        hhad_goal_line=today.extract_goal_line(hhad_ev),
        lab_cls=builders.lab,
        step_cls=builders.step,
    )
    return dict(kernel.matrix.had())


__all__ = [
    "ResearchViewBuilders",
    "ResearchViewTarget",
    "build_market_bundle",
    "enrich_fixture_research_with_kernel",
    "enrich_today_fixtures_with_kernel",
]
