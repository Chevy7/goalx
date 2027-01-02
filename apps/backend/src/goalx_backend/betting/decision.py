"""Server-owned official page, source identity, market model and single valuation."""

from __future__ import annotations

import hashlib
import math
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from goalx_backend.betting import saleable
from goalx_backend.betting.pricing_gate import (
    DEFAULT_ADVERSE_DRIFT_THRESHOLD,
    DEFAULT_ADVERSE_VELOCITY_THRESHOLD_PP_PER_15M,
    DEFAULT_STEAM_LAG_MIN_SYNC_SHARP,
    DEFAULT_STEAM_LAG_MIN_VELOCITY_PP_PER_15M,
    STEAM_LAG_MAX_ODDS,
    STEAM_LAG_MIN_ODDS,
)
from goalx_backend.data import (
    decision_supply as supply,
)
from goalx_backend.data import (
    fixtures,
    jc_calculator,
    kernel_reads,
)
from goalx_backend.data.decision_window import OfficialFace, official_face
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
)
from goalx_backend.data.pit import EvidenceGrade, utc_time
from goalx_backend.data.selection import (
    CanonicalSelectionValuation,
    DiagnosticMarketReference,
    LegRef,
    Market,
    Selection,
    Unpriced,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
    SHARP_1X2_WEIGHTS,
    SHARP_AH_OU_WEIGHTS,
    Book1X2Quote,
    BookLineQuote,
    MarketQuotesBundle,
    PricingKernelResult,
    solve_pricing_kernel,
)

type Pages = dict[supply.Market, supply.Page]
type Calibration = Mapping[calibrated.Bucket, calibrated.Cell]
_MARKETS: tuple[Market, ...] = ("had", "hhad", "ttg", "crs", "hafu")
_LOOKBACK = timedelta(minutes=15)


