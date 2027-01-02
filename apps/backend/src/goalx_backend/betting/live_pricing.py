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
from pathlib import Path
from typing import Protocol

from goalx_backend import odds_math as om
from goalx_backend.betting import decision, saleable
from goalx_backend.betting.decision import build_market_bundle
from goalx_backend.data import (
    decision_supply as supply,
)
from goalx_backend.data import (
    fixtures as fx_store,
)
from goalx_backend.data import (
    kernel_reads,
    mapping,
    ops_alerts,
    quote_evidence,
    sale_clock,
    today,
)
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import (
    CanonicalSelectionValuation as Priced,
)
from goalx_backend.data.selection import (
    DiagnosticMarketReference,
    Market,
    Selection,
    Unpriced,
)
from goalx_backend.data.today import (
    EvIntervalView,
    HhadCrossLineView,
    TodayFixtureView,
    TrajectoryPointView,
)
from goalx_backend.markets import SELECTIONS
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
    PricingKernelResult,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix

_CROSS_LINE_DIFF_MIN = 0.15
_CROSS_LINE_DIFF_MAX = 0.85
_TRAJECTORY_MAX_POINTS = 48
_RESEARCH_TIMELINE_MAX_POINTS = 120
PROPLINE_OUTAGE_BLOCKING_REASON = "srct_outage_propline_reference"


class ResearchViewTarget[TLab, TTimeline, TAnchor, TCard](Protocol):
    """Structural contract for ``api.fixtures.FixtureResearchView``."""

    fixture_id: int
    competition_liquidity_tier: CompetitionLiquidityTier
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
    valuations: list[Selection],
) -> HhadCrossLineView:
    triple = today.SelectionTriple(
        **{s: hhad_odds.get(s, (None,))[0] for s in SELECTIONS}
    )
    best = max(
        (
            v
            for v in valuations
            if isinstance(v, Priced)
            and v.market_code == "hhad"
            and v.goal_line == goal_line
            and v.selection_code in hhad_odds
            and hhad_odds[v.selection_code][0] == v.quoted_odds
        ),
        key=lambda v: (not v.reasons, v.ev_lower),
        default=None,
    )
    return HhadCrossLineView(
        goal_line=goal_line,
        jc_odds=triple,
        sharp_ah_line=sharp_ah_line,
        sharp_anchor_tier=kernel.anchor_tier,
        cross_line_window=bool(
            best
            and not best.reasons
            and sharp_ah_line is not None
            and _CROSS_LINE_DIFF_MIN
            <= abs(sharp_ah_line - goal_line)
            <= _CROSS_LINE_DIFF_MAX
        ),
        best_selection=best.selection_code.upper() if best else None,
        p_point=best.p_hat if best else None,
        sigma_p=best.sigma_p if best else None,
        ev_lower=best.ev_lower if best else None,
        ev_upper=best.ev_upper if best else None,
    )


def _attach_valuations(row: TodayFixtureView, values: list[Selection]) -> None:
    row.valuations = values
    # Consensus/model marks remain in the diagnostic views, never the decision EV.
    current = {"h": row.jc_odds.h, "d": row.jc_odds.d, "a": row.jc_odds.a}
    had = {
        v.selection_code: v.ev_lower
        for v in values
        if isinstance(v, Priced)
        and v.market_code == "had"
        and v.goal_line is None
        and v.quoted_odds == current.get(v.selection_code)
    }
    row.ev = (
        today.SelectionTriple(**{s: had.get(s) for s in SELECTIONS}) if had else None
    )
    row.ev_interval = None
    best = max(
        (
            v
            for v in values
            if isinstance(v, Priced) and v.market_code in {"had", "hhad"}
        ),
        key=lambda v: (not v.reasons, v.ev_lower),
        default=None,
    )
    if best:
        trap = "adverse_selection_stale_trap" in best.reasons
        row.ev_interval = EvIntervalView(
            selection=best.selection_code,
            market_code=best.market_code,
            ev_point=best.ev_point,
            ev_lower=best.ev_lower,
            ev_upper=best.ev_upper,
            sigma_p=best.sigma_p,
            eligible=not best.reasons,
            adverse_selection_trap=trap,
            reject_reason=best.reasons[0] if best.reasons else None,
        )
        row.adverse_selection_trap = trap


