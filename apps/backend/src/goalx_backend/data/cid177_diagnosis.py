"""
Read-only 5-link ``cid177`` sharp anchor supply diagnostic & dev cross-calibration.

Strictly adheres to Ticket 11 / Ex-V4-10 / G6 / RPO=0 governance:
- Never modifies production sharp-anchor bookmaker whitelists.
- Never mixes ``propline:pinnacle`` into Source T primary coverage denominators.
- Conditional ``< 0.5pp`` Shin-probability overlap cross-calibration requires
  ``research_ledger.Access.require_development`` (fails closed on holdout/unknown).
- 100% read-only; zero deletes or mutations.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from goalx_backend.data import decision_supply, mapping, research_ledger
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import table_exists
from goalx_backend.odds_math import shin_implied

FirstCause = Literal[
    "ok",
    "unlinked",
    "raw_missing_cid",
    "incomplete_three_way",
    "silver_unmaterialized",
    "stale_at_cutoff",
]

PRIMARY_ANCHOR_CID = "177"
PRIMARY_ANCHOR_BOOK = f"srct:1x2:{PRIMARY_ANCHOR_CID}"
PROPLINE_SENTINEL_BOOK = "propline:pinnacle"
MAX_OVERLAP_MAE_PP = 0.5
_MIN_DECIMAL_ODDS = 1.0
_RAW_CID_RE_TEMPLATE = r'(?:^|["\'\s]){}|'


@dataclass(frozen=True)
class FixtureDiagnosis:
    """Five-link first-cause classification for one on-sale fixture."""

    fixture_id: int
    competition: str
    sid: str | None
    link_state: str
    first_cause: FirstCause
    detail: str
    raw_present: bool
    raw_has_cid: bool
    three_way_complete: bool
    silver_materialized: bool
    age_seconds: float | None
    stale_at_cutoff: bool
    propline_sentinel_present: bool = False


def _raw_contains_cid(raw: bytes, cid: str) -> bool:
    """Check whether raw Source T 1x2d JS payload contains a row for ``cid``."""
    text = raw.decode("utf-8", errors="replace")
    pattern = re.compile(rf'(?:["\']|\s){re.escape(cid)}\|')
    return pattern.search(text) is not None


def _parse_complete_cid_quotes(
    raw: bytes, cid: str
) -> tuple[float, float, float] | None:
    """Return ``(h, d, a)`` current prices if ``cid`` has a valid finite 3-way row."""
    text = raw.decode("utf-8", errors="replace")
    prefix = f"{cid}|"
    for match in re.finditer(r'"([^"]*)"', text):
        row = match.group(1)
        if not row.startswith(prefix):
            continue
        fields = row.split("|")
        if len(fields) < 13:  # noqa: PLR2004
            continue
        try:
            h, d, a = (float(fields[10]), float(fields[11]), float(fields[12]))
        except ValueError:
            return None
        if all(math.isfinite(x) and x > _MIN_DECIMAL_ODDS for x in (h, d, a)):
            return (h, d, a)
        return None
    return None


def _raw_1x2_artifact(
    store: CorpusStore | None,
    sid: str,
    *,
    sid_keys: dict[str, list[str]] | None = None,
) -> tuple[bytes | None, bool]:
    """Read newest shift/decision/bare raw 1x2d artifact for ``sid`` read-only."""
    if store is None:
        return None, False
    keys: list[str] = [sid]
    if sid_keys is not None:
        extras = sid_keys.get(sid, ())
    else:
        try:
            extras = [
                k
                for k in store.raw_keys("srct", "1x2d")
                if k == sid or k.startswith(f"{sid}@")
            ]
        except sqlite3.Error:
            extras = []
    for key in sorted(extras, reverse=True):
        if key not in keys:
            keys.append(key)
    for key in keys:
        if store.has("srct", "1x2d", key):
            try:
                return store.read_raw("srct", "1x2d", key, ext=".js"), True
            except (OSError, EOFError, KeyError, ValueError):
                return None, True
    return None, False


def _pending_repair_sids(store: CorpusStore | None) -> set[str]:
    if store is None:
        return set()
    try:
        state = store.remat_state()
        if not state:
            return set()
        repaired, _seq = CorpusStore.extract_pending_repairs(
            state, provider="srct", datasets=("1x2d",)
        )
        return {key.split("@", 1)[0] for key in repaired.get("1x2d", ())}
    except (sqlite3.Error, ValueError, KeyError):
        return set()


def _silver_1x2_watermark_ok(
    sid: str,
    store: CorpusStore | None,
    silver_sids: set[str] | None,
    pending_repairs: set[str],
) -> bool:
    if sid in pending_repairs:
        return False
    if silver_sids is not None:
        return sid in silver_sids
    if store is None:
        return True
    try:
        return store.bronze_sid_count("srct", "1x2d", "srct_1x2d_v1") >= 0
    except sqlite3.Error:
        return True


def _snapshot_1x2_status(
    conn: sqlite3.Connection,
    fixture_ids: set[int],
    as_of: datetime,
) -> tuple[dict[int, tuple[bool, datetime | None]], set[int]]:
    """
    Return ``({fid: (complete_3way, obs_dt)}, propline_fids)`` for ``cid177``.

    ``propline:pinnacle`` is tracked purely in ``propline_fids`` (informational)
    and NEVER merged into Source T primary ``cid177`` status.
    """
    if not (
        fixture_ids
        and table_exists(conn, "odds_snapshots")
        and table_exists(conn, "quote_observations")
    ):
        return {}, set()
    cutoff = as_of.astimezone(UTC).isoformat()
    placeholders = ",".join("?" for _ in fixture_ids)
    ordered = sorted(fixture_ids)
    rows = conn.execute(
        f"""
        SELECT o.fixture_id, o.source, o.selection_code, o.odds,
               o.observation_id, r.observed_at
        FROM odds_snapshots o
        JOIN quote_observations r ON r.id = o.observation_id
        WHERE o.fixture_id IN ({placeholders})
          AND o.market_code = 'had'
          AND o.source IN ('srct:1x2:177', 'propline:pinnacle')
          AND julianday(r.observed_at) <= julianday(?)
        ORDER BY r.observed_at DESC, o.observation_id DESC
        """,  # noqa: S608 - literal table names, parameterized values
        (*ordered, cutoff),
    ).fetchall()
    by_obs: dict[tuple[int, int], tuple[dict[str, float], datetime | None]] = {}
    propline_fids: set[int] = set()
    latest_obs: dict[int, int] = {}
    for row in rows:
        fid = int(row["fixture_id"])
        src = str(row["source"])
        if src == PROPLINE_SENTINEL_BOOK:
            propline_fids.add(fid)
            continue
        obs_id = int(row["observation_id"])
        latest_obs.setdefault(fid, obs_id)
        if obs_id != latest_obs[fid]:
            continue
        obs_dt: datetime | None = None
        obs_raw = row["observed_at"]
        if isinstance(obs_raw, str) and obs_raw:
            try:
                obs_dt = datetime.fromisoformat(obs_raw)
                if obs_dt.tzinfo is None:
                    obs_dt = obs_dt.replace(tzinfo=UTC)
            except ValueError:
                obs_dt = None
        prices, _ = by_obs.get((fid, obs_id), ({}, obs_dt))
        prices[str(row["selection_code"])] = float(row["odds"])
        by_obs[(fid, obs_id)] = (prices, obs_dt)
    status: dict[int, tuple[bool, datetime | None]] = {}
    for fid, obs_id in latest_obs.items():
        prices, obs_dt = by_obs[(fid, obs_id)]
        complete = set(prices.keys()) == {"h", "d", "a"} and all(
            math.isfinite(prices[k]) and prices[k] > _MIN_DECIMAL_ODDS
            for k in ("h", "d", "a")
        )
        status[fid] = (complete, obs_dt)
    return status, propline_fids


def classify_fixture_supply(  # noqa: PLR0913 explicit 5-link keyword inputs
    *,
    fixture_id: int,
    competition: str,
    sid: str | None,
    link_state: str,
    raw_present: bool,
    raw_has_cid: bool,
    three_way_complete: bool,
    silver_materialized: bool,
    quote_observed_at: datetime | None,
    as_of: datetime,
    max_quote_age: timedelta = decision_supply.MAX_QUOTE_AGE,
    propline_sentinel_present: bool = False,
) -> FixtureDiagnosis:
    """Pure 5-link exact first-cause classifier for one fixture."""
    age_s: float | None = None
    stale = False
    if quote_observed_at is not None:
        obs_utc = (
            quote_observed_at.replace(tzinfo=UTC)
            if quote_observed_at.tzinfo is None
            else quote_observed_at.astimezone(UTC)
        )
        age_s = max(0.0, (as_of.astimezone(UTC) - obs_utc).total_seconds())
        stale = age_s > max_quote_age.total_seconds()

    if link_state != mapping.STATE_CONFIRMED or not sid:
        cause: FirstCause = "unlinked"
        detail = f"link_state={link_state}"
    elif raw_present and not raw_has_cid:
        cause = "raw_missing_cid"
        detail = f"raw_present_without_cid{PRIMARY_ANCHOR_CID}"
    elif not raw_present and not three_way_complete and quote_observed_at is None:
        cause = "raw_missing_cid"
        detail = f"no_raw_or_receipt_for_cid{PRIMARY_ANCHOR_CID}"
    elif not three_way_complete:
        cause = "incomplete_three_way"
        detail = f"cid{PRIMARY_ANCHOR_CID}_incomplete_or_invalid_three_way"
    elif not silver_materialized:
        cause = "silver_unmaterialized"
        detail = f"sid={sid}_pending_silver_or_repair"
    elif stale or age_s is None:
        cause = "stale_at_cutoff"
        detail = (
            f"age_s={round(age_s, 1)}>{int(max_quote_age.total_seconds())}"
            if age_s is not None
            else "missing_receipt_timestamp"
        )
    else:
        cause = "ok"
        detail = f"fresh_age_s={round(age_s, 1)}"

    return FixtureDiagnosis(
        fixture_id=fixture_id,
        competition=competition,
        sid=sid,
        link_state=link_state,
        first_cause=cause,
        detail=detail,
        raw_present=raw_present,
        raw_has_cid=raw_has_cid,
        three_way_complete=three_way_complete,
        silver_materialized=silver_materialized,
        age_seconds=round(age_s, 1) if age_s is not None else None,
        stale_at_cutoff=stale,
        propline_sentinel_present=propline_sentinel_present,
    )


def _diagnose_one_fixture(  # noqa: PLR0913 explicit per-fixture context inputs
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    store: CorpusStore | None,
    silver_sids: set[str] | None,
    sid_keys: dict[str, list[str]],
    receipts: dict[int, dict[decision_supply.Market, decision_supply.Page]],
    snap_status: dict[int, tuple[bool, datetime | None]],
    propline_fids: set[int],
    pending_repairs: set[str],
    current: datetime,
) -> FixtureDiagnosis:
    fid = int(row["id"])
    comp = str(row["competition"] or "未知")
    identity = mapping.srct_identity(conn, fid, as_of=current.isoformat())
    sid = identity.sid
    link_state = identity.state

    raw_bytes: bytes | None = None
    raw_present = False
    raw_has_cid = False
    raw_complete = False
    if sid and link_state == mapping.STATE_CONFIRMED:
        raw_bytes, raw_present = _raw_1x2_artifact(store, sid, sid_keys=sid_keys)
        if raw_bytes is not None:
            raw_has_cid = _raw_contains_cid(raw_bytes, PRIMARY_ANCHOR_CID)
            raw_complete = (
                _parse_complete_cid_quotes(raw_bytes, PRIMARY_ANCHOR_CID) is not None
            )

    page_1x2 = receipts.get(fid, {}).get("1x2")
    if page_1x2 is not None:
        matches = [p for p in page_1x2.prices if p.bookmaker == PRIMARY_ANCHOR_BOOK]
        page_has_177 = bool(matches)
        vals = matches[0].values if matches else ()
        page_complete = len(vals) == 3 and all(  # noqa: PLR2004
            math.isfinite(v) and v > _MIN_DECIMAL_ODDS for v in vals
        )
        raw_present = True
        raw_has_cid = raw_has_cid or page_has_177
        three_way_complete = page_complete
        obs_dt: datetime | None = page_1x2.received
    elif fid in snap_status:
        snap_complete, obs_dt = snap_status[fid]
        raw_present = True
        raw_has_cid = True
        three_way_complete = snap_complete
    else:
        three_way_complete = raw_complete
        obs_dt = None

    silver_ok = (
        _silver_1x2_watermark_ok(sid, store, silver_sids, pending_repairs)
        if sid
        else False
    )
    return classify_fixture_supply(
        fixture_id=fid,
        competition=comp,
        sid=sid,
        link_state=link_state,
        raw_present=raw_present,
        raw_has_cid=raw_has_cid,
        three_way_complete=three_way_complete,
        silver_materialized=silver_ok,
        quote_observed_at=obs_dt,
        as_of=current,
        propline_sentinel_present=fid in propline_fids,
    )


def diagnose_onsale_cid177(
    conn: sqlite3.Connection,
    *,
    store: CorpusStore | None = None,
    silver_sids: set[str] | None = None,
    now: datetime | None = None,
    days: int = 3,
) -> dict[str, Any]:
    """
    Run read-only 5-link ``cid177`` supply diagnosis over the on-sale window.

    ``propline:pinnacle`` is excluded from Source T primary denominators.
    """
    current = (now or datetime.now(UTC)).astimezone(UTC)
    if not (table_exists(conn, "fixtures") and table_exists(conn, "competitions")):
        return {
            "checked_at": current.isoformat(),
            "primary_anchor": PRIMARY_ANCHOR_BOOK,
            "propline_excluded_from_denominator": True,
            "total_fixtures": 0,
            "primary_ok_n": 0,
            "primary_ok_pct": 0.0,
            "propline_sentinel_n": 0,
            "cause_counts": {},
            "fixtures": [],
        }

    start_iso = (current - timedelta(days=1)).isoformat(timespec="seconds")
    end_iso = (current + timedelta(days=days)).isoformat(timespec="seconds")
    rows = conn.execute(
        """
        SELECT f.id, c.name AS competition
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        WHERE f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        ORDER BY f.kickoff_utc, f.id
        """,
        (start_iso, end_iso),
    ).fetchall()
    fids = {int(r["id"]) for r in rows}
    receipts = (
        decision_supply.latest_receipts_asof(conn, fids, current)
        if fids and table_exists(conn, "quote_observations")
        else {}
    )
    snap_status, propline_fids = _snapshot_1x2_status(conn, fids, current)
    pending_repairs = _pending_repair_sids(store)
    sid_keys: dict[str, list[str]] = {}
    if store is not None:
        try:
            for key in store.raw_keys("srct", "1x2d"):
                sid_keys.setdefault(key.split("@", 1)[0], []).append(key)
        except sqlite3.Error:
            sid_keys = {}
    items = [
        _diagnose_one_fixture(
            conn,
            row,
            store=store,
            silver_sids=silver_sids,
            sid_keys=sid_keys,
            receipts=receipts,
            snap_status=snap_status,
            propline_fids=propline_fids,
            pending_repairs=pending_repairs,
            current=current,
        )
        for row in rows
    ]

    counts = Counter(item.first_cause for item in items)
    total = len(items)
    ok_n = counts.get("ok", 0)
    return {
        "checked_at": current.isoformat(),
        "primary_anchor": PRIMARY_ANCHOR_BOOK,
        "propline_excluded_from_denominator": True,
        "total_fixtures": total,
        "primary_ok_n": ok_n,
        "primary_ok_pct": round((ok_n / total) * 100.0, 1) if total > 0 else 0.0,
        "propline_sentinel_n": sum(
            1 for item in items if item.propline_sentinel_present
        ),
        "cause_counts": dict(sorted(counts.items())),
        "fixtures": [asdict(item) for item in items],
    }


def cross_calibrate_candidate_anchors(
    samples: Sequence[Mapping[str, Any]],
    *,
    access: research_ledger.Access,
    candidate_cids: Iterable[str],
    threshold_pp: float = MAX_OVERLAP_MAE_PP,
) -> dict[str, Any]:
    """
    Read-only dev-set Shin-probability overlap calibration vs ``cid177``.

    Strictly guarded by ``research_ledger.Access.require_development`` so
    sealed holdout/unknown fixtures fail closed. Never modifies production
    sharp-anchor whitelists — output is review evidence for Ticket 12 (G6).
    """
    entities = sorted(
        {str(s["entity_id"]) for s in samples if s.get("entity_id") is not None}
    )
    if not entities:
        return {
            "reference_cid": PRIMARY_ANCHOR_CID,
            "threshold_pp": threshold_pp,
            "whitelist_modified": False,
            "candidates": [],
        }
    access.require_development(entities)

    diffs_by_cid: dict[str, list[float]] = {str(cid): [] for cid in candidate_cids}
    for sample in samples:
        quotes = sample.get("quotes")
        if not isinstance(quotes, Mapping):
            continue
        ref = quotes.get(PRIMARY_ANCHOR_CID)
        if not (
            isinstance(ref, (tuple, list))
            and len(ref) == 3  # noqa: PLR2004
            and all(isinstance(v, (int, float)) and v > _MIN_DECIMAL_ODDS for v in ref)
        ):
            continue
        ref_probs = shin_implied((float(ref[0]), float(ref[1]), float(ref[2])))
        for cid, bucket in diffs_by_cid.items():
            cand = quotes.get(cid)
            if not (
                isinstance(cand, (tuple, list))
                and len(cand) == 3  # noqa: PLR2004
                and all(
                    isinstance(v, (int, float)) and v > _MIN_DECIMAL_ODDS for v in cand
                )
            ):
                continue
            cand_probs = shin_implied((float(cand[0]), float(cand[1]), float(cand[2])))
            mae_pp = (
                sum(abs(c - r) for c, r in zip(cand_probs, ref_probs, strict=True))
                / 3.0
                * 100.0
            )
            bucket.append(mae_pp)

    candidates: list[dict[str, Any]] = []
    for cid, errs in sorted(diffs_by_cid.items()):
        if not errs:
            candidates.append(
                {
                    "cid": cid,
                    "overlap_n": 0,
                    "mae_pp": None,
                    "p95_abs_pp": None,
                    "max_abs_pp": None,
                    "within_threshold": False,
                }
            )
            continue
        ordered = sorted(errs)
        p95_idx = min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)
        mae = sum(ordered) / len(ordered)
        candidates.append(
            {
                "cid": cid,
                "overlap_n": len(ordered),
                "mae_pp": round(mae, 4),
                "p95_abs_pp": round(ordered[p95_idx], 4),
                "max_abs_pp": round(ordered[-1], 4),
                "within_threshold": mae < threshold_pp,
            }
        )
    return {
        "reference_cid": PRIMARY_ANCHOR_CID,
        "threshold_pp": threshold_pp,
        "whitelist_modified": False,
        "candidates": candidates,
    }
