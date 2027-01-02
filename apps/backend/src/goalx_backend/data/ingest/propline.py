"""
PropLine 免费层欧赔采集与竞彩↔PropLine join（票 50；research/19 选型）。

与 oddsapi.py 并存的第二欧赔源（互备/切换/交叉验证），不替换 The Odds
API；join 列独立（fixtures.propline_event_id），一场竞彩可同时挂两源。

实测差异（2026-09-21 票 50 验收，对照 the-odds-api）：
- 价格为美式赔率（``oddsFormat=decimal`` 被忽略）→ american_to_decimal；
- outcome 队名不归一到事件 home/away（冷门队各书拼写不同，如 FC Sabah /
  Sabah FK / Sabah Baku）→ 双侧各自归一化，明确方向须一致；
- 事件 last_update 为 ISO 字符串（非 unix 秒）；
- sport key 接受 the-odds-api 别名并原样回显 → 直接用
  competitions.odds_api_sport_key 请求，join 命名空间天然对齐；无对应
  联赛（如 soccer_france_ligue_two）返回结构化 404 unknown_sport，
  逐 sport 降级记录不中断整轮采集；
- 计费=请求数/天（免费层 1,000）：响应即记 1（含 404；5xx 不记），
  X-Daily-Remaining 低于余量阈值即停（省出安全边际）。

时间语义沿用票 35：observed_at = 本机收到响应时间；source_updated_at =
事件 last_update（源自报）；新行按收到时刻分组，哨兵只读同观测的完整三向。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx

from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import identity_exclusions as ix_store
from goalx_backend.data import observations
from goalx_backend.data import propline_proof as proof
from goalx_backend.data import results as rs_store
from goalx_backend.data.ingest.oddsapi import (
    JoinReport,
    OddsIngestStats,
    ParsedEvent,
    day_start_utc,
)
from goalx_backend.data.leagues import PROPLINE_FD_LEAGUES
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.models import (
    ObservationInput,
    ObservationPurpose,
    SnapshotInput,
    SnapshotPurpose,
)

PARSE_VERSION = proof.VERSION
ALLOWED_MARKETS = ("h2h", "spreads", "totals")
COST_CATEGORY = "propline_request"
JOIN_WINDOW_MINUTES = 20
american_to_decimal = proof.american_to_decimal
_normalize_name = proof._normalize_name
_outcome_prices = proof.outcome_prices


_HTTP_NOT_FOUND = 404
_HTTP_TOO_MANY_REQUESTS = 429


class ProplineBudgetExceeded(GoalxError, RuntimeError):
    """Raised when the PropLine daily request guard would blow the budget."""

    default_http_status = 429


def parse_events(
    sport_key: str,
    events: list[dict[str, Any]],
    *,
    observed_at: str | None = None,
    observation_id: int | None = None,
    home_aliases: Collection[str] = (),
    away_aliases: Collection[str] = (),
) -> list[ParsedEvent]:
    """保留无价竞争对象。运动、时区、双方或事件缺失不得绑定。"""
    parsed: list[ParsedEvent] = []
    for event in proof.items(events):
        eid = proof.scalar(event, "id")
        stamp = proof.stamp(event.get("commence_time"))
        fields = proof.signature(event)
        if not eid or stamp is None or fields["sport_key"] != sport_key:
            continue
        source = proof.stamp(event.get("last_update"))
        parsed.append(
            ParsedEvent(
                event_id=eid,
                sport_key=sport_key,
                home_team=fields["home_team"],
                away_team=fields["away_team"],
                commence_utc=fields["commence_time"],
                books=_outcome_prices(
                    event,
                    home_aliases=home_aliases,
                    away_aliases=away_aliases,
                ),
                last_update_utc=source.isoformat() if source else None,
                observed_at=observed_at,
                observation_id=observation_id,
            )
        )
    return parsed


def _request_usage(conn: sqlite3.Connection, since_utc: str) -> int:
    """本源当日已记请求数（ledger 口径；credit_usage 是 odds_api 专表项）。"""
    row = conn.execute(
        """
        SELECT COALESCE(SUM(units), 0) AS used FROM cost_ledger
        WHERE category = ? AND occurred_at >= ?
        """,
        (COST_CATEGORY, since_utc),
    ).fetchone()
    return int(row["used"])


def check_request_budget(conn: sqlite3.Connection, settings: Settings) -> None:
    """预算护栏：当日请求数超线抛 ProplineBudgetExceeded（fail-closed）。"""
    used = _request_usage(conn, day_start_utc())
    if used >= settings.propline_daily_request_budget:
        raise ProplineBudgetExceeded(
            f"daily requests {used} >= {settings.propline_daily_request_budget}"
        )


def record_request(conn: sqlite3.Connection, note: str) -> None:
    """把一次已达服务端的请求记入 CostLedger（404 也计；5xx 不计）。"""
    rs_store.record_cost(
        conn,
        COST_CATEGORY,
        occurred_at=utc_now_iso(),
        note=note,
    )
    conn.commit()


def discover_sport_keys(conn: sqlite3.Connection, settings: Settings) -> list[str]:
    """
    冻结范围优先；否则取库内竞彩赛事表的 sport key（别名直用，零请求）。

    sport key 来自 competitions.odds_api_sport_key（the-odds-api 命名），
    PropLine 接受其作别名并在响应原样回显——join 命名空间因此对齐，
    无需维护静态映射表。
    """
    if settings.propline_sport_scope:
        return [
            key.strip()
            for key in settings.propline_sport_scope.split(",")
            if key.strip()
        ]
    rows = conn.execute(
        """
        SELECT DISTINCT odds_api_sport_key FROM competitions
        WHERE odds_api_sport_key IS NOT NULL ORDER BY 1
        """
    ).fetchall()
    return [str(row["odds_api_sport_key"]) for row in rows]


# 哨兵采集面窗口（设计稿 13-sentinel-design §二）：已链场 36h（收盘拍距）、
# 待链面 7d（JC FD 11 联赛，冷启动 join 余量）
SENTINEL_LINKED_HOURS = 36
SENTINEL_PENDING_DAYS = 7
#: 哨兵第二源书（票 13①书单探查：pinnacle 在免费层，服务端过滤实测生效）
SENTINEL_BOOK = "pinnacle"


def sentinel_sport_keys(conn: sqlite3.Connection, now: datetime) -> list[str]:
    """
    哨兵采集的 sport 选择（零请求，票 34 设计稿 §二.1）。

    并集：①库内已链（propline_event_id 非空）且 kickoff 未来 36h 内的
    sport；②待链面（JC FD 11 联赛、kickoff 未来 7d、propline_event_id
    IS NULL）的 sport——②先 join（join_fixtures 纪律宁缺勿错配不动）再
    入库。典型 1-4 sport/拍 ⇒ ~50-200 请求/日，远低于 900 护栏。
    """
    linked_until = (now + timedelta(hours=SENTINEL_LINKED_HOURS)).isoformat()
    pending_until = (now + timedelta(days=SENTINEL_PENDING_DAYS)).isoformat()
    now_iso = now.isoformat()
    placeholders = ",".join("?" for _ in PROPLINE_FD_LEAGUES)
    linked = conn.execute(
        """
        SELECT DISTINCT c.odds_api_sport_key
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        WHERE f.propline_event_id IS NOT NULL
          AND c.odds_api_sport_key IS NOT NULL
          AND f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        """,
        (now_iso, linked_until),
    ).fetchall()
    pending = conn.execute(
        f"""
        SELECT DISTINCT c.odds_api_sport_key
        FROM fixtures f
        JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
        JOIN competitions c ON c.id = f.competition_id
        WHERE f.propline_event_id IS NULL
          AND c.odds_api_sport_key IS NOT NULL
          AND c.name IN ({placeholders})
          AND f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        """,  # noqa: S608 联赛名=模块常量；窗=调用方时钟推导
        (*PROPLINE_FD_LEAGUES, now_iso, pending_until),
    ).fetchall()
    return sorted({str(row["odds_api_sport_key"]) for row in (*linked, *pending)})


def _error_code(response: httpx.Response) -> str | None:
    """PropLine 结构化错误码（{"detail": {"error": ...}}）；非结构化为 None。"""
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    body = cast("dict[str, Any]", payload)
    detail = body.get("detail")
    if isinstance(detail, dict):
        error = cast("dict[str, Any]", detail).get("error")
        return str(error) if error else None
    return None


@dataclass
class FetchSportResult:
    """一个 sport 的拉取结果（unavailable=结构化 404，无对应联赛）。"""

    events: list[ParsedEvent] = field(default_factory=list)
    raw_events: int = 0  # 响应内事件数（票 03：与 events 差=解析静默丢）
    remaining: int | None = None
    unavailable: bool = False


def _fetch_sport_odds(
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    sport_key: str,
    *,
    raw_root: Path | None,
    now: datetime | None,
    books: tuple[str, ...] | None = None,
) -> FetchSportResult:
    """
    拉一个 sport 的 h2h 报价：预算检查 → 请求 → 记账 → 证据 → 解析。

    404 unknown_sport 降级为 unavailable（无对应联赛，如
    soccer_france_ligue_two）；429 daily_limit_exceeded 转为
    ProplineBudgetExceeded fail-closed。books=服务端 bookmakers 过滤
    （哨兵采集面：1 请求/sport/拍只拉第二源书，票 13①实测生效）。
    """
    check_request_budget(conn, settings)
    params: dict[str, str] = {"markets": ",".join(ALLOWED_MARKETS)}
    if books:
        params["bookmakers"] = ",".join(books)
    response = client.get(
        f"{settings.propline_base_url}/sports/{sport_key}/odds",
        params=params,
        headers={"X-API-Key": settings.propline_api_key},
        timeout=25.0,
    )
    observed = (now or datetime.now(UTC)).isoformat()
    code = _error_code(response)
    if response.status_code == _HTTP_NOT_FOUND and code == "unknown_sport":
        record_request(conn, f"sport={sport_key} unavailable")
        return FetchSportResult(remaining=_remaining(response), unavailable=True)
    if (
        response.status_code == _HTTP_TOO_MANY_REQUESTS
        and code == "daily_limit_exceeded"
    ):
        record_request(conn, f"sport={sport_key} daily_limit")
        raise ProplineBudgetExceeded(f"provider daily limit hit at {sport_key}")
    response.raise_for_status()
    record_request(conn, f"sport={sport_key}")
    result = FetchSportResult(remaining=_remaining(response))
    raw_events = response.json()
    result.raw_events = len(raw_events)
    sha, raw_ref = (
        observations.save_raw(raw_root, "propline", response.content)
        if raw_root
        else (observations.sha256_hex(response.content), None)
    )
    observation_id = fx_store.record_quote_observation(
        conn,
        ObservationInput(
            source="propline",
            purpose=ObservationPurpose.LIVE,
            observed_at=observed,
            endpoint=f"/sports/{sport_key}/odds",
            parse_version=PARSE_VERSION,
            raw_sha256=sha,
            raw_ref=raw_ref,
            summary=f"events={len(raw_events)}"
            + (
                f" remaining={result.remaining}" if result.remaining is not None else ""
            ),
        ),
    )
    conn.commit()
    result.events = parse_events(
        sport_key,
        raw_events,
        observed_at=observed,
        observation_id=observation_id,
    )
    return result


def _remaining(response: httpx.Response) -> int | None:
    """X-Daily-Remaining 头 → int（provider 侧配额真值）；缺失 None。"""
    value = response.headers.get("x-daily-remaining")
    if value is None or not value.isdigit():
        return None
    return int(value)


def _event_commence_utc(event: ParsedEvent) -> datetime:
    return datetime.fromisoformat(event.commence_utc)


def _index(conn: sqlite3.Connection, sport: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id,raw_ref,raw_sha256,observed_at,created_at,parse_version,endpoint
        FROM quote_observations WHERE source='propline' AND endpoint=? ORDER BY id
    """,
        (f"/sports/{sport}/odds",),
    ).fetchall()