def enrich_today_fixtures_with_kernel(  # noqa: C901, PLR0912, PLR0913, PLR0915
    conn: sqlite3.Connection,
    duck_con: kernel_reads.DuckCon | None,
    rows: list[TodayFixtureView],
    *,
    as_of: datetime | str,
    include_unknown: bool = False,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
    raw_root: Path | None = None,
    record_outage_alerts: bool = True,
) -> None:
    """Enrich ``TodayFixtureView`` rows with PricingKernel and 24h trajectory."""
    if not rows:
        return
    as_of_utc = _parse_utc(as_of)
    as_of_iso = as_of_utc.isoformat(timespec="seconds")
    fids = [row.fixture_id for row in rows]
    book = (
        decision.read_book(conn, as_of_utc, fids, loaded_calibration=loaded_calibration)
        if loaded_calibration is not None
        else decision.read_book(conn, as_of_utc, fids)
    )
    values = decision.by_fixture(book)
    ref_by_fid: dict[int, decision.Reference] = {}
    for (fid, _mkt, _sel), entry in book.items():
        if entry.reference is not None and fid not in ref_by_fid:
            ref_by_fid[fid] = entry.reference
    for row in rows:
        row.lineup_confirmed = False
        _attach_valuations(row, values.get(row.fixture_id, []))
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
        for row in rows:
            attach_propline_outage_diagnostic(
                conn,
                row,
                as_of_utc=as_of_utc,
                salestop_utc=_salestop_from_kickoff(row.kickoff_utc),
                raw_root=raw_root,
                record_alert=record_outage_alerts,
            )
        return

    seasons = quote_evidence.candidate_seasons_for_kickoffs(
        [row.kickoff_utc for row in rows],
        as_of_iso=as_of_iso,
        include_unknown=include_unknown,
    )
    markets_bulk = kernel_reads.fetch_kernel_market_inputs_bulk(
        duck_con, sids, as_of_utc=as_of_utc, seasons=seasons, cutoff_by_sid=cuts
    )
    # Reuse decision.read_book's Reference.kernel & Reference.pages instead of
    # re-calling decision_supply.latest and re-solving a 3rd time.
    missing_decision_cuts = {
        fid: cuts[s]
        for fid, s in sid_by_fx.items()
        if s and (fid not in ref_by_fid or ref_by_fid[fid].kernel is None)
    }
    intraday = (
        kernel_reads.decision_market_inputs(conn, missing_decision_cuts)
        if missing_decision_cuts
        else {}
    )
    hist_bulk = fx_store.odds_history_bulk(
        conn, fids, ["had", "hhad"], source="sporttery"
    )
    hhad_ev_bulk = fx_store.latest_odds_evidence_asof_bulk(
        conn, fids, ["hhad"], as_of_iso, source="sporttery"
    )
    trajs_bulk = kernel_reads.fetch_sharp_trajectories_bulk(
        duck_con,
        sids,
        as_of_utc=as_of_utc,
        since_utc=as_of_utc - timedelta(hours=24),
        seasons=seasons,
        cutoff_by_sid=cuts,
    )
    times = {
        s: fx_store.kickoff_to_utc(r.kickoff_utc)
        for r in rows
        if (s := sid_by_fx.get(r.fixture_id))
    }
    confirmed_sids = kernel_reads.fetch_lineup_confirmed_sids_bulk(
        duck_con, sids, as_of_utc=as_of_utc, cutoff_by_sid=cuts, kickoff_by_sid=times
    )
    for row in rows:
        sid = sid_by_fx.get(row.fixture_id)
        if sid is None:
            attach_propline_outage_diagnostic(
                conn,
                row,
                as_of_utc=as_of_utc,
                salestop_utc=_salestop_from_kickoff(row.kickoff_utc),
                raw_root=raw_root,
                record_alert=record_outage_alerts,
            )
            continue
        if sid in confirmed_sids:
            row.lineup_confirmed = True
        jc_hist = hist_bulk.get((row.fixture_id, "had"), [])
        row.trajectory_24h = _merge_trajectory_24h(
            trajs_bulk.get(sid, ()), jc_hist, as_of_utc=cuts[sid]
        )
        ref = ref_by_fid.get(row.fixture_id)
        reused_kernel = ref.kernel if ref is not None else None
        if ref is not None and reused_kernel is not None:
            inputs = (
                kernel_reads.from_pages({row.fixture_id: ref.pages}).get(row.fixture_id)
                if ref.pages
                else None
            ) or markets_bulk.get(sid)
            kernel = reused_kernel
        else:
            inputs = intraday.get(row.fixture_id, markets_bulk.get(sid))
            if inputs is None:
                attach_propline_outage_diagnostic(
                    conn,
                    row,
                    as_of_utc=as_of_utc,
                    salestop_utc=_salestop_from_kickoff(row.kickoff_utc),
                    raw_root=raw_root,
                    record_alert=record_outage_alerts,
                )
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
                    league=row.competition,
                ),
                allow_soft_fallback=True,
            )
            if kernel is None:
                attach_propline_outage_diagnostic(
                    conn,
                    row,
                    as_of_utc=as_of_utc,
                    salestop_utc=salestop_utc,
                    raw_root=raw_root,
                    record_alert=record_outage_alerts,
                )
                continue
        comp_tier = classify_competition_liquidity_tier(row.competition, row.tier)
        row.competition_liquidity_tier = comp_tier
        had_fair = kernel.matrix.had()
        row.fair_prob = today.SelectionTriple(
            **{s: round(float(had_fair[s]), 4) for s in SELECTIONS}
        )
        row.anchor_tier = kernel.anchor_tier
        hhad_ev = hhad_ev_bulk.get((row.fixture_id, "hhad"), {})
        hhad_odds = {
            sel: (float(ev_row["odds"]), str(ev_row["seen_at"]))
            for sel, ev_row in hhad_ev.items()
        }
        goal_line = today.extract_goal_line(hhad_ev)
        sharp_ah_line = _sharp_ah_reference_line(inputs) if inputs is not None else None
        _attach_diagnostic_references(
            row,
            kernel=kernel,
            ref=ref,
            inputs=inputs,
            hhad_goal_line=goal_line,
            hhad_odds=hhad_odds,
            as_of_utc=as_of_utc,
            salestop_utc=_salestop_from_kickoff(row.kickoff_utc),
        )
        # Intraday stale outage failover (G1-A): if Source T has only stale/non-sharp
        # quotes (<24h early quote solved a stale kernel) and zero Priced selections,
        # override stale Source T HAD diagnostic with fresh raw-verified PropLine ref.
        row_salestop = _salestop_from_kickoff(row.kickoff_utc)
        if (
            (row_salestop is None or as_of_utc <= row_salestop)
            and not any(isinstance(v, Priced) for v in row.valuations)
            and (
                kernel.anchor_tier in ("none", "soft_only")
                or kernel.max_quote_age_minutes * 60.0
                > supply.MAX_QUOTE_AGE.total_seconds()
            )
        ):
            attach_propline_outage_diagnostic(
                conn,
                row,
                as_of_utc=as_of_utc,
                salestop_utc=row_salestop,
                raw_root=raw_root,
                record_alert=record_outage_alerts,
            )
        if goal_line is not None and hhad_odds:
            row.hhad_cross_line = _best_hhad_cross_line(
                kernel,
                goal_line=goal_line,
                hhad_odds=hhad_odds,
                sharp_ah_line=sharp_ah_line,
                valuations=row.valuations,
            )
            if row.hhad_cross_line is not None and row.sporttery_listing is not None:
                row.sporttery_listing.hhad_goal_line = goal_line
                row.sporttery_listing.hhad_odds = row.hhad_cross_line.jc_odds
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
            hhad_hist = hist_bulk.get((row.fixture_id, "hhad"), [])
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


