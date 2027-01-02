"""PropLine 只作哨兵。原件、人工签认版本和同一观测三向的共同边界。"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
import zlib
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from goalx_backend.data import fixtures, identity_exclusions, observations
from goalx_backend.data import team_aliases as team_align
from goalx_backend.handicap import HandicapLine, InvalidHandicapLineError

VERSION = "propline_h2h_v2"
LINE_PARSER_VERSION = "propline_lines_v1"
WINDOW = timedelta(minutes=20)
_SIDE_COUNT = 3
_TWO_WAY_COUNT = 2
_MAX_PRICE = 1_000_000_000
_LINE_EPS = 1e-9
LineMarket = Literal["ah", "ou"]


@dataclass(frozen=True)
class LineQuote:
    """Certified two-way PropLine main-line quote (unified GoalX sign convention)."""

    market: LineMarket
    line: float
    side_a_odds: float
    side_b_odds: float


def _canonical_line(value: float) -> float:
    return 0.0 if value == 0.0 else float(value)


def _line_str(value: float) -> str:
    return f"{_canonical_line(value):.6f}".rstrip("0").rstrip(".") or "0"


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

_CLUB_AFFIX_TOKENS = CLUB_TOKENS | frozenset(
    [
        "as",
        "aj",
        "rc",
        "rcd",
        "ogc",
        "osc",
        "losc",
        "ssc",
        "acf",
        "cfc",
        "fsv",
        "sv",
        "vfb",
        "vfl",
        "tsg",
        "sl",
        "sbv",
        "rsc",
        "pfc",
        "gnk",
        "nk",
        "ik",
        "tc",
        "bc",
        "sad",
        "sco",
        "estac",
        "de",
        "da",
        "do",
        "del",
        "la",
        "le",
        "el",
    ]
)


@dataclass(frozen=True)
class _TeamCandidateIndex:
    home_norms: frozenset[str]
    away_norms: frozenset[str]
    home_toks: frozenset[tuple[str, ...]]
    away_toks: frozenset[tuple[str, ...]]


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


def _canonical_club_tokens(name: str) -> tuple[str, ...]:
    """剥标点与非实质俱乐部词缀/介词/建队年份，保留实质队名词序。"""
    folded = (
        unicodedata.normalize("NFKD", name)
        .encode("ascii", "ignore")
        .decode()
        .casefold()
    )
    raw = [t for t in re.split(r"[^a-z0-9]+", folded) if t]
    expanded: list[str] = []
    for idx, item in enumerate(raw):
        tok = "united" if item == "utd" else item
        nxt_raw = raw[idx + 1] if idx + 1 < len(raw) else ""
        nxt = "united" if nxt_raw == "utd" else nxt_raw
        if tok == "man" and nxt in ("united", "city"):
            expanded.append("manchester")
        else:
            expanded.append(tok)
    return tuple(t for t in expanded if t not in _CLUB_AFFIX_TOKENS and not t.isdigit())


def _build_team_candidates(
    raw_home: str,
    raw_away: str,
    home_aliases: Collection[str] = (),
    away_aliases: Collection[str] = (),
) -> _TeamCandidateIndex | None:
    home_norm = _normalize_name(raw_home)
    away_norm = _normalize_name(raw_away)
    if len({"", home_norm, away_norm, "draw"}) != _SIDE_COUNT + 1:
        return None
    h_norms = frozenset(
        n
        for n in (home_norm, *(_normalize_name(a) for a in home_aliases))
        if n and n != "draw"
    )
    a_norms = frozenset(
        n
        for n in (away_norm, *(_normalize_name(a) for a in away_aliases))
        if n and n != "draw"
    )
    h_toks = frozenset(
        t
        for t in (
            _canonical_club_tokens(raw_home),
            *(_canonical_club_tokens(a) for a in home_aliases),
        )
        if t and t != ("draw",)
    )
    a_toks = frozenset(
        t
        for t in (
            _canonical_club_tokens(raw_away),
            *(_canonical_club_tokens(a) for a in away_aliases),
        )
        if t and t != ("draw",)
    )
    if not h_norms.isdisjoint(a_norms) or not h_toks.isdisjoint(a_toks):
        return None
    return _TeamCandidateIndex(
        home_norms=h_norms,
        away_norms=a_norms,
        home_toks=h_toks,
        away_toks=a_toks,
    )


def _resolve_team_role(
    raw_name: str,
    candidates: _TeamCandidateIndex,
    *,
    allow_draw: bool,
) -> str | None:
    norm = _normalize_name(raw_name)
    if not norm:
        return None
    if allow_draw and norm == "draw":
        return "draw"
    toks = _canonical_club_tokens(raw_name)
    in_home = (norm in candidates.home_norms) or (
        bool(toks) and toks in candidates.home_toks
    )
    in_away = (norm in candidates.away_norms) or (
        bool(toks) and toks in candidates.away_toks
    )
    if in_home and not in_away:
        return "home"
    if in_away and not in_home:
        return "away"
    return None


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


def _is_full_game_main_market(market: dict[str, object], key: str) -> bool:
    return (
        market.get("key") == key
        and market.get("period") in (None, "full_time", "full_game", "90")
        and market.get("line_type") in (None, "main")
        and market.get("team") is None
    )


def _side_matches(outcome: dict[str, object], role: str) -> bool:
    raw_side = outcome.get("side")
    return raw_side is None or raw_side == role


def _coerce_team_candidates(
    home_or_candidates: _TeamCandidateIndex | str,
    away: str | None = None,
) -> _TeamCandidateIndex | None:
    if isinstance(home_or_candidates, _TeamCandidateIndex):
        return home_or_candidates if away is None else None
    if away is None:
        return None
    return _build_team_candidates(home_or_candidates, away)


def _line_prices(  # noqa: PLR0911 逐项拒绝外部无效输入
    market: dict[str, object],
    home_or_candidates: _TeamCandidateIndex | str,
    away: str | None = None,
) -> dict[str, float] | None:
    candidates = _coerce_team_candidates(home_or_candidates, away)
    if candidates is None:
        return None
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
    for outcome in outcomes:
        role = _resolve_team_role(
            _get_str(outcome, "name"), candidates, allow_draw=True
        )
        if role is None or role[0] in prices or not _side_matches(outcome, role):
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


def outcome_prices(
    event: dict[str, Any],
    *,
    home_aliases: Collection[str] = (),
    away_aliases: Collection[str] = (),
) -> dict[str, dict[str, float]]:
    """时间近、side 齐或某一侧能认出均不足以给另一侧定名。"""
    candidates = _build_team_candidates(
        _get_str(event, "home_team"),
        _get_str(event, "away_team"),
        home_aliases=home_aliases,
        away_aliases=away_aliases,
    )
    if not _active(event) or candidates is None:
        return {}
    books: dict[str, dict[str, float]] = {}
    seen: set[str] = set()
    for book in items(event.get("bookmakers")):
        key = _get_str(book, "key").strip().casefold()
        if not key or key in seen:
            books.pop(key, None)
            continue
        seen.add(key)
        markets = [
            m for m in items(book.get("markets")) if _is_full_game_main_market(m, "h2h")
        ]
        if len(markets) == 1 and _active(book):
            prices = _line_prices(markets[0], candidates)
            if prices is not None:
                books[key] = prices
    return books


_MISSING_BOOK_VERSION = object()


def _normalized_two_way_book_version(outcome: dict[str, object]) -> object:
    if "book_version" not in outcome:
        return _MISSING_BOOK_VERSION
    bv = outcome["book_version"]
    if bv is None:
        return None
    if isinstance(bv, bool):
        return _MISSING_BOOK_VERSION
    if isinstance(bv, str):
        return bv if bv.strip() else _MISSING_BOOK_VERSION
    if isinstance(bv, int):
        return bv
    return _MISSING_BOOK_VERSION


def _finite_point(outcome: dict[str, object]) -> float | None:
    raw = outcome.get("point")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return _canonical_line(val) if math.isfinite(val) else None


def _two_way_decimal_price(outcome: dict[str, object]) -> float | None:
    value = outcome.get("price")
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or abs(value) > _MAX_PRICE
    ):
        return None
    price = american_to_decimal(value)
    if price is None or not math.isfinite(price) or price <= 1.0:
        return None
    return price


def _market_header_ok(market: dict[str, object]) -> bool:
    return (
        _active(market)
        and market.get("period") in (None, "full_time", "full_game", "90")
        and market.get("line_type") in (None, "main")
        and market.get("team") is None
    )


def _spreads_quote(  # noqa: PLR0911
    market: dict[str, object],
    home_or_candidates: _TeamCandidateIndex | str,
    away: str | None = None,
) -> LineQuote | None:
    candidates = _coerce_team_candidates(home_or_candidates, away)
    if candidates is None:
        return None
    outcomes = items(market.get("outcomes"))
    if len(outcomes) != _TWO_WAY_COUNT or not _market_header_ok(market):
        return None
    bv0 = _normalized_two_way_book_version(outcomes[0])
    if (
        bv0 is _MISSING_BOOK_VERSION
        or _normalized_two_way_book_version(outcomes[1]) != bv0
    ):
        return None
    parsed: dict[str, tuple[float, float]] = {}
    for outcome in outcomes:
        role = _resolve_team_role(
            _get_str(outcome, "name"), candidates, allow_draw=False
        )
        if (
            role is None
            or role in parsed
            or not _side_matches(outcome, role)
            or not _active(outcome)
        ):
            return None
        point = _finite_point(outcome)
        price = _two_way_decimal_price(outcome)
        if point is None or price is None:
            return None
        parsed[role] = (point, price)
    if set(parsed) != {"home", "away"}:
        return None
    pt_home, odds_home = parsed["home"]
    pt_away, odds_away = parsed["away"]
    if abs(pt_home + pt_away) > _LINE_EPS:
        return None
    try:
        std_line = HandicapLine.from_standard(pt_home).standard_line
    except InvalidHandicapLineError:
        return None
    return LineQuote(
        market="ah",
        line=std_line,
        side_a_odds=odds_home,
        side_b_odds=odds_away,
    )


def _totals_quote(market: dict[str, object]) -> LineQuote | None:  # noqa: PLR0911
    outcomes = items(market.get("outcomes"))
    if len(outcomes) != _TWO_WAY_COUNT or not _market_header_ok(market):
        return None
    bv0 = _normalized_two_way_book_version(outcomes[0])
    if (
        bv0 is _MISSING_BOOK_VERSION
        or _normalized_two_way_book_version(outcomes[1]) != bv0
    ):
        return None
    parsed: dict[str, tuple[float, float]] = {}
    for outcome in outcomes:
        role = _normalize_name(_get_str(outcome, "name"))
        if (
            role not in ("over", "under")
            or role in parsed
            or not _side_matches(outcome, role)
            or not _active(outcome)
        ):
            return None
        point = _finite_point(outcome)
        price = _two_way_decimal_price(outcome)
        if point is None or point <= 0.0 or price is None:
            return None
        parsed[role] = (point, price)
    if set(parsed) != {"over", "under"}:
        return None
    pt_over, odds_over = parsed["over"]
    pt_under, odds_under = parsed["under"]
    if abs(pt_over - pt_under) > _LINE_EPS:
        return None
    return LineQuote(
        market="ou",
        line=_canonical_line(pt_over),
        side_a_odds=odds_over,
        side_b_odds=odds_under,
    )


def line_quotes(
    event: dict[str, Any],
    *,
    home_aliases: Collection[str] = (),
    away_aliases: Collection[str] = (),
) -> dict[str, dict[LineMarket, LineQuote]]:
    """Parse certified main-line ``spreads`` (AH) and ``totals`` (OU) per book."""
    candidates = _build_team_candidates(
        _get_str(event, "home_team"),
        _get_str(event, "away_team"),
        home_aliases=home_aliases,
        away_aliases=away_aliases,
    )
    if not _active(event) or candidates is None:
        return {}
    books: dict[str, dict[LineMarket, LineQuote]] = {}
    seen: set[str] = set()
    for book in items(event.get("bookmakers")):
        key = _get_str(book, "key").strip().casefold()
        if not key or key in seen:
            books.pop(key, None)
            continue
        seen.add(key)
        if not _active(book):
            continue
        all_markets = items(book.get("markets"))
        book_lines: dict[LineMarket, LineQuote] = {}
        spreads = [m for m in all_markets if _is_full_game_main_market(m, "spreads")]
        if len(spreads) == 1:
            quote = _spreads_quote(spreads[0], candidates)
            if quote is not None:
                book_lines["ah"] = quote
        totals = [m for m in all_markets if _is_full_game_main_market(m, "totals")]
        if len(totals) == 1:
            quote = _totals_quote(totals[0])
            if quote is not None:
                book_lines["ou"] = quote
        if book_lines:
            books[key] = book_lines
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


def _nonempty_str_list(value: object) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    items_list = cast("list[object]", value)
    if not all(isinstance(x, str) and bool(x) for x in items_list):
        return None
    return cast("list[str]", items_list)


def _scope_compatible(saved_obj: object, current: dict[str, Any]) -> bool:
    """允许在不改动比赛身份与历史签认别名的前提下，单调新增无冲突可信别名。"""
    if not isinstance(saved_obj, dict):
        return False
    saved = cast("dict[str, object]", saved_obj)
    if set(saved.keys()) != set(current.keys()):
        return False
    for key in (
        "fixture_id",
        "competition",
        "sport_key",
        "kickoff_utc",
        "home",
        "away",
    ):
        if saved.get(key) != current.get(key):
            return False
    saved_home = _nonempty_str_list(saved.get("home_names"))
    saved_away = _nonempty_str_list(saved.get("away_names"))
    if saved_home is None or saved_away is None:
        return False
    cur_home = set(current["home_names"])
    cur_away = set(current["away_names"])
    return (
        set(saved_home) <= cur_home
        and set(saved_away) <= cur_away
        and cur_home.isdisjoint(cur_away)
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
        or not _scope_compatible(data.get("scope"), scope(row, names))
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


def line_receipt(
    verified: dict[str, Any],
    raw_sha: str,
    seen: str,
    book: str,
    quote: LineQuote,
) -> dict[str, str]:
    """Content-addressed receipt for certified AH/OU line pairs."""
    fields = {
        "parser": LINE_PARSER_VERSION,
        "raw_sha256": raw_sha,
        "seen": seen,
        "book": book,
        "event_id": verified["event_id"],
        "approval": fingerprint(verified),
        "market": quote.market,
        "line": _line_str(quote.line),
    }
    return {
        **fields,
        "group": fingerprint(
            [fields, _canonical_line(quote.line), quote.side_a_odds, quote.side_b_odds]
        ),
    }


def _certified_triplet(
    rows: list[sqlite3.Row],
    verified: dict[str, Any],
    root: Path | None,
    *,
    current_scope: Mapping[str, Any] | None = None,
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
        effective_scope = (
            dict(current_scope)
            if current_scope is not None
            else _as_dict(verified["scope"])
        )
        event = unique(
            archive(root, first) or [], effective_scope, verified["event_id"]
        )
        if (
            event is None
            or signature(event) != verified["event"]
            or outcome_prices(
                event,
                home_aliases=cast(
                    "Collection[str]", effective_scope.get("home_names", ())
                ),
                away_aliases=cast(
                    "Collection[str]", effective_scope.get("away_names", ())
                ),
            ).get("pinnacle")
            != prices
        ):
            return None
    return prices["h"], prices["d"], prices["a"]


def _parse_line_from_meta(raw_meta: str | None, market: LineMarket) -> float | None:
    try:
        meta = _as_dict(json.loads(raw_meta or "{}"))
        raw_line = meta.get("line")
        line_val = float(raw_line) if isinstance(raw_line, (str, int, float)) else None
    except ValueError:
        return None
    if line_val is None or not math.isfinite(line_val):
        return None
    if market == "ou" and line_val <= 0.0:
        return None
    return _canonical_line(line_val)


def _rows_match_proof(
    rows: list[sqlite3.Row],
    first: sqlite3.Row,
    expected_proof: dict[str, str],
) -> bool:
    for row in rows:
        try:
            meta = _as_dict(json.loads(row["meta"] or "{}"))
        except ValueError:
            return False
        if (
            row["observed_at"] != first["seen"]
            or row["observation_id"] != first["observation_id"]
            or row["source_updated_at"] != first["source_updated_at"]
            or not expected_proof.items() <= meta.items()
        ):
            return False
    return True


def _certified_line(
    rows: list[sqlite3.Row],
    verified: dict[str, Any],
    market: LineMarket,
    root: Path | None,
    *,
    current_scope: Mapping[str, Any] | None = None,
) -> LineQuote | None:
    if len(rows) != _TWO_WAY_COUNT:
        return None
    expected_sels = ("h", "a") if market == "ah" else ("over", "under")
    by_sel = {str(r["selection_code"]): float(r["odds"]) for r in rows}
    if set(by_sel) != set(expected_sels) or not all(
        math.isfinite(v) and v > 1.0 for v in by_sel.values()
    ):
        return None
    first = rows[0]
    line_val = _parse_line_from_meta(first["meta"], market)
    if line_val is None:
        return None
    quote = LineQuote(
        market=market,
        line=line_val,
        side_a_odds=by_sel[expected_sels[0]],
        side_b_odds=by_sel[expected_sels[1]],
    )
    expected_proof = line_receipt(
        verified, first["raw_sha256"], first["seen"], "pinnacle", quote
    )
    if not _rows_match_proof(rows, first, expected_proof):
        return None
    if root is not None:
        effective_scope = (
            dict(current_scope)
            if current_scope is not None
            else _as_dict(verified["scope"])
        )
        event = unique(
            archive(root, first) or [], effective_scope, verified["event_id"]
        )
        if (
            event is None
            or signature(event) != verified["event"]
            or line_quotes(
                event,
                home_aliases=cast(
                    "Collection[str]", effective_scope.get("home_names", ())
                ),
                away_aliases=cast(
                    "Collection[str]", effective_scope.get("away_names", ())
                ),
            )
            .get("pinnacle", {})
            .get(market)
            != quote
        ):
            return None
    return quote


def closing(
    conn: sqlite3.Connection, fid: int, kickoff: str, root: Path | None
) -> tuple[float, float, float] | None:
    """后验对账，始终不授予赛前 A。旧行缺组凭证，换号或仅改绑定不会放行。"""
    row = fixture(conn, fid)
    ko = fixtures.kickoff_to_utc(kickoff)
    if row is None or ko is None or ko != fixtures.kickoff_to_utc(row["kickoff_utc"]):
        return None
    names = independent_names(conn)
    signed = approval(conn, row, names)
    if signed is None or (
        fid,
        "propline:pinnacle",
    ) in identity_exclusions.excluded_fixture_sources(conn):
        return None
    return _last_group(
        conn, row, signed, ko, root=root, current_scope=scope(row, names)
    )


def asof_triplet(
    conn: sqlite3.Connection,
    fid: int,
    as_of: datetime,
    *,
    max_age_seconds: float | None = 3600.0,
    root: Path | None = None,
) -> tuple[float, float, float] | None:
    """Return certified pre-cutoff ``propline:pinnacle`` 1X2 triplet for diagnostics."""
    row = fixture(conn, fid)
    if row is None:
        return None
    ko = fixtures.kickoff_to_utc(row["kickoff_utc"])
    if ko is None:
        return None
    names = independent_names(conn)
    signed = approval(conn, row, names)
    if signed is None or (
        fid,
        "propline:pinnacle",
    ) in identity_exclusions.excluded_fixture_sources(conn):
        return None
    verified = stamp(signed["verified_at"])
    as_of_utc = as_of.astimezone(UTC) if as_of.tzinfo else as_of.replace(tzinfo=UTC)
    if verified is None or verified > as_of_utc:
        return None
    return _last_group(
        conn,
        row,
        signed,
        ko,
        root=root,
        as_of=as_of_utc,
        max_age_seconds=max_age_seconds,
        current_scope=scope(row, names),
    )


def closing_line(
    conn: sqlite3.Connection,
    fid: int,
    kickoff: str,
    market: LineMarket,
    root: Path | None = None,
) -> LineQuote | None:
    """Certified pre-kickoff ``propline:pinnacle`` AH/OU closing quote for sentinel."""
    if market not in ("ah", "ou"):
        return None
    row = fixture(conn, fid)
    ko = fixtures.kickoff_to_utc(kickoff)
    if row is None or ko is None or ko != fixtures.kickoff_to_utc(row["kickoff_utc"]):
        return None
    names = independent_names(conn)
    signed = approval(conn, row, names)
    if signed is None or (
        fid,
        "propline:pinnacle",
    ) in identity_exclusions.excluded_fixture_sources(conn):
        return None
    cur_scope = scope(row, names)
    groups: dict[datetime, list[sqlite3.Row]] = {}
    for snap in conn.execute(
        """
        SELECT s.*, o.raw_sha256, o.raw_ref, o.observed_at AS seen,
               o.created_at AS observation_created, o.purpose AS observation_purpose
        FROM odds_snapshots s
        JOIN quote_observations o ON o.id = s.observation_id AND o.source = 'propline'
        WHERE s.fixture_id = ? AND s.market_code = ? AND s.source = 'propline:pinnacle'
          AND o.endpoint = ? AND s.meta IS NOT NULL
        """,
        (int(row["id"]), market, f"/sports/{row['sport']}/odds"),
    ):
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
                and meta.get("parser") == LINE_PARSER_VERSION
                and meta.get("market") == market
            ):
                groups.setdefault(seen, []).append(snap)
    if not groups:
        return None
    current = groups[max(groups)]
    blocks = identity_exclusions.quote_blocks(conn, fid, "propline:pinnacle")
    if any(blocks.covers(r) for r in current):
        return None
    return _certified_line(current, signed, market, root, current_scope=cur_scope)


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
        if (
            verified
            and verified <= cut
            and _last_group(
                conn,
                row,
                signed,
                ko,
                cut=cut,
                current_scope=scope(row, names),
            )
        ):
            covered.add(fid)
    return covered


def _live_at(snap: sqlite3.Row, cut: datetime) -> bool:
    if snap["purpose"] != "live_capture" or snap["observation_purpose"] != "live":
        return False
    return all(
        (t := stamp(snap[field])) is not None and t <= cut
        for field in ("seen", "created_at", "observation_created")
    )


def _snap_seen_in_window(
    snap: sqlite3.Row,
    ko: datetime,
    *,
    as_of: datetime | None,
    max_age_seconds: float | None,
) -> datetime | None:
    seen = stamp(snap["seen"])
    source = stamp(snap["source_updated_at"])
    if seen is None or source is None:
        return None
    if as_of is not None:
        if seen > as_of:
            return None
        if (
            max_age_seconds is not None
            and (as_of - seen).total_seconds() > max_age_seconds
        ):
            return None
    if source <= seen < ko and stamp(snap["captured_at"]) == seen:
        return seen
    return None


def _last_group(  # noqa: PLR0913
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    signed: dict[str, Any],
    ko: datetime,
    *,
    root: Path | None = None,
    cut: datetime | None = None,
    as_of: datetime | None = None,
    max_age_seconds: float | None = None,
    current_scope: Mapping[str, Any] | None = None,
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
        seen = _snap_seen_in_window(
            snap, ko, as_of=as_of, max_age_seconds=max_age_seconds
        )
        if seen is None:
            continue
        try:
            meta = _as_dict(json.loads(snap["meta"]))
        except ValueError:
            continue
        if meta.get("event_id") == signed["event_id"] and meta.get("parser") == VERSION:
            groups.setdefault(seen, []).append(snap)
    if not groups:
        return None
    current = groups[max(groups)]
    blocks = identity_exclusions.quote_blocks(conn, fid, "propline:pinnacle")
    if any(blocks.covers(r) for r in current):
        return None
    return _certified_triplet(current, signed, root, current_scope=current_scope)