def _head(rows: list[sqlite3.Row]) -> str:
    return proof.fingerprint([list(row) for row in rows])


def _free(conn: sqlite3.Connection, fixture_id: int, event_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM fixtures WHERE id<>? AND propline_event_id=?",
            (fixture_id, event_id),
        ).fetchone()
        is None
    )


def verify_event_pair(
    conn: sqlite3.Connection,
    fixture_id: int,
    event_id: str,
    *,
    raw_root: Path | None,
) -> dict[str, Any]:
    """只读重验。当前人工别名是审签输入，不能回填成历史生效凭证。"""
    row = proof.fixture(conn, fixture_id)
    checks = {
        "fixture_found": row is not None,
        "event_found": False,
        "archive_intact": True,
        "unique": True,
    }
    result: dict[str, Any] = {
        "fixture_id": fixture_id,
        "event_id": event_id,
        "checks": checks,
        "version": PARSE_VERSION,
        "evidence_observations": 0,
        "passed": False,
        "event": None,
    }
    if row is None or raw_root is None:
        return result
    sc = proof.scope(row, proof.independent_names(conn))
    result["scope"] = sc
    rows = _index(conn, row["sport"])
    result["index"] = _head(rows)
    checks["vacant"] = _free(conn, fixture_id, event_id) and row[
        "propline_event_id"
    ] in (None, event_id)
    checks["permitted"] = proof.permitted(conn, fixture_id, event_id)
    evidence: list[dict[str, Any]] = []
    for obs in rows:
        page = proof.archive(raw_root, obs)
        if page is None or proof.stamp(obs["observed_at"]) is None:
            checks["archive_intact"] = False
            continue
        for item in page:
            if proof.scalar(item, "id") != event_id:
                if all(proof.checks(sc, item).values()):
                    checks["unique"] = False
                continue
            if proof.unique(page, sc, event_id) is None:
                checks["unique"] = False
            evidence.append(
                {
                    "raw_sha256": obs["raw_sha256"],
                    "observed_at": obs["observed_at"],
                    "event": proof.signature(item),
                }
            )
    if evidence:
        checks["event_found"] = True
        result["event"] = event = evidence[-1]["event"]
        checks["evidence_stable"] = all(e["event"] == event for e in evidence)
        checks.update(proof.checks(sc, event))
        result["evidence_hash"] = proof.fingerprint(evidence)
        result["evidence_observations"] = len(evidence)
        result["observations"] = [
            {k: v for k, v in e.items() if k != "event"} for e in evidence
        ]
    result["passed"] = all(checks.values())
    return result