def _backfill_existing_diagnostics(
    row: TodayFixtureView,
    *,
    kernel: PricingKernelResult,
    hhad_goal_line: float | None,
    hhad_odds: dict[str, tuple[float, str]],
    had_prices: dict[str, float | None],
    anchor_books: int,
) -> None:
    updated: list[Selection] = []
    for val in row.valuations:
        if isinstance(val, Unpriced) and val.diagnostic_reference is None:
            price: float | None = None
            if val.market_code == "had":
                price = had_prices.get(val.selection_code)
            elif val.market_code == "hhad" and val.goal_line == hhad_goal_line:
                pair = hhad_odds.get(val.selection_code)
                price = pair[0] if pair is not None else None
            diag = decision.build_diagnostic_reference(
                kernel=kernel,
                market=val.market_code,
                code=val.selection_code,
                price=price,
                goal_line=val.goal_line,
                anchor_book_count=anchor_books,
                blocking_reason_code=val.reasons[-1] if val.reasons else "unpriced",
            )
            updated.append(val.model_copy(update={"diagnostic_reference": diag}))
        else:
            updated.append(val)
    row.valuations = updated


def _attach_diagnostic_references(  # noqa: PLR0913 - explicit diagnostic context
    row: TodayFixtureView,
    *,
    kernel: PricingKernelResult,
    ref: decision.Reference | None,
    inputs: kernel_reads.KernelMarketInputs | None,
    hhad_goal_line: float | None,
    hhad_odds: dict[str, tuple[float, str]],
    as_of_utc: datetime,
    salestop_utc: datetime | None,
) -> None:
    """Attach read-only ``DiagnosticMarketReference`` exclusively to ``Unpriced``."""
    anchor_books = (
        decision.anchor_book_count_from_pages(ref.pages)
        if ref is not None and ref.pages
        else (
            decision.anchor_book_count_from_inputs(inputs) if inputs is not None else 0
        )
    )
    had_prices: dict[str, float | None] = {
        "h": row.jc_odds.h,
        "d": row.jc_odds.d,
        "a": row.jc_odds.a,
    }
    if row.valuations:
        _backfill_existing_diagnostics(
            row,
            kernel=kernel,
            hhad_goal_line=hhad_goal_line,
            hhad_odds=hhad_odds,
            had_prices=had_prices,
            anchor_books=anchor_books,
        )
        return

    # Fallback when decision.read_book has no quote_observations receipt yet:
    # synthesize strictly Unpriced diagnostic rows so the desk stays observable
    # without masquerading as certified valuations or executable EV.
    fallback_rows: list[Selection] = []
    reason = "missing_official_receipt"
    effective_stop = salestop_utc if salestop_utc is not None else as_of_utc

    def _append_diag(
        market: Market, code: str, goal_line: float | None, price: float
    ) -> None:
        diag = decision.build_diagnostic_reference(
            kernel=kernel,
            market=market,
            code=code,
            price=price,
            goal_line=goal_line,
            anchor_book_count=anchor_books,
            blocking_reason_code=reason,
        )
        fallback_rows.append(
            Unpriced(
                status="unpriced",
                fixture_id=row.fixture_id,
                market_code=market,
                selection_code=code,
                goal_line=goal_line,
                valuation_id=(
                    f"diag:{row.fixture_id}:{market}:{code}:{goal_line}:{price}"
                ),
                quote_version="diagnostic-fallback",
                calibration_version=None,
                policy_version=saleable.STRICT.version,
                evidence_grade=EvidenceGrade.QUARANTINED,
                model_version=calibrated.MODEL,
                data_version="diagnostic-fallback",
                decision_cutoff_utc=as_of_utc,
                quote_published_at_utc=None,
                local_received_at_utc=as_of_utc,
                quote_confirmed_at_utc=None,
                reference_anchor_at_utc=None,
                effective_salestop_utc=effective_stop,
                reasons=(reason,),
                diagnostic_reference=diag,
            )
        )

    for sel in SELECTIONS:
        odd = had_prices.get(sel)
        if odd is not None and math.isfinite(odd) and odd > 1.0:
            _append_diag("had", sel, None, odd)
    if hhad_goal_line is not None and hhad_odds:
        for sel in SELECTIONS:
            pair = hhad_odds.get(sel)
            if pair is not None and math.isfinite(pair[0]) and pair[0] > 1.0:
                _append_diag("hhad", sel, hhad_goal_line, pair[0])
    row.valuations = fallback_rows


