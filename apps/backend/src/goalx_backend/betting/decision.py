"""Server-owned official page, source identity, market model and single valuation."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from goalx_backend.betting import saleable
from goalx_backend.betting.pricing_gate import DEFAULT_ADVERSE_DRIFT_THRESHOLD
from goalx_backend.data import (
    decision_supply as supply,
)
from goalx_backend.data import (
    fixtures,
    jc_calculator,
    jc_menu,
    kernel_reads,
    sale_clock,
)
from goalx_backend.data.leagues import (
    CompetitionLiquidityTier,
    classify_competition_liquidity_tier,
)
from goalx_backend.data.pit import EvidenceGrade, utc_time
from goalx_backend.data.selection import (
    CanonicalSelectionValuation,
    LegRef,
    Market,
    Selection,
    Unpriced,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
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


def _ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def _hash(*parts: object) -> str:
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _valid_play(market: jc_menu.MarketMenu, play: supply.Play, digest: str) -> bool:
    try:
        line = None if play.line is None else float(play.line)
    except ValueError:
        return False
    return (
        market.content_hashes == (digest,)
        and market.prices == play.prices
        and market.goal_line == line
        and play.change is not None
        and _ms(play.change) == market.published_at
        and market.pool_status == play.status
        and market.single_eligible == play.single
        and market.parlay_eligible == play.parlay
    )


@dataclass(frozen=True)
class OfficialFace:
    """A concrete listing version and the reconstructed, verified whole-page menu."""

    page: supply.Official
    listing: supply.Listing
    menu: jc_menu.AnchorMenu
    tier: CompetitionLiquidityTier

    def stop(self, market: str) -> datetime:
        """An explicitly earlier market deadline always wins."""
        base = datetime.fromtimestamp(
            sale_clock.sale_stop_ms(_ms(self.listing.kickoff)) / 1000, UTC
        )
        closes = self.listing.plays[market].closes
        return min(base, closes) if closes else base


def official_face(
    conn: sqlite3.Connection, page: supply.Official, fid: int, cut: datetime
) -> OfficialFace | None:
    """Reconcile event, code, sides, date and original kickoff."""
    menu = jc_menu.confirmed_menu(conn, page.oid, fid)
    if not menu or not (listing := page.listings.get(menu.match_id)):
        return None
    rows = [
        r
        for r in fixtures.jingcai_codes_for_fixture(conn, fid)
        if r["source_match_id"] in page.listings
    ]
    detail = fixtures.fixture_detail(conn, fid)
    if (
        not detail
        or len(rows) != 1
        or rows[0]["source_match_id"] != menu.match_id
        or listing.code != rows[0]["code"]
        or listing.business_date != rows[0]["business_date"]
        or listing.business_date != menu.business_date
        or not listing.code
        or menu.kickoff_ms != _ms(listing.kickoff)
        or menu.anchor_ms != _ms(page.seen)
        or (listing.home, listing.away) != (detail["home_team"], detail["away_team"])
    ):
        return None
    markets: dict[str, jc_menu.MarketMenu] = {}
    for code, market in menu.markets.items():
        play = listing.plays.get(code)
        if not play or not _valid_play(market, play, page.digest):
            continue
        stopped = fixtures.latest_sale_status_asof(conn, fid, code, cut.isoformat())
        state = market.sale_state if listing.on_sale else "unknown"
        if stopped is not None and stopped["sale_state"] != "on_sale":
            state = str(stopped["sale_state"])
        markets[code] = replace(market, sale_state=state)
    return OfficialFace(
        page,
        listing,
        replace(menu, anchor_ms=_ms(cut), markets=markets),
        classify_competition_liquidity_tier(
            detail["competition_name"], detail["competition_tier"]
        ),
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
            calibrated.projection(k.matrix, k.alpha_ht, market, line).get(code)
            for k in (self.previous, self.kernel)
        ]
        before, after = p
        if before is None or after is None:
            return None
        return (
            after - before <= -DEFAULT_ADVERSE_DRIFT_THRESHOLD
            and play.prices[code] <= old.prices[code]
        )


@dataclass(frozen=True)
class Entry:
    """One version of a five-clock decision with its ticket admission inputs."""

    value: Selection
    face: OfficialFace
    proof: saleable.DecisionEvidence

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
        risk = (
            self.reference.adverse(market, code, play, part.goal_line)
            if self.cells
            else None
        )
        proof = saleable.DecisionEvidence(
            _ms(stop),
            _ms(anchor) if anchor else None,
            risk,
            _ms(face.page.ready),
            _ms(face.page.seen),
            _ms(confirmed) if confirmed else None,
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
        est, version, fail = self._estimate(market, code, price, part.goal_line)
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
            return Entry(
                Unpriced.model_validate(
                    {
                        **common,
                        "status": "unpriced",
                        "reasons": (*reasons, fail or "invalid_estimate"),
                    }
                ),
                face,
                proof,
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
        )

    def _estimate(
        self, market: Market, code: str, price: float, line: float | None
    ) -> tuple[calibrated.Estimate | None, str | None, str | None]:
        k = self.reference.kernel
        if not k or not self.reference.anchor:
            return None, None, "missing_reference"
        verdict = k.verdict(market, code, line)
        if not verdict.identifiable:
            return None, None, verdict.reason
        bucket = calibrated.Bucket.of(
            market,
            price,
            self.face.tier,
            (self.face.listing.kickoff - self.cut).total_seconds() / 3600,
            k.market_dims,
        )
        cell = self.cells.get(bucket)
        if not cell or not cell.applicable(bucket, verdict.policy_version, self.cut):
            return None, None, "calibration_missing"
        return (
            calibrated.estimate(k, cell, code, line, verdict.p_feasible_min),
            cell.version,
            None,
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
        )
    )


def read_book(
    conn: sqlite3.Connection,
    cut: datetime,
    fids: Iterable[int] | None = None,
    *,
    cells: Calibration | None = None,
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
    previous = supply.latest(conn, dict.fromkeys(ids, prior_cut)) if cells else {}
    prior = supply.menu_receipt(conn, prior_cut) if cells else None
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
        frame = _Frame(fid, cut, face, ref, cells or {}, policy, ref.version)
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