def bind_verified(  # noqa: PLR0913
    conn: sqlite3.Connection,
    fixture_id: int,
    event_id: str,
    sport_key: str,
    evidence: dict[str, Any],
    *,
    raw_root: Path | None = None,
    reviewer: str = "",
    reference: str = "",
    now: str | None = None,
) -> None:
    """重验原件在锁外进行，绑定、复核可变水位和登记为同一原子动作。"""
    if not evidence.get("passed"):
        raise ValueError("双侧重验未通过")
    fresh = verify_event_pair(conn, fixture_id, event_id, raw_root=raw_root)
    verified_at = now or datetime.now(UTC).isoformat()
    when = proof.stamp(verified_at)
    with atomic(conn):
        row = proof.fixture(conn, fixture_id)
        if (
            row is None
            or row["propline_event_id"] not in (None, event_id)
            or not _free(conn, fixture_id, event_id)
        ):
            raise ValueError("比赛或事件已绑定，拒绝改写")
        if (
            fresh != evidence
            or not fresh["passed"]
            or sport_key != row["sport"]
            or not reviewer.strip()
            or not reference.strip()
            or when is None
            or not proof.permitted(conn, fixture_id, event_id)
            or any(
                datetime.fromisoformat(e["observed_at"]) > when
                for e in fresh["observations"]
            )
            or _head(_index(conn, sport_key)) != fresh["index"]
            or proof.scope(row, proof.independent_names(conn)) != fresh["scope"]
        ):
            raise ValueError("审批信息、原件、双方或事件版本不符")
        document = json.dumps(
            {**fresh, "reviewer": reviewer.strip(), "reference": reference.strip()},
            ensure_ascii=False,
            sort_keys=True,
        )
        old = conn.execute(
            "SELECT evidence FROM propline_verified_binds "
            "WHERE fixture_id=? AND event_id=?",
            (fixture_id, event_id),
        ).fetchone()
        if old:
            if (
                old["evidence"] != document
                or row["propline_event_id"] != event_id
                or row["propline_sport_key"] != sport_key
            ):
                raise ValueError("旧审批已变，需另行复核")
            return
        conn.execute(
            "UPDATE fixtures SET propline_event_id=?,propline_sport_key=? WHERE id=?",
            (event_id, sport_key, fixture_id),
        )
        conn.execute(
            """INSERT INTO propline_verified_binds
              (fixture_id,event_id,sport_key,verified_at,evidence)
                        VALUES (?,?,?,?,?)""",
            (fixture_id, event_id, sport_key, verified_at, document),
        )


