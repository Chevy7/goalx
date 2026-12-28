"""PropLine 只作哨兵。原件、人工签认版本和同一观测三向的共同边界。"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import unicodedata
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from goalx_backend.data import fixtures, identity_exclusions, observations
from goalx_backend.modelling import team_align

VERSION = "propline_h2h_v2"
WINDOW = timedelta(minutes=20)
_SIDE_COUNT = 3
_MAX_PRICE = 1_000_000_000
CLUB_TOKENS = frozenset(
    [
        "fc",
        "cf",
        "afc",
        "fk",
        "sc",
        "ac",
        "bk",
        "sk",
        "cd",
        "ca",
        "sd",
        "ud",
        "us",
        "ss",
        "if",
    ]
)


def american_to_decimal(price: float) -> float | None:
    """美式赔率 → 小数赔率；0/非法返回 None（无价不伪造）。"""
    if isinstance(price, bool) or not math.isfinite(price):
        return None
    if price > 0:
        return round(1 + price / 100, 4)
    if price < 0:
        return round(1 + 100 / abs(price), 4)
    return None


def _normalize_name(name: str) -> str:
    """队名归一：剥音符、casefold、去通用俱乐部词（FC Sabah → sabah）。"""
    folded = (
        unicodedata.normalize("NFKD", name)
        .encode("ascii", "ignore")
        .decode()
        .casefold()
    )
    return " ".join(t for t in folded.split() if t not in CLUB_TOKENS)


def _as_dict(value: object) -> dict[str, object]:
    """JSON 值窄化（非 dict 视为空——防御坏行，jc_srct_identity 同则）。"""
    if isinstance(value, dict):
        return cast("dict[str, object]", value)
    return {}


def _get_str(holder: dict[str, object], key: str) -> str:
    """嵌套字段 → str（None/缺省 → 空串）。"""
    value = holder.get(key)
    return value if isinstance(value, str) else ""


def scalar(holder: dict[str, object], key: str) -> str:
    """嵌套字段 → 标量串（str/int/float；事件 id 是 int——None/缺省空串）。"""
    value = holder.get(key)
    if type(value) in (str, int):
        return str(value)
    return ""


def stamp(value: object) -> datetime | None:
    """仅解析有时区的时点。"""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(UTC) if dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def fingerprint(data: object) -> str:
    """取规范 JSON 的稳定摘要。"""
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def items(value: object) -> list[dict[str, object]]:
    """解析对象列表，不将文本当成列表。"""
    if not isinstance(value, list):
        return []
    return [_as_dict(v) for v in cast("list[object]", value)]


def _active(item: dict[str, object]) -> bool:
    return (
        not any(
            item.get(k)
            for k in ("live", "is_outright", "suspended", "suspended_at", "in_play")
        )
        and item.get("active") is not False
    )


def _line_prices(  # noqa: PLR0911 逐项拒绝外部无效输入
    market: dict[str, object], home: str, away: str
) -> dict[str, float] | None:
    outcomes = items(market.get("outcomes"))
    if (
        len(outcomes) != _SIDE_COUNT
        or not _active(market)
        or market.get("period") not in (None, "full_time", "full_game", "90")
    ):
        return None
    if market.get("line_type") not in (None, "main") or market.get("team") is not None:
        return None
    prices: dict[str, float] = {}
    roles = {home: "home", away: "away", "draw": "draw"}
    for outcome in outcomes:
        role = roles.get(_normalize_name(_get_str(outcome, "name")))
        if role is None or role[0] in prices or outcome.get("side", role) != role:
            return None
        if (
            not _active(outcome)
            or outcome.get("point") is not None
            or outcome.get("book_version") != outcomes[0].get("book_version")
        ):
            return None
        value = outcome.get("price")
        if not isinstance(value, (int, float)) or abs(value) > _MAX_PRICE:
            return None
        price = american_to_decimal(value)
        if price is None or price <= 1:
            return None
        prices[role[0]] = price
    return prices


def outcome_prices(event: dict[str, Any]) -> dict[str, dict[str, float]]:
    """时间近、side 齐或某一侧能认出均不足以给另一侧定名。"""
    home, away = (
        _normalize_name(_get_str(event, key)) for key in ("home_team", "away_team")
    )
    if not _active(event) or len({"", home, away, "draw"}) != _SIDE_COUNT + 1:
        return {}
    books: dict[str, dict[str, float]] = {}
    seen: set[str] = set()
    for book in items(event.get("bookmakers")):
        key = _get_str(book, "key").strip().casefold()
        if not key or key in seen:
            books.pop(key, None)
            continue
        seen.add(key)
        markets = [m for m in items(book.get("markets")) if m.get("key") == "h2h"]
        if len(markets) == 1 and _active(book):
            prices = _line_prices(markets[0], home, away)
            if prices is not None:
                books[key] = prices
    return books


def archive(root: Path, row: sqlite3.Row) -> list[dict[str, object]] | None:
    """引用必须指向本来源的内容寻址原件。坏页不等同于空页。"""
    ref = row["raw_ref"]
    if ref != f"propline/{row['raw_sha256']}.json.gz":
        return None
    try:
        body = observations.read_raw(root, ref)
        if observations.sha256_hex(body) != row["raw_sha256"]:
            return None
        page: object = json.loads(body)
    except (ValueError, OSError, EOFError, zlib.error):
        return None
    if not isinstance(page, list):
        return None
    return items(page)


def fixture(conn: sqlite3.Connection, fid: int) -> sqlite3.Row | None:
    """加载官方队伍、赛事与当前开球版本。"""
    return conn.execute(
        """
      SELECT f.*,c.odds_api_sport_key AS sport FROM fixtures f
      JOIN competitions c ON c.id=f.competition_id WHERE f.id=?
      """,
        (fid,),
    ).fetchone()


def independent_names(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """同名异队、剔除过的别名和自动学习的名字不可自证。"""
    owners: dict[str, set[int]] = {}
    blocked = {
        (tid, _normalize_name(alias))
        for tid, alias, _ in identity_exclusions.excluded_aliases(conn)
    }
    for tid, aliases in team_align.trusted_alias_sets(conn).items():
        for alias in aliases:
            name = _normalize_name(alias)
            if name and (tid, name) not in blocked:
                owners.setdefault(name, set()).add(tid)
    result: dict[int, set[str]] = {}
    for name, tids in owners.items():
        if len(tids) == 1:
            result.setdefault(next(iter(tids)), set()).add(name)
    return result


def scope(row: sqlite3.Row, names: dict[int, set[str]]) -> dict[str, Any]:
    """冻结批准所依赖的官方身份与可信别名。"""
    return {
        "fixture_id": row["id"],
        "competition": row["competition_id"],
        "sport_key": row["sport"],
        "kickoff_utc": row["kickoff_utc"],
        "home": row["home_team_id"],
        "away": row["away_team_id"],
        "home_names": sorted(names.get(row["home_team_id"], set())),
        "away_names": sorted(names.get(row["away_team_id"], set())),
    }


def checks(scope: dict[str, Any], event: dict[str, Any]) -> dict[str, bool]:
    """两队必须独立同向，赛事与开球窗口也必须同时成立。"""
    home, away = (
        _normalize_name(_get_str(event, k)) for k in ("home_team", "away_team")
    )
    ko = fixtures.kickoff_to_utc(scope["kickoff_utc"])
    commence = stamp(event.get("commence_time"))
    return {
        "home_match": bool(
            home and home in scope["home_names"] and home not in scope["away_names"]
        ),
        "away_match": bool(
            away and away in scope["away_names"] and away not in scope["home_names"]
        ),
        "sport_match": bool(
            event.get("sport_key") == scope["sport_key"]
            and str(scope["sport_key"]).startswith("soccer_")
        ),
        "kickoff_within_window": ko is not None
        and commence is not None
        and abs(ko - commence) <= WINDOW,
    }


def permitted(conn: sqlite3.Connection, fid: int, eid: str) -> bool:
    """整对隔离后仅接受指名该事件、经审签的定点解除。"""
    if (fid, eid) not in identity_exclusions.excluded_propline_bindings(conn):
        return True
    return (
        conn.execute(
            """
        SELECT 1 FROM quote_source_rescinds WHERE fixture_id=?
         AND source='propline:pinnacle' AND reason=?
    """,
            (fid, f"row_scoped_isolation_{eid}_verified"),
        ).fetchone()
        is not None
    )


def approval(
    conn: sqlite3.Connection, row: sqlite3.Row, names: dict[int, set[str]]
) -> dict[str, Any] | None:
    """复查当前绑定与不可改写的人工审核账。"""
    fid, eid = row["id"], row["propline_event_id"]
    if (
        not eid
        or not permitted(conn, fid, eid)
        or row["propline_sport_key"] != row["sport"]
    ):
        return None
    record = conn.execute(
        """
      SELECT verified_at,evidence FROM propline_verified_binds
      WHERE fixture_id=? AND event_id=? AND sport_key=?
      AND NOT EXISTS (SELECT 1 FROM fixtures WHERE id<>? AND propline_event_id=?)
      """,
        (fid, eid, row["sport"], fid, eid),
    ).fetchone()
    if record is None or stamp(record["verified_at"]) is None:
        return None
    try:
        data = _as_dict(json.loads(record["evidence"]))
    except ValueError:
        return None
    if (
        data.get("version") != VERSION
        or data.get("passed") is not True
        or data.get("scope") != scope(row, names)
        or data.get("event_id") != eid
        or not data.get("reviewer")
        or not data.get("reference")
        or not data.get("evidence_hash")
        or not data.get("event")
    ):
        return None
    return {**data, "verified_at": record["verified_at"]}


def signature(event: dict[str, Any]) -> dict[str, str]:
    """事件的不可互换字段。"""
    return {
        k: _get_str(event, k)
        for k in ("home_team", "away_team", "commence_time", "sport_key")
    }


def unique(
    page: list[dict[str, object]], sc: dict[str, Any], eid: str
) -> dict[str, object] | None:
    """完整候选页中只能有一个匹配且事件号唯一。"""
    hits = [e for e in page if scalar(e, "id") == eid or all(checks(sc, e).values())]
    if (
        len(hits) != 1
        or scalar(hits[0], "id") != eid
        or not all(checks(sc, hits[0]).values())
    ):
        return None
    return hits[0]


def receipt(
    verified: dict[str, Any],
    raw_sha: str,
    seen: str,
    book: str,
    prices: dict[str, float],
) -> dict[str, str]:
    """内容键跨重建稳定，同价重收保留各自观测时点。"""
    fields = {
        "parser": VERSION,
        "raw_sha256": raw_sha,
        "seen": seen,
        "book": book,
        "event_id": verified["event_id"],
        "approval": fingerprint(verified),
    }
    return {**fields, "group": fingerprint([fields, prices])}


def _certified_triplet(
    rows: list[sqlite3.Row], verified: dict[str, Any], root: Path | None
) -> tuple[float, float, float] | None:
    if len(rows) != _SIDE_COUNT:
        return None
    first = rows[0]
    prices = {r["selection_code"]: float(r["odds"]) for r in rows}
    if set(prices) != {"h", "d", "a"} or not all(
        math.isfinite(n) and n > 1 for n in prices.values()
    ):
        return None
    proof = receipt(verified, first["raw_sha256"], first["seen"], "pinnacle", prices)
    for row in rows:
        try:
            meta = _as_dict(json.loads(row["meta"] or "{}"))
        except ValueError:
            return None
        if (
            row["observed_at"] != first["seen"]
            or row["observation_id"] != first["observation_id"]
            or row["source_updated_at"] != first["source_updated_at"]
            or not proof.items() <= meta.items()
        ):
            return None
    if root is not None:
        event = unique(
            archive(root, first) or [], verified["scope"], verified["event_id"]
        )
        if (
            event is None
            or signature(event) != verified["event"]
            or outcome_prices(event).get("pinnacle") != prices
        ):
            return None
    return prices["h"], prices["d"], prices["a"]


def closing(
    conn: sqlite3.Connection, fid: int, kickoff: str, root: Path | None
) -> tuple[float, float, float] | None:
    """后验对账，始终不授予赛前 A。旧行缺组凭证，换号或仅改绑定不会放行。"""
    row = fixture(conn, fid)
    ko = fixtures.kickoff_to_utc(kickoff)
    if row is None or ko is None or ko != fixtures.kickoff_to_utc(row["kickoff_utc"]):
        return None
    signed = approval(conn, row, independent_names(conn))
    if signed is None or (
        fid,
        "propline:pinnacle",
    ) in identity_exclusions.excluded_fixture_sources(conn):
        return None
    return _last_group(conn, row, signed, ko, root=root)


def covered_at(
    conn: sqlite3.Connection, candidates: set[int], cut: datetime
) -> set[int]:
    """Only live releases with a currently valid sign-off already visible at cut."""
    if not candidates:
        return set()
    names = independent_names(conn)
    blocked = identity_exclusions.excluded_fixture_sources(conn)
    covered = set()
    for fid in candidates:
        row = fixture(conn, fid)
        if row is None or (fid, "propline:pinnacle") in blocked:
            continue
        signed = approval(conn, row, names)
        ko = fixtures.kickoff_to_utc(row["kickoff_utc"])
        if signed is None or ko is None:
            continue
        verified = stamp(signed["verified_at"])
        if verified and verified <= cut and _last_group(conn, row, signed, ko, cut=cut):
            covered.add(fid)
    return covered


def _live_at(snap: sqlite3.Row, cut: datetime) -> bool:
    if snap["purpose"] != "live_capture" or snap["observation_purpose"] != "live":
        return False
    return all(
        (t := stamp(snap[field])) is not None and t <= cut
        for field in ("seen", "created_at", "observation_created")
    )


def _last_group(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    signed: dict[str, Any],
    ko: datetime,
    *,
    root: Path | None = None,
    cut: datetime | None = None,
) -> tuple[float, float, float] | None:
    fid = int(row["id"])
    groups: dict[datetime, list[sqlite3.Row]] = {}
    for snap in conn.execute(
        """
       SELECT s.*,o.raw_sha256,o.raw_ref,o.observed_at AS seen,
              o.created_at AS observation_created,o.purpose AS observation_purpose
       FROM odds_snapshots s
       JOIN quote_observations o ON o.id=s.observation_id AND o.source='propline'
       WHERE s.fixture_id=? AND s.market_code='had' AND s.source='propline:pinnacle'
         AND o.endpoint=? AND s.meta IS NOT NULL
    """,
        (fid, f"/sports/{row['sport']}/odds"),
    ):
        if cut is not None and not _live_at(snap, cut):
            continue
        seen = stamp(snap["seen"])
        source = stamp(snap["source_updated_at"])
        if (
            seen is not None
            and source is not None
            and source <= seen < ko
            and stamp(snap["captured_at"]) == seen
        ):
            try:
                meta = _as_dict(json.loads(snap["meta"]))
            except ValueError:
                continue
            if (
                meta.get("event_id") == signed["event_id"]
                and meta.get("parser") == VERSION
            ):
                groups.setdefault(seen, []).append(snap)
    if not groups:
        return None
    current = groups[max(groups)]
    blocks = identity_exclusions.quote_blocks(conn, fid, "propline:pinnacle")
    if any(blocks.covers(r) for r in current):
        return None
    return _certified_triplet(current, signed, root)