def build_market_bundle(  # noqa: PLR0913 - explicit market bundle metadata
    fixture_key: str,
    inputs: kernel_reads.KernelMarketInputs,
    *,
    decision_clock: datetime,
    salestop_utc: datetime | None = None,
    competition_tier: CompetitionLiquidityTier = "tier1",
    kickoff_utc: datetime | None = None,
    league: str | None = None,
    estimated_total: float | None = None,
) -> MarketQuotesBundle:
    """Convert ``kernel_reads.KernelMarketInputs`` into a ``MarketQuotesBundle``."""
    from goalx_backend.modelling import priors as priors_mod  # noqa: PLC0415

    # Estimate rough total goals from OU lines when caller omits estimated_total.
    if estimated_total is not None:
        tau_hint = estimated_total
    elif inputs.quotes_ou:
        tau_hint = sum(q.line for q in inputs.quotes_ou) / len(inputs.quotes_ou)
    else:
        tau_hint = 2.65
    decision_utc = (
        decision_clock.astimezone(UTC)
        if decision_clock.tzinfo is not None
        else decision_clock
    )
    prior_cutoff = (
        min(decision_utc, salestop_utc.astimezone(UTC))
        if (
            salestop_utc is not None
            and decision_utc.tzinfo is not None
            and salestop_utc.tzinfo is not None
        )
        else decision_utc
    )
    effective_league, rho_prior, kappa_prior = priors_mod.resolve_priors(
        league, tau_hint, cutoff=prior_cutoff
    )
    return MarketQuotesBundle(
        fixture_key=fixture_key,
        decision_clock=decision_clock,
        salestop_utc=salestop_utc,
        competition_tier=competition_tier,
        kickoff_utc=kickoff_utc,
        league=effective_league,
        prior=rho_prior,
        kappa_prior=kappa_prior,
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
        quotes_ht_ah=tuple(
            BookLineQuote(
                bookmaker_id=q.bookmaker_id,
                line=q.line,
                side_a_odds=q.side_a_odds,
                side_b_odds=q.side_b_odds,
                observed_at=q.observed_at,
            )
            for q in inputs.quotes_ht_ah
        ),
        quotes_ht_ou=tuple(
            BookLineQuote(
                bookmaker_id=q.bookmaker_id,
                line=q.line,
                side_a_odds=q.side_a_odds,
                side_b_odds=q.side_b_odds,
                observed_at=q.observed_at,
            )
            for q in inputs.quotes_ht_ou
        ),
    )


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _hash(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _sharp_book_family(bookmaker_id: str, *, is_1x2: bool) -> str | None:
    table = SHARP_1X2_WEIGHTS if is_1x2 else SHARP_AH_OU_WEIGHTS
    key = bookmaker_id.strip().lower()
    hit = table.get(key) or table.get(key.rsplit(":", 1)[-1])
    return hit[0] if hit is not None else None


def anchor_book_count_from_pages(pages: Pages) -> int:
    """Count distinct valid sharp/anchor bookmaker families across reference pages."""
    families: set[str] = set()
    for code, page in pages.items():
        is_1x2 = code == "1x2"
        for p in page.prices:
            if is_1x2:
                valid = all(math.isfinite(v) and v > 1.0 for v in p.values)
            else:
                valid = (
                    math.isfinite(p.values[0])
                    and math.isfinite(p.values[1])
                    and p.values[1] > 0.0
                    and math.isfinite(p.values[2])
                    and p.values[2] > 0.0
                )
            if not valid:
                continue
            family = _sharp_book_family(p.bookmaker, is_1x2=is_1x2)
            if family is not None:
                families.add(family)
    return len(families)


def anchor_book_count_from_inputs(inputs: kernel_reads.KernelMarketInputs) -> int:
    """Count distinct valid sharp/anchor bookmaker families in kernel market inputs."""
    families: set[str] = set()
    for q1 in inputs.quotes_1x2:
        if all(
            math.isfinite(v) and v > 1.0
            for v in (q1.home_odds, q1.draw_odds, q1.away_odds)
        ):
            family = _sharp_book_family(q1.bookmaker_id, is_1x2=True)
            if family is not None:
                families.add(family)
    for q2 in (
        *inputs.quotes_ah,
        *inputs.quotes_ou,
        *inputs.quotes_ht_ah,
        *inputs.quotes_ht_ou,
    ):
        if (
            math.isfinite(q2.line)
            and math.isfinite(q2.side_a_odds)
            and q2.side_a_odds > 1.0
            and math.isfinite(q2.side_b_odds)
            and q2.side_b_odds > 1.0
        ):
            family = _sharp_book_family(q2.bookmaker_id, is_1x2=False)
            if family is not None:
                families.add(family)
    return len(families)


def build_diagnostic_reference(  # noqa: PLR0913
    *,
    kernel: PricingKernelResult | None,
    market: Market,
    code: str,
    price: float | None,
    goal_line: float | None,
    anchor_book_count: int,
    blocking_reason_code: str,
    reference_source: str | None = None,
    outage_alert: bool = False,
) -> DiagnosticMarketReference:
    """Derive a read-only grayscale diagnostic reference (never actionable)."""
    prob_point: float | None = None
    delta_pct: float | None = None
    if kernel is not None:
        raw_prob = calibrated.projection(
            kernel.matrix, kernel.half_split, market, goal_line
        ).get(code)
        if raw_prob is not None and math.isfinite(raw_prob) and 0.0 < raw_prob < 1.0:
            prob_point = round(float(raw_prob), 6)
            if price is not None and math.isfinite(price) and price > 1.0:
                delta_pct = round(prob_point * price - 1.0, 6)
    return DiagnosticMarketReference(
        consensus_prob_point=prob_point,
        raw_price_delta_pct=delta_pct,
        anchor_book_count=max(0, int(anchor_book_count)),
        blocking_reason_code=blocking_reason_code or "unpriced",
        reference_source=reference_source,
        outage_alert=outage_alert,
    )


def _bookset(pages: Pages) -> set[tuple[str, str, float | None]]:
    return {
        (code, p.bookmaker, None if code == "1x2" else p.values[0])
        for code, page in pages.items()
        for p in page.prices
    }


@dataclass(frozen=True)
class Reference:
    """Same source, bookmakers and lines across both observations."""

    pages: Pages
    kernel: PricingKernelResult | None
    previous: PricingKernelResult | None
    previous_pages: Pages
    prior_listing: supply.Listing | None

    @property
    def version(self) -> str:
        """Bind the entire risk window, not just the most recent decimal price."""
        return _hash(
            *(
                p.model_dump_json()
                for group in (self.previous_pages, self.pages)
                for _, p in sorted(group.items())
            ),
            self.prior_listing.model_dump_json() if self.prior_listing else None,
        )

    @property
    def anchor(self) -> datetime | None:
        """Latest actual market receipt, never the decision time."""
        return max((p.received for p in self.pages.values() if p.prices), default=None)

    def sharp_velocity(self, market: Market, code: str) -> float | None:
        """Return Ticket-02 sharp 15m velocity (pp/15m) for aligned 1X2 selections."""
        if (
            self.kernel is None
            or self.kernel.nowcast is None
            or market != "had"
            or code not in ("h", "d", "a")
        ):
            return None
        return self.kernel.nowcast.sharp_velocity_pp_per_15m.get(f"1x2_{code}")

    def positive_steam_lag(
        self, market: Market, code: str, play: supply.Play, price: float
    ) -> bool:
        """True when synchronous sharp books steam favorably and JC lags."""
        if self.kernel is None or self.kernel.nowcast is None:
            return False
        if self.prior_listing is not None:
            old = self.prior_listing.plays.get(market)
            if (
                old is not None
                and old.line == play.line
                and code in old.prices
                and play.prices[code] < old.prices[code]
            ):
                return False
        vel = self.sharp_velocity(market, code)
        return (
            self.kernel.nowcast.synchronous_sharp_count
            >= DEFAULT_STEAM_LAG_MIN_SYNC_SHARP
            and vel is not None
            and math.isfinite(vel)
            and vel >= DEFAULT_STEAM_LAG_MIN_VELOCITY_PP_PER_15M
            and STEAM_LAG_MIN_ODDS <= price <= STEAM_LAG_MAX_ODDS
        )

    def adverse(
        self, market: Market, code: str, play: supply.Play, line: float | None
    ) -> bool | None:
        """15-minute same-source de-vigged change with a same-option JC response."""
        if (
            not self.previous
            or not self.kernel
            or not self.prior_listing
            or _bookset(self.pages) != _bookset(self.previous_pages)
            or self.previous.anchor_tier != self.kernel.anchor_tier
            or not self.previous.verdict(market, code, line).identifiable
        ):
            return None
        old = self.prior_listing.plays.get(market)
        if not old or old.line != play.line or code not in old.prices:
            return None
        p = [
            calibrated.projection(k.matrix, k.half_split, market, line).get(code)
            for k in (self.previous, self.kernel)
        ]
        before, after = p
        if before is None or after is None:
            return None
        vel = self.sharp_velocity(market, code)
        adverse_drift = after - before <= -DEFAULT_ADVERSE_DRIFT_THRESHOLD
        adverse_vel = (
            vel is not None
            and math.isfinite(vel)
            and vel <= -DEFAULT_ADVERSE_VELOCITY_THRESHOLD_PP_PER_15M
        )
        return (adverse_drift or adverse_vel) and play.prices[code] <= old.prices[code]


@dataclass(frozen=True)
class Entry:
    """One version of a five-clock decision with its ticket admission inputs."""

    value: Selection
    face: OfficialFace
    proof: saleable.DecisionEvidence
    reference: Reference | None = None
    calibration_cell_key: str | None = None

    def leg(self) -> saleable.LegRequest:
        """Freeze identity and line, never a client-selected price."""
        v = self.value
        return saleable.LegRequest(
            v.fixture_id, v.market_code, v.selection_code, v.goal_line
        )


type Key = tuple[int, Market, str]
type Book = dict[Key, Entry]


def resolve(book: Book, ref: LegRef) -> Entry | None:
    """Reject expired, substituted or repriced client drafts."""
    item = book.get((ref.fixture_id, ref.market_code, ref.selection_code))
    if (
        item
        and isinstance(item.value, CanonicalSelectionValuation)
        and item.value.ref() == ref
    ):
        return item
    return None


@dataclass(frozen=True)
class _Frame:
    fid: int
    cut: datetime
    face: OfficialFace
    reference: Reference
    cells: Calibration
    policy: saleable.SalePolicy
    version: str
    loaded_calibration: calibrated.LoadedCalibration | None = None

    def project(self, market: Market, code: str) -> Entry:
        """Resolve one selection from current proof, including explicit abstention."""
        face = self.face
        part = face.menu.markets[market]
        play = face.listing.plays[market]
        price = part.prices[code]
        stop = face.stop(market)
        quote = _hash(
            face.page.digest,
            face.page.oid,
            face.page.ready,
            face.menu.match_id,
            jc_calculator.PARSE_VERSION,
            market,
            code,
            part.goal_line,
            price,
        )
        kernel = self.reference.kernel
        confirmed = (
            face.page.seen
            if (
                part.sale_state == "on_sale"
                and part.pool_status == jc_calculator.POOL_STATUS_SELLING
                and (
                    part.single_eligible
                    or (
                        part.parlay_eligible
                        and (face.menu.parlay_formulas or {}).get(market)
                    )
                )
            )
            else None
        )
        anchor = self.reference.anchor
        risk = self.reference.adverse(market, code, play, part.goal_line)
        vel = self.reference.sharp_velocity(market, code)
        sync_count = (
            kernel.nowcast.synchronous_sharp_count
            if kernel is not None and kernel.nowcast is not None
            else 0
        )
        steam_lag = risk is False and self.reference.positive_steam_lag(
            market, code, play, price
        )
        proof = saleable.DecisionEvidence(
            _ms(stop),
            _ms(anchor) if anchor else None,
            risk,
            _ms(face.page.ready),
            _ms(face.page.seen),
            _ms(confirmed) if confirmed else None,
            synchronous_sharp_count=sync_count,
            sharp_velocity_pp_per_15m=vel,
            positive_steam_lag=steam_lag,
        )
        leg = saleable.LegRequest(self.fid, market, code, part.goal_line)
        reasons = list(saleable.leg_problem(face.menu, leg, _ms(self.cut), self.policy))
        reasons.extend(saleable.clock_problems(_ms(self.cut), part, proof))
        single = part.single_eligible is True
        parlay = part.parlay_eligible is True and bool(
            saleable.parlay_max_legs(face.menu.parlay_formulas, market)
        )
        if not (single or parlay):
            reasons.append("permission_missing")
        est, version, fail, cell_key = (
            (None, None, "hafu_frozen_no_ht_anchor", None)
            if market == "hafu" and (kernel is None or kernel.ht_source != "market")
            else self._estimate(market, code, price, part.goal_line)
        )
        identifier = _hash(
            self.fid,
            quote,
            self.version,
            calibrated.MODEL,
            version,
            self.policy.version,
        )
        common = dict(  # noqa: C408 - shared typed model fields
            fixture_id=self.fid,
            market_code=market,
            selection_code=code,
            goal_line=part.goal_line,
            valuation_id=identifier,
            quote_version=quote,
            calibration_version=version,
            policy_version=self.policy.version,
            model_version=calibrated.MODEL,
            data_version=self.version,
            evidence_grade=EvidenceGrade.STRICT
            if kernel and anchor
            else EvidenceGrade.QUARANTINED,
            decision_cutoff_utc=self.cut,
            quote_published_at_utc=play.change,
            local_received_at_utc=face.page.seen,
            quote_confirmed_at_utc=confirmed,
            reference_anchor_at_utc=anchor,
            effective_salestop_utc=stop,
        )
        if fail or est is None:
            if fail == "hafu_frozen_no_ht_anchor":
                return Entry(
                    Unpriced.model_validate(
                        {
                            **common,
                            "status": "unpriced",
                            "reasons": (*reasons, fail),
                            "diagnostic_reference": None,
                        }
                    ),
                    face,
                    proof,
                    self.reference,
                )
            blocking = fail or (reasons[0] if reasons else "unpriced")
            diag_ref = build_diagnostic_reference(
                kernel=kernel,
                market=market,
                code=code,
                price=price,
                goal_line=part.goal_line,
                anchor_book_count=anchor_book_count_from_pages(self.reference.pages),
                blocking_reason_code=blocking,
            )
            return Entry(
                Unpriced.model_validate(
                    {
                        **common,
                        "status": "unpriced",
                        "reasons": (*reasons, fail or "invalid_estimate"),
                        "diagnostic_reference": diag_ref,
                    }
                ),
                face,
                proof,
                self.reference,
            )
        if est.lower * price <= 1:
            reasons.append("ev_lower_non_positive")
        return Entry(
            CanonicalSelectionValuation.model_validate(
                {
                    **common,
                    "status": "priced",
                    "quoted_odds": price,
                    "p_hat": est.point,
                    "sigma_p": est.sigma,
                    "p_feasible_min": est.feasible,
                    "p_lower": est.lower,
                    "ev_point": est.point * price - 1,
                    "ev_lower": est.lower * price - 1,
                    "ev_upper": est.upper * price - 1,
                    "single_eligible": single,
                    "parlay_eligible": parlay,
                    "reasons": tuple(reasons),
                }
            ),
            face,
            proof,
            self.reference,
            calibration_cell_key=cell_key,
        )

    def _estimate_from_loaded(
        self,
        k: PricingKernelResult,
        bucket: calibrated.Bucket,
        verdict_policy: str,
        code: str,
        line: float | None,
        feasible_min: float,
    ) -> tuple[calibrated.Estimate | None, str | None, str | None, str | None]:
        loaded = self.loaded_calibration
        if loaded is not None and loaded.status == "version_mismatch":
            return None, None, "calibration_version_mismatch", None
        if loaded is None or loaded.status != "ok" or loaded.artifact is None:
            return None, None, "calibration_missing", None
        artifact = loaded.artifact
        if (
            artifact.model_version != calibrated.MODEL
            or artifact.policy_version != verdict_policy
        ):
            return None, None, "calibration_version_mismatch", None
        resolved, resolve_err = artifact.resolve(bucket, verdict_policy, self.cut)
        if resolved is None:
            return None, None, resolve_err or "calibration_missing", None
        est = calibrated.estimate(k, resolved.cell, code, line, feasible_min)
        if est is None:
            return None, None, "invalid_estimate", None
        cell_key = f"{artifact.artifact_version}:{resolved.cell.bucket.canonical_key()}"
        return est, artifact.artifact_version, None, cell_key

    def _estimate(
        self, market: Market, code: str, price: float, line: float | None
    ) -> tuple[calibrated.Estimate | None, str | None, str | None, str | None]:
        k = self.reference.kernel
        if not k or not self.reference.anchor:
            return None, None, "missing_reference", None
        verdict = k.verdict(market, code, line)
        if not verdict.identifiable:
            return None, None, verdict.reason, None
        bucket = calibrated.Bucket.of(
            market,
            price,
            self.face.tier,
            (self.face.listing.kickoff - self.cut).total_seconds() / 3600,
            k.market_dims,
        )
        if self.loaded_calibration is not None:
            return self._estimate_from_loaded(
                k, bucket, verdict.policy_version, code, line, verdict.p_feasible_min
            )
        cell = self.cells.get(bucket)
        if not cell or not cell.applicable(bucket, verdict.policy_version, self.cut):
            return None, None, "calibration_missing", None
        est = calibrated.estimate(k, cell, code, line, verdict.p_feasible_min)
        cell_key = (
            f"{cell.version}:{cell.bucket.canonical_key()}" if est is not None else None
        )
        return (
            est,
            cell.version,
            None,
            cell_key,
        )


def _solve(
    fid: int, pages: Pages, face: OfficialFace, cut: datetime
) -> PricingKernelResult | None:
    if not pages or not any(p.prices for p in pages.values()):
        return None
    inputs = kernel_reads.from_pages({fid: pages})[fid]
    return solve_pricing_kernel(
        build_market_bundle(
            str(fid),
            inputs,
            decision_clock=cut,
            competition_tier=face.tier,
            kickoff_utc=face.listing.kickoff,
            league=face.competition,
        )
    )


def solve_kernel(
    fid: int, pages: Pages, face: OfficialFace, cut: datetime
) -> PricingKernelResult | None:
    """Solve pricing kernel for a fixture's reference pages at ``cut``."""
    return _solve(fid, pages, face, cut)


def read_book(
    conn: sqlite3.Connection,
    cut: datetime,
    fids: Iterable[int] | None = None,
    *,
    cells: Calibration | None = None,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
    policy: saleable.SalePolicy = saleable.STRICT,
) -> Book:
    """Share verified receipts. No calibration is promoted by default."""
    if utc_time(cut) is None or policy not in (saleable.STRICT, saleable.CHALLENGER):
        raise ValueError("unknown policy or clock")
    cut = cut.astimezone(UTC)
    page = supply.menu_receipt(conn, cut)
    if not page:
        return {}
    if fids is None:
        index = fixtures.jingcai_fixture_ids_by_match_id(conn)
        fids = [index[mid] for mid in page.listings if mid in index]
    ids = set(fids)
    prior_cut = cut - _LOOKBACK
    current = supply.latest(conn, dict.fromkeys(ids, cut))
    previous = supply.latest(conn, dict.fromkeys(ids, prior_cut))
    prior = supply.menu_receipt(conn, prior_cut)
    out: Book = {}
    for fid in ids:
        if not (face := official_face(conn, page, fid, cut)):
            continue
        old = prior.listings.get(face.menu.match_id) if prior else None
        if old and (old.kickoff, old.home, old.away) != (
            face.listing.kickoff,
            face.listing.home,
            face.listing.away,
        ):
            old = None
        pages = current.get(fid, {})
        prev = previous.get(fid, {})
        ref = Reference(
            pages,
            _solve(fid, pages, face, cut),
            _solve(fid, prev, face, prior_cut),
            prev,
            old,
        )
        frame = _Frame(
            fid, cut, face, ref, cells or {}, policy, ref.version, loaded_calibration
        )
        for market in _MARKETS:
            if face.menu.grid_complete(market):
                for code in face.menu.markets[market].prices:
                    out[fid, market, code] = frame.project(market, code)
    return out


def by_fixture(book: Book) -> dict[int, list[Selection]]:
    """Expose the same projections on each read-only view."""
    groups: dict[int, list[Selection]] = {}
    for (fid, _, _), entry in book.items():
        groups.setdefault(fid, []).append(entry.value)
    return groups