def _replay(
    obs: sqlite3.Row,
    page: list[dict[str, object]],
    approved: dict[str, Any],
    *,
    current_scope: Mapping[str, Any] | None = None,
) -> ParsedEvent | None:
    effective_scope = (
        dict(current_scope) if current_scope is not None else approved["scope"]
    )
    item = proof.unique(page, effective_scope, approved["event_id"])
    if item is None or proof.signature(item) != approved["event"]:
        return None
    sport = approved["scope"]["sport_key"]
    if obs["endpoint"] != f"/sports/{sport}/odds":
        return None
    parsed = parse_events(
        sport,
        [item],
        observed_at=obs["observed_at"],
        observation_id=obs["id"],
        home_aliases=effective_scope.get("home_names", ()),
        away_aliases=effective_scope.get("away_names", ()),
    )
    if not parsed:
        return None
    event = parsed[0]
    seen = proof.stamp(event.observed_at)
    moved = proof.stamp(event.last_update_utc)
    kickoff = fx_store.kickoff_to_utc(approved["scope"]["kickoff_utc"])
    if (
        seen is None
        or moved is None
        or kickoff is None
        or moved > seen
        or not event.books
        or seen >= min(kickoff, _event_commence_utc(event))
    ):
        return None
    return event


def _publish(
    conn: sqlite3.Connection,
    obs: sqlite3.Row,
    events: list[tuple[dict[str, Any], ParsedEvent]],
    stats: OddsIngestStats,
    *,
    purpose: SnapshotPurpose,
    meta: dict[str, str] | None,
) -> None:
    with atomic(conn):
        names = proof.independent_names(conn)
        blocked = ix_store.excluded_fixture_sources(conn)
        current = conn.execute(
            "SELECT * FROM quote_observations WHERE id=? AND source='propline'",
            (obs["id"],),
        ).fetchone()
        if current is None or any(current[k] != obs[k] for k in tuple(obs.keys())):
            return
        for signed, event in events:
            fid = signed["fixture_id"]
            row = proof.fixture(conn, fid)
            if row is None or proof.approval(conn, row, names) != signed:
                continue
            for book, prices in event.books.items():
                source = f"propline:{book}"
                if (fid, source) in blocked:
                    continue
                evidence = proof.receipt(
                    signed, obs["raw_sha256"], obs["observed_at"], book, prices
                )
                for selection, odds in prices.items():
                    sid = fx_store.insert_odds_snapshot(
                        conn,
                        SnapshotInput(
                            fixture_id=fid,
                            market_code="had",
                            selection_code=selection,
                            source=source,
                            odds=odds,
                            captured_at=datetime.fromisoformat(obs["observed_at"])
                            .astimezone(UTC)
                            .isoformat(timespec="microseconds"),
                            observed_at=obs["observed_at"],
                            source_updated_at=event.last_update_utc,
                            observation_id=obs["id"],
                            purpose=purpose,
                            meta={**(meta or {}), **evidence},
                        ),
                    )
                    if sid is None:
                        stats.duplicate_snapshots += 1
                    else:
                        stats.snapshots += 1


