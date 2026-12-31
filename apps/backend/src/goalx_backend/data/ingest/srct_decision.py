"""Bounded, decision-first phase of the existing quarter-hour Source T shift."""

from __future__ import annotations

import hashlib
import math
import random
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
from limits.strategies import MovingWindowRateLimiter

from goalx_backend.config import Settings
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import mapping
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import fotmob, srct, srct_market, srct_odds, team_news
from goalx_backend.rate_limit import PRIORITY_LIVE, PriorityTokenBucket

_DATASETS: dict[supply.FtMarket, str] = {
    "1x2": srct.ODDS_DATASET,
    "ah": srct.ASIANODDS_DATASET,
    "ou": srct.OVERDOWN_DATASET,
}
_ANCHORS = {"1x2": "177", "ah": "47", "ou": "47"}
_CURRENT_END = 13
_MIN_PRICE = 1.01
_BUFFER = timedelta(seconds=30)
_MAX_WAIT = 60.0


def _main(payload: dict[str, object], seen: datetime) -> tuple[supply.Price, ...]:
    """Only the current columns can refresh a quote."""
    games = [
        str(row).split("|") for row in cast("list[object]", payload.get("game", []))
    ]
    counts = Counter(g[0].strip() for g in games)
    available: list[supply.Price] = []
    for game in games:
        cid = game[0].strip()
        if len(game) < _CURRENT_END or not cid.isdigit() or counts[cid] != 1:
            continue
        try:
            h, d, a = map(float, game[10:13])
        except ValueError:
            continue
        if not all(math.isfinite(p) and p > _MIN_PRICE for p in (h, d, a)):
            continue
        ms = srct_odds.stated_last_change_ms(game)
        moved = datetime.fromtimestamp(ms / 1000, UTC) if ms is not None else None
        if moved and moved > seen:
            continue
        available.append(
            supply.Price(bookmaker=f"srct:1x2:{cid}", values=(h, d, a), moved=moved)
        )
    return tuple(available)


def _lines(
    payload: dict[str, object], market: supply.FtMarket, seen: datetime, ko: datetime
) -> tuple[supply.Price, ...]:
    books = cast("list[dict[str,object]]", payload.get("books", []))
    report = srct_market.SilverMarketReport()
    result: dict[tuple[str, float], supply.Price | None] = {}
    for book in books:
        if not str(book.get("cid", "")).isdigit() or "封" in str(
            book.get("name_raw", "")
        ):
            continue
        row = srct_market.quote_row(
            market,
            book,
            {"fetched_at": seen.isoformat()},
            int(ko.timestamp() * 1000),
            report,
        )
        fields = [
            row[f"latest_{field}"] for field in ("line", "home_water", "away_water")
        ]
        if not all(isinstance(p, (float, int)) and math.isfinite(p) for p in fields):
            continue
        line, h, a = cast("list[float]", fields)
        if min(h, a) <= 0:
            continue
        name = str(row["bookmaker_id"])
        item = supply.Price(bookmaker=name, values=(line, h, a))
        key = name, line
        result[key] = None if key in result and result[key] != item else item
    return tuple(p for p in result.values() if p is not None)


def _outcome(market: supply.FtMarket, prices: tuple[supply.Price, ...]) -> str:
    if not prices:
        return "withdrawn"
    if any(p.bookmaker.endswith(":" + _ANCHORS[market]) for p in prices):
        return "published"
    return "missing_anchor"