def _build_outage_diag(
    sel: str,
    odd: float | None,
    probs: dict[str, float],
) -> DiagnosticMarketReference:
    prob = probs.get(sel)
    prob_pt = (
        round(float(prob), 6)
        if prob is not None and math.isfinite(prob) and 0.0 < prob < 1.0
        else None
    )
    valid_odd = odd is not None and math.isfinite(odd) and odd > 1.0
    delta_pct = (
        round(prob_pt * odd - 1.0, 6)
        if prob_pt is not None and valid_odd and odd is not None
        else None
    )
    return DiagnosticMarketReference(
        scope="diagnostic_only_never_actionable",
        consensus_prob_point=prob_pt,
        raw_price_delta_pct=delta_pct,
        anchor_book_count=1,
        blocking_reason_code=PROPLINE_OUTAGE_BLOCKING_REASON,
        reference_source=quote_evidence.PROPLINE_PINNACLE_SOURCE,
        outage_alert=True,
    )


def _outage_fallback_valuations(
    fixture_id: int,
    had_prices: dict[str, float | None],
    probs: dict[str, float],
    *,
    as_of_utc: datetime,
    effective_stop: datetime,
) -> list[Selection]:
    fallback_rows: list[Selection] = []
    for sel in SELECTIONS:
        odd = had_prices.get(sel)
        if odd is None or not math.isfinite(odd) or odd <= 1.0:
            continue
        fallback_rows.append(
            Unpriced(
                status="unpriced",
                fixture_id=fixture_id,
                market_code="had",
                selection_code=sel,
                goal_line=None,
                valuation_id=f"outage:{fixture_id}:had:{sel}:{odd}",
                quote_version="propline-outage-diagnostic",
                calibration_version=None,
                policy_version=saleable.STRICT.version,
                evidence_grade=EvidenceGrade.QUARANTINED,
                model_version=calibrated.MODEL,
                data_version="propline-outage-diagnostic",
                decision_cutoff_utc=as_of_utc,
                quote_published_at_utc=None,
                local_received_at_utc=as_of_utc,
                quote_confirmed_at_utc=None,
                reference_anchor_at_utc=None,
                effective_salestop_utc=effective_stop,
                reasons=(PROPLINE_OUTAGE_BLOCKING_REASON,),
                diagnostic_reference=_build_outage_diag(sel, odd, probs),
            )
        )
    return fallback_rows