def _replay_lines(
    obs: sqlite3.Row,
    page: list[dict[str, object]],
    approved: dict[str, Any],
    *,
    current_scope: Mapping[str, Any] | None = None,
) -> tuple[dict[str, dict[proof.LineMarket, proof.LineQuote]], str] | None:
    effective_scope = (
        dict(current_scope) if current_scope is not None else approved["scope"]
    )
    item = proof.unique(page, effective_scope, approved["event_id"])
    if item is None or proof.signature(item) != approved["event"]:
        return None
    sport = approved["scope"]["sport_key"]
    if obs["endpoint"] != f"/sports/{sport}/odds":
        return None
    seen = proof.stamp(obs["observed_at"])
    moved = proof.stamp(item.get("last_update"))
    commence = proof.stamp(item.get("commence_time"))
    kickoff = fx_store.kickoff_to_utc(approved["scope"]["kickoff_utc"])
    if (
        seen is None
        or moved is None
        or commence is None
        or kickoff is None
        or moved > seen
        or seen >= min(kickoff, commence)
    ):
        return None
    quotes = proof.line_quotes(
        item,
        home_aliases=effective_scope.get("home_names", ()),
        away_aliases=effective_scope.get("away_names", ()),
    )
    if not quotes:
        return None
    return quotes, moved.isoformat()


def _publish_lines(
    conn: sqlite3.Connection,
    obs: sqlite3.Row,
    accepted: list[
        tuple[dict[str, Any], dict[str, dict[proof.LineMarket, proof.LineQuote]], str]
    ],
    stats: OddsIngestStats,
    *,
    purpose: SnapshotPurpose,
    meta: dict[str, str] | None,
) -> None:
    with atomic(conn):
        names = proof.independent_names(conn)
        blocked = ix_store.excluded_fixture_sources(conn)
        current = conn.execute(
            "SELECT * FROM quote_observations WHERE id=? AND source='propline'",
            (obs["id"],),
        ).fetchone()
        if current is None or any(current[k] != obs[k] for k in tuple(obs.keys())):
            return
        captured_iso = (
            datetime.fromisoformat(obs["observed_at"])
            .astimezone(UTC)
            .isoformat(timespec="microseconds")
        )
        for signed, books, source_updated_at in accepted:
            fid = signed["fixture_id"]
            row = proof.fixture(conn, fid)
            if row is None or proof.approval(conn, row, names) != signed:
                continue
            for book, markets in books.items():
                source = f"propline:{book}"
                if (fid, source) in blocked:
                    continue
                for market, quote in markets.items():
                    evidence = proof.line_receipt(
                        signed, obs["raw_sha256"], obs["observed_at"], book, quote
                    )
                    sels = (
                        (("h", quote.side_a_odds), ("a", quote.side_b_odds))
                        if market == "ah"
                        else (("over", quote.side_a_odds), ("under", quote.side_b_odds))
                    )
                    for sel, odds in sels:
                        sid = fx_store.insert_odds_snapshot(
                            conn,
                            SnapshotInput(
                                fixture_id=fid,
                                market_code=market,
                                selection_code=sel,
                                source=source,
                                odds=odds,
                                captured_at=captured_iso,
                                observed_at=obs["observed_at"],
                                source_updated_at=source_updated_at,
                                observation_id=obs["id"],
                                purpose=purpose,
                                meta={**(meta or {}), **evidence},
                            ),
                        )
                        if sid is None:
                            stats.duplicate_snapshots += 1
                        else:
                            stats.snapshots += 1


