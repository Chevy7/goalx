"""
Fixed decision cuts, append-only acknowledgements and indexed intraday prices.

The slow Silver rebuild does not set the decision clock. Each receipt names a
committed raw object and the exact on-screen prices re-parsed on this poll.
The reader verifies the same fixture version again. Failed attempts are retained
separately from complete pages, including pages reporting a withdrawal.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, FiniteFloat, ValidationError

from goalx_backend.data import fixtures, jc_calculator, mapping, pit, sale_clock
from goalx_backend.db import atomic
from goalx_backend.models import ObservationInput

type FtMarket = Literal["1x2", "ah", "ou"]
type Market = Literal["1x2", "ah", "ou", "ht_ah", "ht_ou"]
MARKETS: tuple[FtMarket, ...] = ("1x2", "ah", "ou")
ALL_MARKETS: tuple[Market, ...] = ("1x2", "ah", "ou", "ht_ah", "ht_ou")
_VERSION = "decision-page-v1"
_LIVE = "srct-decision"
_LOG = "decision-attempt"
_ACK = "sporttery-published"
MAX_QUOTE_AGE = timedelta(minutes=30)
OFFICIAL_AGE = timedelta(minutes=5)
RESERVE = timedelta(seconds=45)
FASTLANE_WINDOW_MS = 60 * 60_000
FASTLANE_MIN_AGE = timedelta(minutes=4)
_INTERVAL_MINUTES = 15
_POST_MINUTES = 5
_OFFICIAL_BAND = range(4, 7)
_DIGEST_LEN = 64
_MINUTES_PER_HOUR = 60
_EVENING = range(18 * 60, 22 * 60, 30)
_EARLY = range(12 * 60 + 30, 18 * 60, 30)
_LAST = 21 * 60 + 50


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class Target(_Record):
    """One expected fixture at a cut. A missing identity remains in the denominator."""

    fid: int
    sid: str | None
    confirmed_at: AwareDatetime | None
    kickoff: AwareDatetime
    cutoff: AwareDatetime
    stopped: bool = False
    teams: tuple[str, str, str] | None = None

    def key(self, market: Market) -> str:
        """Versioned key survives restarts and changes when the fixture moves."""
        return (
            f"{self.fid}:{self.sid}:{self.confirmed_at}:"
            + f"{self.kickoff}:{self.cutoff}:{market}"
        )


class Price(_Record):
    """1X2 decimal triple or Asian line and two quoted Hong Kong waters."""

    bookmaker: str
    values: tuple[FiniteFloat, FiniteFloat, FiniteFloat]
    moved: AwareDatetime | None = None


class Page(_Record):
    """An empty, successfully decoded page explicitly withdraws this market."""

    target: Target
    market: Market
    requested: AwareDatetime
    received: AwareDatetime
    published: AwareDatetime
    digest: str
    ref: str
    prices: tuple[Price, ...]


def cuts(kickoff: datetime) -> tuple[datetime, ...]:
    """Schedule daytime and overnight sales before the effective stop."""
    if pit.utc_time(kickoff) is None:
        raise ValueError("aware kickoff required")
    ms = int(kickoff.timestamp() * 1000)
    stop = datetime.fromtimestamp(sale_clock.sale_stop_ms(ms) / 1000, UTC)
    date = sale_clock.sale_day_of(ms)
    base = datetime.combine(
        date, datetime.min.time(), tzinfo=sale_clock.BEIJING
    ).astimezone(UTC)
    start = base + timedelta(hours=11, minutes=30)
    selected = {base + timedelta(minutes=m) for m in (*_EARLY, *_EVENING, _LAST)}
    selected.update((kickoff - timedelta(minutes=90), stop - timedelta(minutes=5)))
    return tuple(sorted(t for t in selected if start <= t < stop))


def _slot(at: datetime) -> datetime:
    return at.replace(
        minute=at.minute // _INTERVAL_MINUTES * _INTERVAL_MINUTES,
        second=0,
        microsecond=0,
    )


def due_cut(kickoff: datetime, now: datetime) -> datetime | None:
    """Take a single imminent target per poll, coalescing nearby deadlines."""
    return next(
        (
            t
            for t in cuts(kickoff)
            if now < t and _slot(t - timedelta(seconds=1)) == _slot(now)
        ),
        None,
    )


def _auxiliary_cut(ko: datetime, now: datetime) -> datetime | None:
    # Quarter-hour trigger. A warm-up revision can document late availability,
    # it never extends a betting cut or replaces a missing pre-cut roster.
    final = max(cuts(ko), default=None)
    if final and now < final and _slot(final - timedelta(seconds=1)) == _slot(now):
        return final
    if any(_slot(ko - timedelta(minutes=m)) == _slot(now) for m in (1080, 60, 45, 15)):
        return min(ko, _slot(now) + timedelta(minutes=_INTERVAL_MINUTES))
    return None


def calendar(
    conn: sqlite3.Connection, now: datetime, *, auxiliary: bool = False
) -> list[Target]:
    """Expected board from MatchCode independently of the available source pages."""
    now = now.astimezone(UTC)
    rows = fixtures.jc_board_rows_in_horizon(
        conn,
        business_dates=tuple(
            fixtures.beijing_business_date(now + timedelta(days=d))
            for d in ((-1, 0, 1, 2) if auxiliary else (0, 1, 2))
        ),
        kickoff_from_iso=now.isoformat(),
        kickoff_to_iso=(now + timedelta(days=3)).isoformat(),
    )
    get_cut = _auxiliary_cut if auxiliary else due_cut
    plans: dict[int, Target] = {}
    for row in rows:
        fid = int(row["fid"])
        ko = fixtures.kickoff_to_utc(row["kickoff"])
        if ko is None or not (cut := get_cut(ko, now)):
            continue
        identity = mapping.srct_identity(conn, fid, as_of=now.isoformat())
        status = fixtures.latest_match_sale_state_asof(conn, fid, now.isoformat())
        plans[fid] = Target(
            fid=fid,
            sid=identity.sid,
            confirmed_at=pit.utc_time(identity.confirmed_at),
            kickoff=ko,
            cutoff=cut,
            teams=mapping.decision_teams(conn, fid),
            stopped=status is not None and status["sale_state"] == "stopped",
        )
    counts = Counter(p.sid for p in plans.values())
    return [
        p
        if counts[p.sid] == 1
        else p.model_copy(update={"sid": None, "confirmed_at": None})
        for p in plans.values()
    ]


def _is_on_sale_asof(conn: sqlite3.Connection, fid: int, as_of_iso: str) -> bool:
    match_status = fixtures.latest_match_sale_state_asof(conn, fid, as_of_iso)
    if match_status is not None:
        return str(match_status["sale_state"]) == "on_sale"
    had_status = fixtures.latest_sale_status_asof(conn, fid, "had", as_of_iso)
    return had_status is not None and str(had_status["sale_state"]) == "on_sale"


def _fastlane_target(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    now_iso: str,
    now_ms: int,
    window_ms: int,
) -> Target | None:
    fid = int(row["fid"])
    ko = fixtures.kickoff_to_utc(row["kickoff"])
    if ko is None:
        return None
    stop_ms = sale_clock.sale_stop_ms(int(ko.timestamp() * 1000))
    if not (0 < stop_ms - now_ms <= window_ms):
        return None
    if not _is_on_sale_asof(conn, fid, now_iso):
        return None
    identity = mapping.srct_identity(conn, fid, as_of=now_iso)
    if identity.state != mapping.STATE_CONFIRMED or identity.sid is None:
        return None
    teams = mapping.decision_teams(conn, fid)
    if teams is None:
        return None
    return Target(
        fid=fid,
        sid=identity.sid,
        confirmed_at=pit.utc_time(identity.confirmed_at),
        kickoff=ko,
        cutoff=datetime.fromtimestamp(stop_ms / 1000, UTC),
        teams=teams,
        stopped=False,
    )


def fastlane_candidates(
    conn: sqlite3.Connection,
    now: datetime,
    *,
    window_ms: int = FASTLANE_WINDOW_MS,
    min_age: timedelta = FASTLANE_MIN_AGE,
) -> list[Target]:
    """
    Select in-window confirmed on-sale fixtures needing a pre-SaleStop refresh.

    Four gates (all pure DB reads, zero HTTP when empty):
    (a) 0 < (sale_stop_ms(kickoff_ms) - now_ms) <= window_ms (default 60m);
    (b) latest official Jingcai sale state as-of ``now`` is ``"on_sale"``;
    (c) ``SourceMatchLink`` (source='srct') is ``confirmed`` (skip candidate/unlinked);
    (d) at least one full-time sharp decision market (``1x2``, ``ah``, ``ou``) is
        missing a receipt for ``target.sid`` or the oldest of the three receipts
        is ``>= min_age`` old.
    """
    now = now.astimezone(UTC)
    now_iso = now.isoformat()
    now_ms = int(now.timestamp() * 1000)
    rows = fixtures.jc_board_rows_in_horizon(
        conn,
        business_dates=tuple(
            fixtures.beijing_business_date(now + timedelta(days=d))
            for d in (-1, 0, 1, 2)
        ),
        kickoff_from_iso=now_iso,
        kickoff_to_iso=(now + timedelta(days=3)).isoformat(),
    )
    preliminary = {
        target.fid: target
        for row in rows
        if (
            target := _fastlane_target(
                conn, row, now_iso=now_iso, now_ms=now_ms, window_ms=window_ms
            )
        )
        is not None
    }
    if not preliminary:
        return []
    sid_counts = Counter(target.sid for target in preliminary.values())
    unique_targets = {
        fid: target
        for fid, target in preliminary.items()
        if sid_counts[target.sid] == 1
    }
    if not unique_targets:
        return []
    receipts = latest_receipts_asof(
        conn, set(unique_targets), now, lookback=timedelta(days=3)
    )
    selected: list[Target] = []
    for fid, target in unique_targets.items():
        fixture_receipts = receipts.get(fid, {})
        matching_times = [
            page.received
            for market in MARKETS
            if (page := fixture_receipts.get(market)) is not None
            and page.target.sid == target.sid
        ]
        if (
            len(matching_times) == len(MARKETS)
            and (now - min(matching_times)) < min_age
        ):
            continue
        selected.append(target)
    return sorted(selected, key=lambda t: (t.cutoff, t.kickoff, t.fid))


def due_official(now: datetime) -> bool:
    """Reserve the preceding and following official polls across */2 and */5 ticks."""
    moment = now.astimezone(sale_clock.BEIJING)
    minute = moment.hour * _MINUTES_PER_HOUR + moment.minute
    return any(
        abs(minute - target) in _OFFICIAL_BAND for target in (*_EARLY, *_EVENING, _LAST)
    )


def valid_identity(conn: sqlite3.Connection, plan: Target, at: datetime) -> bool:
    """Reject a late confirmation, changed kickoff, withdrawn or reassigned link."""
    if (
        not plan.sid
        or not plan.teams
        or plan.teams != mapping.decision_teams(conn, plan.fid)
        or plan.stopped
        or plan.confirmed_at is None
        or plan.confirmed_at > at
    ):
        return False
    f = fixtures.get_fixture(conn, plan.fid)
    if f is None or fixtures.kickoff_to_utc(f["kickoff_utc"]) != plan.kickoff:
        return False
    current = mapping.srct_identity(conn, plan.fid)
    version = mapping.srct_identity(conn, plan.fid, as_of=at.isoformat())
    return all(
        i.sid == plan.sid and pit.utc_time(i.confirmed_at) == plan.confirmed_at
        for i in (current, version)
    )


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="microseconds")


def _sum(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _append(
    conn: sqlite3.Connection,
    source: str,
    key: str,
    at: datetime,
    body: str,
    ref: str | None = None,
) -> int:
    return fixtures.record_quote_observation(
        conn,
        ObservationInput(
            source=source,
            observed_at=_iso(at),
            endpoint=key,
            parse_version=_VERSION,
            raw_sha256=_sum(body),
            raw_ref=ref,
            summary=body,
        ),
    )


def record_attempt(
    conn: sqlite3.Connection, target: Target, market: Market, now: datetime, reason: str
) -> None:
    """Record a request or failure without advancing the quote clock."""
    with atomic(conn):
        _append(conn, _LOG, target.key(market), now, reason)


def published_keys(conn: sqlite3.Connection, at: datetime) -> set[str]:
    """Successful poll keys within this decision horizon, including withdrawals."""
    return {
        row[0]
        for row in conn.execute(
            """
        SELECT endpoint FROM quote_observations WHERE source=? AND parse_version=?
        AND observed_at BETWEEN ? AND ?
    """,
            (_LIVE, _VERSION, _iso(at - MAX_QUOTE_AGE), _iso(at)),
        )
    }


def publish(
    conn: sqlite3.Connection, page: Page, clock: Callable[[], datetime]
) -> bool:
    """Record the first actual read of the committed page, separate from receipt."""
    plan = page.target
    if (
        not page.requested
        <= page.received
        <= page.published
        < min(plan.kickoff, plan.cutoff)
        or any(q.moved and q.moved > page.received for q in page.prices)
        or not page.ref
        or len(page.digest) != _DIGEST_LEN
        or conn.in_transaction
    ):
        return False
    # Reuse the row across callers. Transactions never include a network request.
    body = page.model_dump_json()
    with atomic(conn):
        if not valid_identity(conn, plan, page.published):
            return False
        oid = _append(conn, "srct-staged", plan.key(page.market), page.received, body)
    row = conn.execute(
        "SELECT summary FROM quote_observations WHERE id=?", (oid,)
    ).fetchone()
    if row is None or row[0] != body:
        return False
    with atomic(conn):
        ready = clock()
        if not page.published <= ready < plan.cutoff or not valid_identity(
            conn, plan, ready
        ):
            return False
        approved = page.model_copy(update={"published": ready})
        _append(
            conn,
            _LIVE,
            plan.key(page.market),
            page.received,
            approved.model_dump_json(),
        )
    return True


def instrumented(conn: sqlite3.Connection, cut: datetime) -> bool:
    """Use the source/time index. Missing or failed polls never opt back into legacy."""
    return (
        conn.execute(
            """SELECT 1 FROM quote_observations WHERE source IN (?,?,?)
           AND observed_at<=? LIMIT 1""",
            (_LOG, _LIVE, _ACK, _iso(cut)),
        ).fetchone()
        is not None
    )


def _checked_page(row: sqlite3.Row) -> Page | None:
    if not row["summary"] or _sum(row["summary"]) != row["raw_sha256"]:
        return None
    try:
        page = Page.model_validate_json(row["summary"])
    except ValidationError:
        return None
    if (
        row["observed_at"] != _iso(page.received)
        or row["endpoint"] != page.target.key(page.market)
        or not page.requested <= page.received <= page.published < page.target.cutoff
    ):
        return None
    return page


def _damaged_scope(
    row: sqlite3.Row, cuts: dict[int, datetime]
) -> tuple[int, Market] | None:
    """Use the independent poll key to isolate an unreadable update."""
    endpoint = str(row["endpoint"])
    try:
        fid = int(endpoint.partition(":")[0])
    except ValueError:
        return None
    at = cuts.get(fid)
    if at and _iso(at - MAX_QUOTE_AGE) <= row["observed_at"] <= _iso(at):
        for market in ALL_MARKETS:
            if endpoint.endswith(":" + market):
                return fid, market
    return None


def latest(
    conn: sqlite3.Connection, cut_by_fixture: dict[int, datetime]
) -> dict[int, dict[Market, Page]]:
    """Resolve eligible full pages, including explicit withdrawals."""
    if not cut_by_fixture:
        return {}
    start = min(cut_by_fixture.values()) - MAX_QUOTE_AGE
    end = max(cut_by_fixture.values())
    result: dict[int, dict[Market, Page]] = {}
    ties: set[tuple[int, Market]] = set()
    rows = conn.execute(
        """
        SELECT observed_at,raw_sha256,summary,endpoint,raw_ref FROM quote_observations
        WHERE source=? AND parse_version=? AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC,id DESC
    """,
        (_LIVE, _VERSION, _iso(start), _iso(end)),
    )
    for row in rows:
        page = _checked_page(row)
        if page is None:
            # A newer unreadable observation may itself be the withdrawal.
            if scope := _damaged_scope(row, cut_by_fixture):
                fid, market = scope
                prior = result.get(fid, {}).get(market)
                if not prior or _iso(prior.received) <= row["observed_at"]:
                    ties.add(scope)
            continue
        plan = page.target
        at = cut_by_fixture.get(plan.fid)
        if (
            at is None
            or at - page.received > MAX_QUOTE_AGE
            or page.published > at
            or plan.confirmed_at is None
            or not valid_identity(conn, plan, at)
        ):
            continue
        group = result.setdefault(plan.fid, {})
        prev = group.setdefault(page.market, page)
        if prev.received == page.received and prev.prices != page.prices:
            ties.add((plan.fid, page.market))
    for fid, market in ties:
        result.get(fid, {}).pop(market, None)
    return result


def _damaged_market_scope(endpoint: str, fids: set[int]) -> tuple[int, Market] | None:
    try:
        fid = int(endpoint.partition(":")[0])
    except ValueError:
        return None
    if fid not in fids:
        return None
    for market in ALL_MARKETS:
        if endpoint.endswith(":" + market):
            return fid, market
    return None


def latest_receipts_asof(
    conn: sqlite3.Connection,
    fids: set[int],
    as_of: datetime,
    *,
    lookback: timedelta = timedelta(days=3),
) -> dict[int, dict[Market, Page]]:
    """
    Latest valid ``srct-decision`` receipt per ``(fid, market)`` up to ``as_of``.

    Unlike :func:`latest`, this reader does NOT drop pages older than
    ``MAX_QUOTE_AGE`` relative to wall-clock ``as_of``; callers inspect
    ``page.received`` explicitly to distinguish fresh vs. stale receipts
    (Ticket 11 Fix C). Explicit withdrawals and newer damaged rows still
    suppress older complete pages for the same ``(fid, market)``.
    """
    if not fids or pit.utc_time(as_of) is None:
        return {}
    start = as_of - lookback
    result: dict[int, dict[Market, Page]] = {}
    blocked: set[tuple[int, Market]] = set()
    rows = conn.execute(
        """
        SELECT observed_at,raw_sha256,summary,endpoint,raw_ref FROM quote_observations
        WHERE source=? AND parse_version=? AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC,id DESC
        """,
        (_LIVE, _VERSION, _iso(start), _iso(as_of)),
    )
    for row in rows:
        page = _checked_page(row)
        if page is None:
            scope = _damaged_market_scope(str(row["endpoint"]), fids)
            if scope is not None:
                prior = result.get(scope[0], {}).get(scope[1])
                if not prior or _iso(prior.received) <= row["observed_at"]:
                    blocked.add(scope)
            continue
        plan = page.target
        if (
            plan.fid not in fids
            or page.published > as_of
            or plan.confirmed_at is None
            or not valid_identity(conn, plan, as_of)
        ):
            continue
        group = result.setdefault(plan.fid, {})
        prev = group.setdefault(page.market, page)
        if prev.received == page.received and prev.prices != page.prices:
            blocked.add((plan.fid, page.market))
    for fid, market in blocked:
        result.get(fid, {}).pop(market, None)
    return result


class Play(_Record):
    """Per-play facts on the received page, separate from older deduplicated rows."""

    change: AwareDatetime | None
    closes: AwareDatetime | None
    status: str | None
    single: bool | None
    parlay: bool | None
    prices: dict[str, FiniteFloat]
    line: str | None


def _plays(match: jc_calculator.ParsedMatch) -> dict[str, Play]:
    return {
        q.market_code: Play(
            change=pit.utc_time(q.captured_at),
            closes=pit.utc_time(sw.closes_at),
            status=sw.status,
            single=sw.single,
            parlay=sw.all_up,
            prices=q.prices,
            line=q.goal_line,
        )
        for q in match.markets
        if (sw := match.pool_switches.get(q.market_code)) is not None
    }


class Listing(_Record):
    """Original kickoff and explicit listing state from this page."""

    kickoff: AwareDatetime
    business_date: str
    code: str
    on_sale: bool
    home: str
    away: str
    plays: dict[str, Play] = {}


class Official(_Record):
    """One complete published response, including a page that removed every event."""

    oid: int
    seen: AwareDatetime
    ready: AwareDatetime
    digest: str
    listings: dict[str, Listing]


def acknowledge_menu(
    conn: sqlite3.Connection,
    oid: int,
    matches: list[jc_calculator.ParsedMatch],
    clock: Callable[[], datetime],
) -> None:
    """Acknowledge only after the official listing transaction has committed."""
    if conn.in_transaction:
        raise RuntimeError("official listing not committed")
    row = conn.execute(
        """SELECT raw_sha256,observed_at,raw_ref FROM quote_observations
        WHERE id=? AND source='sporttery'""",
        (oid,),
    ).fetchone()
    if (
        row is None
        or not row["raw_ref"]
        or (received := pit.utc_time(row["observed_at"])) is None
    ):
        return
    counts = Counter(m.source_match_id for m in matches)
    listings: dict[str, Listing] = {}
    for m in matches:
        ko = pit.utc_time(m.kickoff_utc)
        if ko is not None and counts[m.source_match_id] == 1:
            listings[m.source_match_id] = Listing(
                kickoff=ko,
                business_date=m.business_date,
                code=m.code,
                on_sale=m.sell_status_raw == "1",
                home=m.home_team,
                away=m.away_team,
                plays=_plays(m),
            )
    with atomic(conn):
        at = clock()
        if at < received:
            return
        body = Official(
            oid=oid,
            seen=received,
            ready=at,
            digest=row["raw_sha256"],
            listings=listings,
        )
        _append(conn, _ACK, str(oid), at, body.model_dump_json())


def menu_receipt(conn: sqlite3.Connection, cut: datetime) -> Official | None:
    """Latest whole response. An incomplete new page never borrows the last listing."""
    if pit.utc_time(cut) is None:
        return None
    rows = conn.execute(
        """
        SELECT o.id,o.observed_at AS seen,a.observed_at AS ready,o.raw_sha256,
               a.summary,a.raw_sha256 AS checksum
        FROM quote_observations a JOIN quote_observations o
          ON o.id=CAST(a.endpoint AS INTEGER)
        WHERE a.source=? AND a.parse_version=? AND o.source='sporttery'
          AND a.observed_at BETWEEN ? AND ?
        ORDER BY o.observed_at DESC,o.id DESC
    """,
        (_ACK, _VERSION, _iso(cut - OFFICIAL_AGE), _iso(cut)),
    )
    newest: Official | None = None
    for row in rows:
        seen = pit.utc_time(row["seen"])
        if seen is None:
            return None
        if newest is not None and newest.seen > seen:
            continue
        menu = _parse_receipt(row, cut)
        if menu is None:
            return None
        if newest is None or seen > newest.seen:
            newest = menu
        elif newest.digest != menu.digest or newest.listings != menu.listings:
            # A storage ID cannot establish ordering within one source tick.
            return None
    return newest


def _parse_receipt(row: sqlite3.Row, cut: datetime) -> Official | None:
    if not row["summary"] or _sum(row["summary"]) != row["checksum"]:
        return None
    try:
        menu = Official.model_validate_json(row["summary"])
    except ValidationError:
        return None
    if (
        menu.oid != row["id"]
        or menu.digest != row["raw_sha256"]
        or menu.seen != pit.utc_time(row["seen"])
        or menu.ready != pit.utc_time(row["ready"])
        or not cut - OFFICIAL_AGE <= menu.seen <= menu.ready <= cut
    ):
        return None
    return menu


def normalize_since_utc(since_utc: str) -> str:
    """Validate and normalize an ISO-8601 aware timestamp to UTC for SQLite bounds."""
    parsed = datetime.fromisoformat(since_utc)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"since_utc must be timezone-aware ISO-8601: {since_utc!r}")
    utc_dt = parsed.astimezone(UTC)
    return utc_dt.isoformat(
        timespec="seconds" if utc_dt.microsecond == 0 else "microseconds"
    )


def forward_decision_cuts(
    conn: sqlite3.Connection, *, since_utc: str | None = None
) -> tuple[list[datetime], int]:
    """Return distinct ``sporttery-published`` cuts and ``srct-decision`` count."""
    if since_utc is not None:
        normalized_since = normalize_since_utc(since_utc)
        rows = conn.execute(
            """
            SELECT observed_at, summary, raw_sha256
            FROM quote_observations
            WHERE source = ? AND parse_version = ? AND observed_at >= ?
            ORDER BY observed_at ASC, id ASC
            """,
            (_ACK, _VERSION, normalized_since),
        ).fetchall()
        srct_count = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM quote_observations
                WHERE source = ? AND parse_version = ? AND observed_at >= ?
                """,
                (_LIVE, _VERSION, normalized_since),
            ).fetchone()[0]
        )
    else:
        rows = conn.execute(
            """
            SELECT observed_at, summary, raw_sha256
            FROM quote_observations
            WHERE source = ? AND parse_version = ?
            ORDER BY observed_at ASC, id ASC
            """,
            (_ACK, _VERSION),
        ).fetchall()
        srct_count = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM quote_observations
                WHERE source = ? AND parse_version = ?
                """,
                (_LIVE, _VERSION),
            ).fetchone()[0]
        )
    cuts_seen: dict[str, datetime] = {}
    for row in rows:
        summary = row["summary"]
        if not summary or _sum(str(summary)) != row["raw_sha256"]:
            continue
        try:
            menu = Official.model_validate_json(summary)
        except ValidationError:
            continue
        key = _iso(menu.ready)
        cuts_seen.setdefault(key, menu.ready)
    return [cuts_seen[k] for k in sorted(cuts_seen)], srct_count