def attach_propline_outage_diagnostic(
    conn: sqlite3.Connection,
    row: TodayFixtureView,
    *,
    as_of_utc: datetime,
    salestop_utc: datetime | None = None,
    max_age_seconds: float = quote_evidence.EU_AGE_MAX_SECONDS,
    raw_root: Path | None = None,
    record_alert: bool = True,
) -> bool:
    """
    G1 Option A: keep main kernel strictly ``Unpriced`` with read-only PropLine ref.

    Fires only when an ``on_sale`` fixture has no priced ``CanonicalSelectionValuation``
    (Source T outage/stale) AND holds a fresh, pre-``SaleStop``
    (``<= min(as_of_utc, salestop_utc)``), verified two-sided signed
    ``propline:pinnacle`` 1X2 triplet. Live outage alerts are suppressed after
    ``SaleStop`` and on read-only historical ``as_of`` replays.
    """
    if row.had_quote is None or row.had_quote.sale_state != "on_sale":
        return False
    if any(isinstance(v, Priced) for v in row.valuations):
        return False
    cutoff_utc = min(as_of_utc, salestop_utc) if salestop_utc is not None else as_of_utc
    within_salestop = salestop_utc is None or as_of_utc <= salestop_utc
    should_record_alert = record_alert and within_salestop
    triplet = quote_evidence.propline_pinnacle_asof_had(
        conn,
        row.fixture_id,
        cutoff_utc,
        max_age_seconds=max_age_seconds,
        raw_root=raw_root,
    )
    if triplet is None:
        return False
    probs = dict(zip(SELECTIONS, om.shin_implied(triplet), strict=True))
    had_prices: dict[str, float | None] = {
        "h": row.jc_odds.h,
        "d": row.jc_odds.d,
        "a": row.jc_odds.a,
    }
    row.ev = None
    row.ev_interval = None
    if any(isinstance(v, Unpriced) and v.market_code == "had" for v in row.valuations):
        row.valuations = [
            val.model_copy(
                update={
                    "diagnostic_reference": _build_outage_diag(
                        val.selection_code, had_prices.get(val.selection_code), probs
                    )
                }
            )
            if isinstance(val, Unpriced) and val.market_code == "had"
            else val
            for val in row.valuations
        ]
        if should_record_alert:
            ops_alerts.record_srct_outage_propline_alert(
                conn,
                fixture_id=row.fixture_id,
                business_date=row.business_date,
                match_code=row.match_code,
                recorded_at=cutoff_utc.isoformat(timespec="seconds"),
            )
        return True
    effective_stop = salestop_utc if salestop_utc is not None else as_of_utc
    fallback_rows = _outage_fallback_valuations(
        row.fixture_id,
        had_prices,
        probs,
        as_of_utc=cutoff_utc,
        effective_stop=effective_stop,
    )
    if not fallback_rows:
        return False
    row.valuations = [*row.valuations, *fallback_rows]
    if should_record_alert:
        ops_alerts.record_srct_outage_propline_alert(
            conn,
            fixture_id=row.fixture_id,
            business_date=row.business_date,
            match_code=row.match_code,
            recorded_at=cutoff_utc.isoformat(timespec="seconds"),
        )
    return True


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