def _same_parsed_header(lhs: ParsedEvent, rhs: ParsedEvent) -> bool:
    return (
        lhs.event_id == rhs.event_id
        and lhs.sport_key == rhs.sport_key
        and lhs.home_team == rhs.home_team
        and lhs.away_team == rhs.away_team
        and lhs.commence_utc == rhs.commence_utc
        and lhs.last_update_utc == rhs.last_update_utc
        and lhs.observed_at == rhs.observed_at
        and lhs.observation_id == rhs.observation_id
    )


def _collect_accepted_for_obs(
    conn: sqlite3.Connection,
    oid: int,
    obs: sqlite3.Row,
    page: list[dict[str, object]],
    events: list[ParsedEvent],
    names: dict[int, set[str]],
) -> tuple[
    list[tuple[dict[str, Any], ParsedEvent]],
    list[
        tuple[dict[str, Any], dict[str, dict[proof.LineMarket, proof.LineQuote]], str]
    ],
]:
    accepted: list[tuple[dict[str, Any], ParsedEvent]] = []
    accepted_lines: list[
        tuple[dict[str, Any], dict[str, dict[proof.LineMarket, proof.LineQuote]], str]
    ] = []
    for event in events:
        if event.observation_id != oid:
            continue
        match = conn.execute(
            "SELECT fixture_id FROM propline_verified_binds "
            "WHERE event_id=? AND sport_key=?",
            (event.event_id, event.sport_key),
        ).fetchall()
        if (
            len(match) != 1
            or (row := proof.fixture(conn, match[0]["fixture_id"])) is None
        ):
            continue
        signed = proof.approval(conn, row, names)
        if signed is None:
            continue
        cur_scope = proof.scope(row, names)
        replayed = _replay(obs, page, signed, current_scope=cur_scope)
        if (
            replayed is not None
            and _same_parsed_header(replayed, event)
            and event.books.items() <= replayed.books.items()
        ):
            accepted.append((signed, replayed))
        line_replay = _replay_lines(obs, page, signed, current_scope=cur_scope)
        if line_replay is not None:
            accepted_lines.append((signed, line_replay[0], line_replay[1]))
    return accepted, accepted_lines


def store_events(
    conn: sqlite3.Connection,
    events: list[ParsedEvent],
    *,
    raw_root: Path | None = None,
    purpose: SnapshotPurpose = SnapshotPurpose.LIVE_CAPTURE,
    meta: dict[str, str] | None = None,
) -> OddsIngestStats:
    """在线与回补都按归档原文重验。调用方的对象不能创造价格或跳过竞争事件。"""
    stats = OddsIngestStats(events=len(events))
    if raw_root is None or not events:
        return stats
    names = proof.independent_names(conn)
    for oid in {e.observation_id for e in events if e.observation_id is not None}:
        obs = conn.execute(
            "SELECT * FROM quote_observations WHERE id=? AND source='propline'", (oid,)
        ).fetchone()
        if obs is None or not (page := proof.archive(raw_root, obs)):
            continue
        accepted, accepted_lines = _collect_accepted_for_obs(
            conn, oid, obs, page, events, names
        )
        if accepted:
            _publish(conn, obs, accepted, stats, purpose=purpose, meta=meta)
        if accepted_lines:
            _publish_lines(conn, obs, accepted_lines, stats, purpose=purpose, meta=meta)
    return stats