@dataclass(slots=True)
class Collector:
    """One shared cap and limiter with an independent real receipt clock."""

    conn: sqlite3.Connection
    store: CorpusStore
    fetchers: Mapping[str, Callable[[str], bytes]]
    limiter: MovingWindowRateLimiter
    bucket: PriorityTokenBucket | None
    budget: srct.NightBudget
    sleep: Callable[[float], None]
    clock: Callable[[], datetime]
    parse_kickoff: Callable[[object], datetime | None]
    jitter: tuple[float, float] | None = None
    rng: random.Random | None = None
    attempts: int = 0
    raw_new: int = 0

    def _allow(self, deadline: datetime) -> bool:
        remain = (deadline - self.clock() - _BUFFER).total_seconds()
        if remain <= 0 or self.budget.requests + 1 >= self.budget.request_cap:
            return False
        if self.bucket and not self.bucket.acquire(
            PRIORITY_LIVE, timeout=min(remain, _MAX_WAIT)
        ):
            return False
        if not self.limiter.hit(srct.REQUEST_WINDOW):
            wait = max(
                0.05,
                float(self.limiter.get_window_stats(srct.REQUEST_WINDOW).reset_time)
                - time.time(),
            )
            if wait >= min(remain, _MAX_WAIT):
                return False
            self.sleep(wait)
            if not self.limiter.hit(srct.REQUEST_WINDOW):
                return False
        return self.clock() + _BUFFER < deadline

    def _archive(
        self,
        dataset: str,
        plan: supply.Target,
        raw: bytes,
        seen: datetime,
        payload: dict[str, object],
    ) -> tuple[str, str]:
        digest = hashlib.sha256(raw).hexdigest()
        key = f"{plan.sid}@decision-{digest}"
        ext = next(s.ext for s in srct.SPEC_ENDPOINTS if s.dataset == dataset)
        args = (srct.SRCT_PROVIDER, dataset, key)
        if not self.store.has(*args):
            self.store.ingest_raw(*args, raw, ext=ext)
            self.raw_new += 1
            self.store.append_bronze(
                srct.SRCT_PROVIDER,
                dataset,
                [
                    {
                        "provider": srct.SRCT_PROVIDER,
                        "dataset": dataset,
                        "sid": plan.sid,
                        "fetched_at": seen.isoformat(),
                        "parser_version": srct.BRONZE_VERSIONS[dataset],
                        "raw_sha": digest,
                        "payload": payload,
                    }
                ],
            )
        if (
            self.store.raw_sha(*args) != digest
            or self.store.read_raw(*args, ext=ext) != raw
        ):
            raise ValueError("archive digest mismatch")
        return digest, f"{srct.SRCT_PROVIDER}/{dataset}/{key}{ext}"

    def _take(  # noqa: PLR0911 逐处返回首失原因
        self, plan: supply.Target, market: supply.FtMarket
    ) -> str:
        dataset = _DATASETS[market]
        sid = plan.sid
        if (
            not sid
            or plan.teams is None
            or not supply.valid_identity(self.conn, plan, self.clock())
        ):
            return "identity"
        if not self._allow(plan.cutoff - supply.RESERVE):
            return "quota_or_deadline"
        if self.conn.in_transaction:
            raise RuntimeError("network inside write transaction")
        supply.record_attempt(self.conn, plan, market, self.clock(), "requested")
        requested = self.clock()
        if requested + _BUFFER + supply.RESERVE >= plan.cutoff:
            return "quota_or_deadline"
        self.budget.charge()
        self.attempts += 1
        body = self.fetchers[dataset](sid)
        if self.jitter is not None:
            jitter_rng = self.rng if self.rng is not None else random.Random()  # noqa: S311
            self.sleep(jitter_rng.uniform(*self.jitter))
        seen = self.clock()
        payload = srct.endpoint_wiring(dataset)[1](body)
        if market == "1x2":
            meta = cast("dict[str,object]", payload.get("meta") or {})
            parsed_ko = self.parse_kickoff(meta.get("match_time"))
            max_drift = (
                mapping.LIVE_KICKOFF_MAX_DRIFT_SECONDS
                if mapping.is_live_shift_link(self.conn, plan.fid)
                else 0
            )
            ko_ok = (
                parsed_ko is not None
                and abs((parsed_ko - plan.kickoff).total_seconds()) <= max_drift
            )
            if (
                str(meta.get("schedule_id")) != sid
                or not ko_ok
                or tuple(meta.get(k) for k in ("home", "away", "league")) != plan.teams
            ):
                return "changed_fixture"
            prices = _main(payload, seen)
        else:
            # The per-book detail link carries the schedule id on multi-line pages.
            event_ids = set(re.findall(rb"[?&]id=(\d+)(?:&|\x22|\x27|>)", body))
            if payload.get("books") and event_ids != {sid.encode()}:
                return "changed_fixture"
            prices = _lines(payload, market, seen, plan.kickoff)
        digest, ref = self._archive(dataset, plan, body, seen, payload)
        page = supply.Page(
            target=plan,
            market=market,
            requested=requested,
            received=seen,
            published=self.clock(),
            digest=digest,
            ref=ref,
            prices=prices,
        )
        if not supply.publish(self.conn, page, self.clock):
            return "late_or_invalidated"
        return _outcome(market, prices)

    def _attempt(self, plan: supply.Target, market: supply.FtMarket) -> str:
        try:
            return self._take(plan, market)
        except (
            httpx.HTTPError,
            srct.SrctContentError,
            ValueError,
            EOFError,
            OSError,
        ) as exc:
            return type(exc).__name__

    def run_news(
        self, plans: list[supply.Target], resolve: team_news.Resolve | None
    ) -> dict[str, int]:
        """Only spend spare slots after the price queue. Never move a sales cut."""
        counts: Counter[str] = Counter()
        for plan in sorted(plans, key=lambda t: (t.cutoff, t.fid)):
            if not plan.sid or not supply.valid_identity(self.conn, plan, self.clock()):
                counts["news_unbound"] += 1
                continue
            if self.conn.in_transaction:
                raise RuntimeError("network inside write transaction")
            if not self._allow(plan.cutoff - supply.RESERVE):
                counts["news_late_or_quota"] += 1
                continue
            self.budget.charge()
            self.attempts += 1
            try:
                body = self.fetchers[srct.STATS_DATASET](plan.sid)
                seen = self.clock()
                if seen >= plan.kickoff or not supply.valid_identity(
                    self.conn, plan, seen
                ):
                    raise ValueError("expired or changed news identity")
                ctx = team_news.Context(
                    plan.sid,
                    plan.kickoff,
                    seen,
                    hashlib.sha256(body).hexdigest(),
                    "srct",
                )
                sheet = team_news.capture_srct(
                    self.store, ctx, body, resolve, self.clock
                )
                counts["news_confirmed" if sheet.confirmed else "news_incomplete"] += 1
                self.raw_new += 1
            except (
                httpx.HTTPError,
                srct.SrctContentError,
                ValueError,
                OSError,
                sqlite3.Error,
            ):
                counts["news_failed"] += 1
                try:
                    self.budget.note(True)
                except srct.CircuitOpen:
                    break
            else:
                self.budget.note(False)
        return dict(counts)

    def supplement(
        self, plans: list[supply.Target], client: httpx.Client, settings: Settings
    ) -> int:
        """Use remaining budget on linked FotMob revisions. Respect rate-limit stops."""
        if not plans or not settings.fotmob_enabled or self.conn.in_transaction:
            return 0
        links = mapping.confirmed_external_links(self.conn, "fotmob", at=self.clock())
        reverse = {sid: mid for mid, sid in links.items()}
        counts = Counter(links.values())
        fetched = 0
        for plan in plans:
            if (
                not plan.sid
                or counts[plan.sid] != 1
                or not supply.valid_identity(self.conn, plan, self.clock())
            ):
                continue
            if not self._allow(plan.cutoff - supply.RESERVE):
                break
            self.budget.charge()
            self.attempts += 1
            result = fotmob.collect_match_details(
                self.store,
                settings,
                client,
                [reverse[plan.sid]],
                sid_map=links,
                clock=self.clock,
                kickoff=plan.kickoff,
                refresh=True,
            )
            fetched += result.fetched
            if result.stopped:
                break
        return fetched

    def run(
        self, plans: list[supply.Target], *, ignore_published: bool = False
    ) -> dict[str, int]:
        """Exhaust main 1X2 first, then AH and OU, including empty and failed keys."""
        counts: Counter[str] = Counter()
        done = (
            set()
            if ignore_published
            else supply.published_keys(self.conn, self.clock())
        )
        ordered = sorted(plans, key=lambda t: (t.cutoff, t.kickoff, t.fid))
        broken = False
        for market in supply.MARKETS:
            for plan in ordered:
                counts["expected"] += 1
                if plan.key(market) in done:
                    counts["already_published"] += 1
                    continue
                if broken:
                    status = "circuit"
                elif plan.stopped:
                    status = "stopped"
                elif market != "1x2" and plan.key("1x2") not in done:
                    status = "missing_main_page"
                else:
                    before = self.attempts
                    status = self._attempt(plan, market)
                    if status in ("published", "withdrawn", "missing_anchor"):
                        done.add(plan.key(market))
                    if self.attempts != before:
                        try:
                            self.budget.note(plan.key(market) not in done)
                        except srct.CircuitOpen:
                            broken = True
                counts[status] += 1
                supply.record_attempt(self.conn, plan, market, self.clock(), status)
        return dict(counts)
