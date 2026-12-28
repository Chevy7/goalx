"""Pre-result capacity and two fixed-order policy diagnostics on a consented menu."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from goalx_backend.betting.saleable import CHALLENGER, STRICT
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation import exposure, research_intake
from goalx_backend.settlement import base_ticket_win_payout

type Row = dict[str, str]
type Key = tuple[str, str, str]


def _read(directory: Path, name: str) -> list[Row]:
    with (directory / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _yes(s: str) -> bool:
    if s not in {"True", "False"}:
        raise ValueError("missing gate in frozen pair")
    return s == "True"


@dataclass(frozen=True)
class Offer:
    """Only at-T fields. Later prices and rematched identities cannot rank tickets."""

    day: date
    first: str
    second: str
    code_a: str
    code_b: str
    pick_a: str
    pick_b: str
    sp_a: Decimal
    sp_b: Decimal
    page: str
    change_age: int
    confirmation_age: int
    same_version: bool
    proxy: bool

    @classmethod
    def from_row(cls, row: Mapping[str, str]) -> Offer:
        """Reject malformed dates, versions, prices and duplicate legs."""
        offer = cls(
            date.fromisoformat(row["day"]),
            row["a"],
            row["b"],
            row["code_a"],
            row["code_b"],
            row["pick_a"],
            row["pick_b"],
            Decimal(row["sp_a"]),
            Decimal(row["sp_b"]),
            row["observation"],
            int(row["age"]),
            int(row["lag"]),
            _yes(row["aligned"]),
            _yes(row["pinnacle"]),
        )
        if (
            not all((offer.page, offer.first, offer.second, offer.code_a, offer.code_b))
            or offer.first == offer.second
            or offer.code_a == offer.code_b
            or {offer.pick_a, offer.pick_b} - {"h", "a"}
            or min(offer.confirmation_age, offer.change_age) < 0
            or min(offer.sp_a, offer.sp_b) <= 1
            or offer.sp != Decimal(row["sp"])
            or offer.sp <= Decimal("1.90")
            or row["week"] != offer.week
            or offer.prize != Decimal(row["base_prize"])
        ):
            raise ValueError("inconsistent frozen pair")
        return offer

    @property
    def week(self) -> str:
        """ISO week of the local sales day."""
        return self.day.strftime("%G-W%V")

    @property
    def sp(self) -> Decimal:
        """Combined odds before the base-ticket payout rounding."""
        return self.sp_a * self.sp_b

    @property
    def prize(self) -> Decimal:
        """Possible base payout, never a result."""
        return base_ticket_win_payout([float(self.sp_a), float(self.sp_b)])[0]

    @property
    def key(self) -> Key:
        """Day-level undirected edge in this one-page-per-day study."""
        return (
            self.day.isoformat(),
            min(self.first, self.second),
            max(self.first, self.second),
        )

    @property
    def events(self) -> exposure.Edge:
        """Two unique real event aliases after validating the one-to-one roster."""
        return (self.first, self.second)


def daily(offers: Iterable[Offer]) -> list[Offer]:
    """Freeze closest to 2.00 before joining subsequent observations."""
    selected: dict[date, Offer] = {}
    for offer in sorted(
        offers, key=lambda o: (o.day, abs(o.sp - 2), o.code_a, o.code_b, o.key)
    ):
        selected.setdefault(offer.day, offer)
    return list(selected.values())


def capacity(offers: Sequence[Offer], calendar: Sequence[str]) -> dict[str, object]:
    """Never add per-beat maxima. Deduplicate across the full period again."""
    by_week: dict[str, list[exposure.Edge]] = defaultdict(list)
    for o in offers:
        by_week[o.week].append(o.events)
    if by_week.keys() - set(calendar):
        raise ValueError("unknown calendar week")
    counts = {w: exposure.disjoint(by_week.get(w, ())) for w in calendar}
    return {
        "pairs": len(offers),
        "fixtures": len({e for o in offers for e in o.events}),
        "disjoint": exposure.disjoint(o.events for o in offers),
        "days": len({o.day for o in offers}),
        "weeks": len(by_week),
        "weights": counts,
        "concentration_weeks": exposure.effective(counts.values()),
    }


def _selection(
    offers: Sequence[Offer], calendar: Sequence[str], follow: Mapping[Key, Row]
) -> dict[str, object]:
    rows = [exposure.Exposure(o.day, o.events, o.day.isoformat(), 2.0) for o in offers]
    digest = hashlib.sha256(
        json.dumps([asdict(o) for o in offers], sort_keys=True, default=str).encode()
    ).hexdigest()
    return {
        **exposure.exposure_summary(rows, calendar),
        "selected_sha256": digest,
        "proxy": sum(o.proxy for o in offers),
        "post": dict(Counter(follow[o.key]["bracket"] for o in offers)),
    }


def _grid(offers: Sequence[Offer], follow: Mapping[Key, Row]) -> dict[str, object]:
    changes = {}
    for name in ("post", "plus5", "bracket"):
        changes[name] = dict(Counter(follow[o.key][name] for o in offers))
    return {"count": len(offers), "outcomes": changes}


def _check_roster(roster: list[Row], dates: set[str], access: Access) -> dict[str, Row]:
    by_id = {x["mid"]: x for x in roster}
    if (
        len(by_id) != len(roster)
        or len({x["fid"] for x in roster}) != len(roster)
        or any(not x["fid"] or not x["mid"] or x["day"] not in dates for x in roster)
    ):
        raise ValueError(
            "non-bijective schedule, reconcile event aliases before matching"
        )
    access.require_development([f"fixture:{r['fid']}" for r in roster])
    access.require_development([f"jc:{mid}" for mid in by_id])
    return by_id


def audit(directory: Path, access: Access) -> dict[str, object]:
    """Reconcile the five reviewed tables; no labels, execution or A certification."""
    fingerprint = research_intake.digest(directory / "SHA256SUMS")
    if fingerprint not in access.origins:
        raise PermissionError("unknown development manifest")
    if research_intake.verify_menu(directory) != fingerprint:
        raise ValueError("manifest changed")
    days = _read(directory, "days")
    dates = {r["编号日"] for r in days}
    access.require_development(["day:" + d for d in dates])
    roster = _check_roster(_read(directory, "fixtures"), dates, access)
    calendar = [r["周"] for r in _read(directory, "weeks")]
    if len(dates) != len(days) or {r["周"] for r in days} != set(calendar):
        raise ValueError("incomplete calendar")
    pairs = _read(directory, "pairs")
    offers = [Offer.from_row(row) for row in pairs]
    follow = {o.key: r for o, r in zip(offers, pairs, strict=True)}
    if len(follow) != len(pairs) or any(
        roster[e]["day"] != o.day.isoformat() for o in offers for e in o.events
    ):
        raise ValueError("duplicate or out-of-calendar offer")
    return _audit(days, calendar, offers, follow, fingerprint)


def _audit(
    days: Sequence[Row],
    calendar: list[str],
    offers: list[Offer],
    follow: dict[Key, Row],
    fingerprint: str,
) -> dict[str, object]:
    recent = [
        o for o in offers if o.confirmation_age <= CHALLENGER.max_source_age_seconds
    ]
    aligned = [o for o in recent if o.same_version]
    proxy = [o for o in aligned if o.proxy]
    strict = [o for o in aligned if o.change_age <= STRICT.max_source_age_seconds]
    first, second = daily(aligned), daily(proxy)
    for name, selection in (("one_menu", first), ("one_external", second)):
        if {o.key for o in selection} != {
            k for k, r in follow.items() if _yes(r[name])
        }:
            raise ValueError("pre-outcome selection drift")
    stable = [o for o in aligned if follow[o.key]["bracket"] == "stable5"]
    no_proxy_days = {o.day for o in aligned} - {o.day for o in proxy}
    lost = [o for o in aligned if o.day in no_proxy_days]
    groups = {
        "screened": offers,
        "confirmed": recent,
        "menu": aligned,
        "stable": stable,
        "proxy": proxy,
        "proxy_stable": [o for o in stable if o.proxy],
        "proxy_before": [o for o in proxy if _yes(follow[o.key]["before"])],
        "proxy_before_stable": [
            o for o in stable if o.proxy and _yes(follow[o.key]["before"])
        ],
        "manual": [o for o in aligned if _yes(follow[o.key]["manual"])],
        "mixed": [o for o in aligned if _yes(follow[o.key]["mixed"])],
        "no_proxy": lost,
        "no_proxy_stable": [o for o in stable if o.day in no_proxy_days],
    }
    prizes = [o.prize for o in second]
    return {
        "manifest": fingerprint,
        "eligible_for_confirmation": False,
        "scope": "historical menu only, publication and acceptance unproven",
        "days": len(days),
        "first_loss": dict(Counter(r["首要说明"] for r in days)),
        "layers": {k: capacity(v, calendar) for k, v in groups.items()},
        "policy": {
            STRICT.version: _grid(strict, follow),
            CHALLENGER.version: _grid(aligned, follow),
            "proxy": _grid(proxy, follow),
            "no_proxy_days": _grid(lost, follow),
            "paired_risk_difference": None,
        },
        "menu_first": _selection(first, calendar, follow),
        "proxy_first": _selection(second, calendar, follow),
        "independent_equal_stake_only": asdict(exposure.exact_power(prizes))
        if 0 < len(prizes) <= exposure.MAX_EXACT
        else None,
        "illustrative_even_odds_n": exposure.design_size(1.0, 0.03),
    }