def _backfill_bind_on_page(  # noqa: PLR0913
    conn: sqlite3.Connection,
    obs: sqlite3.Row,
    page: list[dict[str, object]],
    entry: dict[str, Any],
    signed: dict[str, Any],
    cur_scope: Mapping[str, Any],
    stats: OddsIngestStats,
    *,
    apply: bool,
) -> None:
    entry["observations_scanned"] += 1
    fid, eid = entry["fixture_id"], entry["event_id"]
    event = _replay(obs, page, signed, current_scope=cur_scope)
    line_replay = _replay_lines(obs, page, signed, current_scope=cur_scope)
    if event is None and line_replay is None:
        return
    books = set(event.books if event is not None else ())
    if line_replay is not None:
        books.update(line_replay[0])
    entry["observations_with_event"] += 1
    entry["events"].append(
        {
            "observed_at": (
                event.observed_at if event is not None else str(obs["observed_at"])
            ),
            "books": sorted(books),
        }
    )
    if not apply:
        return
    backfill_meta = {"backfill": "srct-identity-batch3", "bind": f"{fid}:{eid}"}
    if event is not None:
        _publish(
            conn,
            obs,
            [(signed, event)],
            stats,
            purpose=SnapshotPurpose.CLOSING,
            meta=backfill_meta,
        )
    if line_replay is not None:
        _publish_lines(
            conn,
            obs,
            [(signed, line_replay[0], line_replay[1])],
            stats,
            purpose=SnapshotPurpose.CLOSING,
            meta=backfill_meta,
        )


def backfill_verified_binds(
    conn: sqlite3.Connection, *, raw_root: Path, apply: bool = True
) -> dict[str, Any]:
    """只处理当前仍有效的签认。按 sport 单遍解压归档原文重验回填。"""
    report: dict[str, Any] = {"binds": [], "snapshots": 0, "duplicate_snapshots": 0}
    names = proof.independent_names(conn)
    active_by_sport: dict[
        str,
        list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], OddsIngestStats]],
    ] = {}
    all_active: list[tuple[dict[str, Any], OddsIngestStats]] = []
    for fid, eid, sport in conn.execute(
        "SELECT fixture_id,event_id,sport_key FROM propline_verified_binds "
        "ORDER BY fixture_id"
    ):
        row = proof.fixture(conn, fid)
        signed = proof.approval(conn, row, names) if row is not None else None
        entry: dict[str, Any] = {
            "fixture_id": fid,
            "event_id": eid,
            "binding_current": signed is not None and signed["event_id"] == eid,
            "observations_scanned": 0,
            "observations_with_event": 0,
            "raw_unreadable": 0,
            "events": [],
        }
        report["binds"].append(entry)
        if not entry["binding_current"] or signed is None or row is None:
            continue
        stats = OddsIngestStats()
        cur_scope = proof.scope(row, names)
        active_by_sport.setdefault(str(sport), []).append(
            (entry, signed, cur_scope, stats)
        )
        all_active.append((entry, stats))

    for sport, active_binds in active_by_sport.items():
        for obs in _index(conn, sport):
            page = proof.archive(raw_root, obs)
            if page is None:
                for entry, _signed, _cur_scope, _stats in active_binds:
                    entry["observations_scanned"] += 1
                    entry["raw_unreadable"] += 1
                continue
            for entry, signed, cur_scope, stats in active_binds:
                _backfill_bind_on_page(
                    conn,
                    obs,
                    page,
                    entry,
                    signed,
                    cur_scope,
                    stats,
                    apply=apply,
                )

    for entry, stats in all_active:
        entry.update(
            snapshots=stats.snapshots, duplicate_snapshots=stats.duplicate_snapshots
        )
        report["snapshots"] += stats.snapshots
        report["duplicate_snapshots"] += stats.duplicate_snapshots
    return report


def _match_reason(
    sc: dict[str, Any], events: list[ParsedEvent]
) -> tuple[str, list[str]]:
    kickoff = fx_store.kickoff_to_utc(sc["kickoff_utc"])
    if kickoff is None:
        return "kickoff_unknown", []
    candidates = [
        e
        for e in events
        if e.sport_key == sc["sport_key"]
        and abs(_event_commence_utc(e) - kickoff) <= proof.WINDOW
    ]
    aligned = [
        e.event_id
        for e in candidates
        if _normalize_name(e.home_team) in sc["home_names"]
        and _normalize_name(e.away_team) in sc["away_names"]
    ]
    if len(aligned) > 1:
        return "ambiguous_time_window", aligned
    if aligned:
        return "review_required", aligned
    if any(
        _normalize_name(e.home_team) in sc["away_names"]
        and _normalize_name(e.away_team) in sc["home_names"]
        for e in candidates
    ):
        return "team_swap_mismatch", []
    if not candidates:
        return "no_event_in_window", []
    return (
        "team_name_conflict"
        if sc["home_names"] and sc["away_names"]
        else "missing_independent_alias"
    ), []


