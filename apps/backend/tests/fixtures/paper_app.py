"""Playwright's isolated real ledger with a synthetic pre-sale market provider.

The production ASGI entry point never imports this module. First-party book,
quote version, and dependence assumptions below belong only to the demo.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from apps.backend.tests.fixtures.decision_pages import face, receipt

from goalx_backend.betting import approval, decision, saleable, ticket
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import CanonicalSelectionValuation as Priced
from goalx_backend.data.selection import Market
from goalx_backend.main import app

__all__ = ["app"]

EXPECTED = Path(__file__).resolve().parents[4] / "apps/web/test-results/loop-e2e.db"
if Path(os.environ["GOALX_DB_PATH"]).resolve() != EXPECTED:
    raise RuntimeError(
        "Synthetic pricing is restricted to the isolated paper-loop database"
    )

# The demo supplies no independent covariance or sharp pages. Exercise real
# ticket admission, transaction checks, settlement and repricing downstream.
_SELECTIONS: tuple[tuple[int, Market, str, float], ...] = (
    (1, "had", "h", 0.17),
    (1, "had", "a", 0.79),
    (2, "had", "a", 0.48),
    (2, "ttg", "2", 0.23),
)


def _face(
    conn: sqlite3.Connection, page: supply.Official, fid: int, at: datetime
) -> decision.OfficialFace:
    value = face(conn, page, fid, at)
    if fid == 2:
        value.menu.markets["had"] = replace(
            value.menu.markets["had"], single_eligible=False
        )
    elif fid == 3:
        value.menu.markets["had"] = replace(
            value.menu.markets["had"], sale_state="stopped"
        )
    return value


def _book(
    conn: sqlite3.Connection, cut: datetime, fids: Iterable[int] | None = None
) -> decision.Book:
    wanted = set(fids) if fids is not None else {1, 2}
    result: decision.Book = {}
    for fid, market, code, low in _SELECTIONS:
        if fid not in wanted or not fixtures.latest_odds_by_selection_asof(
            conn, fid, market, "sporttery", cut.isoformat()
        ):
            continue
        page = _face(conn, receipt(conn, cut), fid, cut)
        part = page.menu.markets[market]
        odds = part.prices[code]
        point = low + 0.0075
        stamp = int(cut.timestamp() * 1000)
        stop = page.stop(market)
        version = f"demo-{fid}-{market}-{code}-{odds}"
        v = Priced(
            status="priced",
            fixture_id=fid,
            market_code=market,
            selection_code=code,
            goal_line=None,
            valuation_id=version,
            quote_version=version,
            calibration_version="playwright",
            policy_version=saleable.STRICT.version,
            evidence_grade=EvidenceGrade.STRICT,
            model_version="synthetic",
            data_version="demo",
            decision_cutoff_utc=cut,
            quote_published_at_utc=cut,
            local_received_at_utc=cut,
            quote_confirmed_at_utc=cut,
            reference_anchor_at_utc=cut,
            effective_salestop_utc=stop,
            reasons=(),
            quoted_odds=odds,
            p_hat=point,
            sigma_p=0.005,
            p_feasible_min=point,
            p_lower=low,
            ev_point=point * odds - 1,
            ev_lower=low * odds - 1,
            ev_upper=(point + 0.0075) * odds - 1,
            single_eligible=part.single_eligible is True,
            parlay_eligible=True,
        )
        result[fid, market, code] = decision.Entry(
            v,
            page,
            saleable.DecisionEvidence(
                int(stop.timestamp() * 1000), stamp, False, stamp, stamp, stamp
            ),
        )
    return result


approval.menu_receipt = receipt
approval.official_face = _face
decision.read_book = _book
ticket.decision_costs = lambda: ticket.Costs(dependence_radius=0.0)