def _solve_kernel_for_fixture(  # noqa: PLR0913
    conn: sqlite3.Connection,
    duck_con: kernel_reads.DuckCon | None,
    *,
    fixture_id: int,
    sid: str | None,
    kickoff_utc: str,
    competition_tier: CompetitionLiquidityTier,
    as_of_utc: datetime,
    salestop_utc: datetime,
) -> PricingKernelResult | None:
    if (
        sid is None
        or mapping.srct_sid_for_fixture_strict(
            conn, fixture_id, as_of=as_of_utc.isoformat(timespec="seconds")
        )
        != sid
    ):
        return None
    ko_utc = fx_store.kickoff_to_utc(kickoff_utc) or as_of_utc
    inputs = kernel_reads.decision_market_inputs(conn, {fixture_id: as_of_utc}).get(
        fixture_id
    )
    if inputs is None:
        inputs = kernel_reads.fetch_kernel_market_inputs_bulk(
            duck_con, [sid], as_of_utc=as_of_utc
        ).get(sid)
    if inputs is None:
        return None
    detail = fx_store.fixture_detail(conn, fixture_id)
    league = str(detail["competition_name"] or "") if detail is not None else None
    return solve_pricing_kernel(
        build_market_bundle(
            str(fixture_id),
            inputs,
            decision_clock=as_of_utc,
            salestop_utc=salestop_utc,
            competition_tier=competition_tier,
            kickoff_utc=ko_utc,
            league=league,
        ),
        allow_soft_fallback=True,
    )