def join_fixtures(conn: sqlite3.Connection, events: list[ParsedEvent]) -> JoinReport:
    """独立标注完成前只列候选，严禁自动绑定或从待审关系回学别名。"""
    report = JoinReport()
    if not events:
        return report
    names = proof.independent_names(conn)
    for row in conn.execute(
        """
        SELECT f.*,c.odds_api_sport_key AS sport,c.tier FROM fixtures f
        JOIN competitions c ON c.id=f.competition_id WHERE f.propline_event_id IS NULL
        AND c.odds_api_sport_key=? AND EXISTS (
            SELECT 1 FROM match_codes mc WHERE mc.fixture_id=f.id AND mc.kind='jingcai')
    """,
        (events[0].sport_key,),
    ):
        report.tier1_total += int(row["tier"] == "tier1")
        reason, candidates = _match_reason(proof.scope(row, names), events)
        if any(
            not _free(conn, row["id"], eid) or not proof.permitted(conn, row["id"], eid)
            for eid in candidates
        ):
            reason = "occupied_or_excluded"
        report.unmatched.append(
            {
                "fixture_id": str(row["id"]),
                "reason": reason,
                "candidates": ",".join(sorted(candidates)),
            }
        )
    return report


def _assert_allowed_markets() -> None:
    """票 50 + T07：单请求只采 h2h,spreads,totals 三主市场（零额外请求倍增）。"""
    if ALLOWED_MARKETS != (
        "h2h",
        "spreads",
        "totals",
    ):  # pragma: no cover - 常量防护，防手改漂移
        raise ValueError(
            f"市场清单 {ALLOWED_MARKETS} 漂移（仅允许 h2h,spreads,totals）"
        )


@dataclass
class ProplineRunStats:
    """一轮 PropLine 采集的统计（credits_used 语义=请求数）。"""

    ingest: OddsIngestStats = field(default_factory=OddsIngestStats)
    requests_used: int = 0
    daily_remaining: int | None = None
    unavailable_sports: list[str] = field(default_factory=list)
    unmatched: int = 0
    skipped_no_books: int = 0  # 事件零完整书被静默丢的数（票 03 缺账）
    post_commence: int = 0  # 已开球事件只入观察不入对账的数（哨兵写侧防护）


def fetch_and_store_odds(  # noqa: PLR0913 哨兵窄化旋钮+测试注入口，cli/flow 共用
    conn: sqlite3.Connection,
    settings: Settings,
    client: httpx.Client,
    *,
    raw_root: Path | None = None,
    now: datetime | None = None,
    sport_keys: list[str] | None = None,
    books: tuple[str, ...] | None = None,
    skip_commenced: bool = False,
) -> ProplineRunStats:
    """
    完整采集：预算检查 → 逐 sport 拉取（unknown_sport 降级）→ join → 入库。

    X-Daily-Remaining 低于 propline_remaining_floor 即停止后续 sport
    （本sport数据已入库不回滚）；请求级 fail-closed 由
    check_request_budget/ProplineBudgetExceeded 保证。哨兵窄化参数
    （票 34）：sport_keys=显式 sport 集（缺省 discover_sport_keys）；
    books=服务端 bookmakers 过滤；skip_commenced=事件 commence_time 已过
    的书价只入观察（quote_observations/raw 证据层）不入对账（odds_snapshots）
    ——滚中行天然也被读侧资格线（captured_at < kickoff）挡掉，此处写侧
    再防一道（设计稿 §二.3）。
    """
    _assert_allowed_markets()
    moment = now or datetime.now(UTC)
    stats = ProplineRunStats()
    selected = discover_sport_keys(conn, settings) if sport_keys is None else sport_keys
    for sport_key in selected:
        if (
            stats.daily_remaining is not None
            and stats.daily_remaining <= settings.propline_remaining_floor
        ):
            break
        result = _fetch_sport_odds(
            conn,
            settings,
            client,
            sport_key,
            raw_root=raw_root,
            now=now,
            books=books,
        )
        stats.requests_used += 1
        stats.daily_remaining = result.remaining
        if result.unavailable:
            stats.unavailable_sports.append(sport_key)
        priced = sum(bool(e.books) for e in result.events)
        stats.ingest.events += priced
        stats.skipped_no_books += result.raw_events - priced
        join_report = join_fixtures(conn, result.events)
        stats.unmatched += len(join_report.unmatched)
        storable = result.events
        if skip_commenced:
            storable = [
                event for event in result.events if _event_commence_utc(event) > moment
            ]
            stats.post_commence += len(result.events) - len(storable)
        stored = store_events(conn, storable, raw_root=raw_root)
        stats.ingest.snapshots += stored.snapshots
        stats.ingest.duplicate_snapshots += stored.duplicate_snapshots
    stats.ingest.credits_used = stats.requests_used
    return stats