def _unpack_kernel_outputs(
    kernel: PricingKernelResult | None,
) -> tuple[dict[str, float] | None, ScoreMatrix | None, float | None, float | None]:
    if kernel is None:
        return None, None, None, None
    had_probs = dict(kernel.matrix.had())
    sharp_matrix = (
        kernel.matrix if kernel.anchor_tier not in {"none", "soft_only"} else None
    )
    max_vel = (
        kernel.nowcast.max_abs_velocity_pp_per_15m
        if kernel.nowcast is not None
        else None
    )
    return had_probs, sharp_matrix, kernel.tau, max_vel


def solve_fixture_routing_kernel(
    conn: sqlite3.Connection,
    duck_con: kernel_reads.DuckCon | None,
    *,
    fixture_id: int,
    sid: str | None,
    kickoff_utc: str,
    competition_tier: CompetitionLiquidityTier,
    as_of: datetime | str,
) -> tuple[dict[str, float] | None, ScoreMatrix | None, float | None, float | None]:
    """Solve PIT PricingKernel for venue routing without deep context enrichment."""
    salestop_utc = _salestop_from_kickoff(kickoff_utc)
    if salestop_utc is None:
        return None, None, None, None
    as_of_utc = min(_parse_utc(as_of), salestop_utc)
    kernel = _solve_kernel_for_fixture(
        conn,
        duck_con,
        fixture_id=fixture_id,
        sid=sid,
        kickoff_utc=kickoff_utc,
        competition_tier=competition_tier,
        as_of_utc=as_of_utc,
        salestop_utc=salestop_utc,
    )
    return _unpack_kernel_outputs(kernel)


def solve_fixture_research_kernel[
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
) -> tuple[dict[str, float] | None, ScoreMatrix | None, float | None, float | None]:
    """Populate PricingKernel lab and return (had, sharp_matrix, tau, max_velocity)."""
    salestop_utc = _salestop_from_kickoff(view.kickoff_utc)
    if salestop_utc is None:
        return None, None, None, None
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
        return None, None, None, None
    sharp_ticks = kernel_reads.fetch_sharp_trajectories_bulk(
        duck_con, [sid], as_of_utc=as_of_utc
    ).get(sid, ())
    jc_hist = fx_store.odds_history(conn, view.fixture_id, "had", source="sporttery")
    merged_tl = _merge_research_timeline(
        sharp_ticks, jc_hist, as_of_utc=as_of_utc, timeline_cls=builders.timeline
    )
    if merged_tl:
        view.timeline = merged_tl
    kernel = _solve_kernel_for_fixture(
        conn,
        duck_con,
        fixture_id=view.fixture_id,
        sid=sid,
        kickoff_utc=view.kickoff_utc,
        competition_tier=view.competition_liquidity_tier,
        as_of_utc=as_of_utc,
        salestop_utc=salestop_utc,
    )
    if kernel is None:
        return None, None, None, None
    hhad_ev = fx_store.latest_odds_evidence_asof(
        conn, view.fixture_id, "hhad", as_of_iso, source="sporttery"
    )
    view.kernel_lab = _build_kernel_lab_view(
        kernel,
        hhad_goal_line=today.extract_goal_line(hhad_ev),
        lab_cls=builders.lab,
        step_cls=builders.step,
    )
    return _unpack_kernel_outputs(kernel)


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
    """Backward-compatible wrapper returning only the solved HAD probabilities."""
    had_probs, _matrix, _tau, _vel = solve_fixture_research_kernel(
        conn, duck_con, view, sid=sid, as_of=as_of, builders=builders
    )
    return had_probs


__all__ = [
    "ResearchViewBuilders",
    "ResearchViewTarget",
    "build_market_bundle",
    "enrich_fixture_research_with_kernel",
    "enrich_today_fixtures_with_kernel",
    "solve_fixture_research_kernel",
    "solve_fixture_routing_kernel",
]
