"""Independent team-sheet versions and as-of access shared by both lineup consumers."""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from goalx_backend.data import silver
from goalx_backend.data.corpus_store import CorpusStore

PROVIDER = "team_news"
DATASET = "prematch_news"
_ROLES = frozenset(
    [
        "GK",
        "G",
        "KEEPER",
        "GOALKEEPER",
        "D",
        "DF",
        "DEF",
        "DEFENDER",
        "CB",
        "LB",
        "RB",
        "WB",
        "LWB",
        "RWB",
        "M",
        "MF",
        "MID",
        "MIDFIELDER",
        "CM",
        "AM",
        "DM",
        "RM",
        "LM",
        "CAM",
        "CDM",
        "CMF",
        "F",
        "FW",
        "ST",
        "CF",
        "LW",
        "RW",
        "ATT",
        "ATTACKER",
        "FORWARD",
        "STRIKER",
    ]
)
_KEEPER = frozenset(("GK", "G", "KEEPER", "GOALKEEPER"))
_MIN_GAMES = 3
_MIN_STARTS = 2
_XI = 11
_MINUTES = 5
_SCHEMA = pa.schema(
    [
        (n, pa.string())
        for n in (
            "sid",
            "source",
            "snapshot_bucket",
            "content_hash",
            "published_at",
            "payload",
            "checksum",
        )
    ]
)


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Player(_Record):
    """A starter. An external numeric ID alone is never a confirmed mapping."""

    team: str
    name: str
    side: Literal["home", "away"]
    role: str
    raw_id: str
    stable_id: str | None
    value: float | None = Field(default=None, ge=0)


class Absence(_Record):
    """Unavailable, reported, confirmed and recovered are distinct timeline events."""

    team: str
    name: str
    raw_id: str
    state: Literal["reported", "confirmed", "recovered"]
    reason: str


class Sheet(_Record):
    """All starters and reported absences of one immutable HTTP response."""

    sid: str = Field(min_length=1)
    source: Literal["srct", "fotmob"]
    received: AwareDatetime
    kickoff: AwareDatetime | None
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    official: bool
    players: tuple[Player, ...]
    absences: tuple[Absence, ...] = ()
    readable_at: AwareDatetime | None = None

    def visible(
        self, cut: datetime, *, effective_salestop: datetime | None = None
    ) -> bool:
        """A sheet can cross folds only with its verified publication receipt."""
        limit = min(cut, effective_salestop) if effective_salestop is not None else cut
        return bool(
            self.readable_at
            and self.kickoff
            and self.received <= self.readable_at <= limit
            and self.readable_at < self.kickoff
        )

    @property
    def confirmed(self) -> bool:
        """Require two distinct teams, exactly one keeper each, and 22 mapped IDs."""
        if not self.official or self.kickoff is None or self.received >= self.kickoff:
            return False
        teams = set()
        for side in ("home", "away"):
            squad = [p for p in self.players if p.side == side]
            if len(squad) != _XI or sum(p.role in _KEEPER for p in squad) != 1:
                return False
            team_ids = {p.team.strip() for p in squad}
            if len(team_ids) != 1 or "" in team_ids:
                return False
            teams.update(team_ids)
        return (
            len(teams) == len(("home", "away"))
            and all(
                p.role in _ROLES
                and p.name.strip()
                and p.stable_id
                and p.stable_id.strip()
                and p.raw_id.strip() not in ("", "0")
                for p in self.players
            )
            and len({p.raw_id.strip() for p in self.players}) == 2 * _XI
            and len({p.stable_id.strip() for p in self.players if p.stable_id})
            == 2 * _XI
        )


def bucket(at: datetime) -> str:
    """Five-minute bucket for retries. A changed content digest always survives."""
    if at.utcoffset() is None:
        raise ValueError("ambiguous team news timestamp")
    return str(int(at.timestamp()) // (_MINUTES * 60))


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def publish(store: CorpusStore, sheet: Sheet, *, clock: Callable[[], datetime]) -> None:
    """Read back the complete snapshot first. Only then expose a version receipt."""
    slot = bucket(sheet.received)
    key = _sha(f"{sheet.source}/{sheet.sid}/{slot}/{sheet.digest}")
    target = store.silver_path(PROVIDER, DATASET) / key
    if (target / "data.parquet").exists():
        return
    payload = sheet.model_dump_json(exclude={"readable_at"})
    # Staging is outside the glob of acknowledged receipts.
    staged = store.silver_path(PROVIDER, "news_staged") / key
    silver.write_dataset_file(
        staged, [{"payload": payload}], pa.schema([("payload", pa.string())])
    )
    if pq.read_table(staged / "data.parquet").column(0).to_pylist() != [payload]:
        raise ValueError("news readback mismatch")
    at = clock()
    if at.utcoffset() is None or at < sheet.received:
        raise ValueError("invalid publication clock")
    receipt: dict[str, object] = {
        "sid": sheet.sid,
        "source": sheet.source,
        "snapshot_bucket": slot,
        "content_hash": sheet.digest,
        "published_at": at.astimezone(UTC).isoformat(),
        "payload": payload,
        "checksum": _sha(payload),
    }
    silver.write_dataset_file(target, [receipt], _SCHEMA)


def _read(
    con: duckdb.DuckDBPyConnection,
    sids: Sequence[str] | None,
    cut: datetime,
    limits: Mapping[str, datetime] | None = None,
) -> list[Sheet]:
    sql = """select sid,source,content_hash,payload,checksum,
       epoch_ms(try_cast(published_at as timestamptz)) as ready_ms
       from prematch_news where try_cast(published_at as timestamptz)<=?"""
    params: list[object] = [cut]
    if sids is not None:
        sql += " and sid in (select unnest(?))"
        params.append(list(sids))
    else:
        sql += " and try_cast(published_at as timestamptz)>=?"
        params.append(cut - timedelta(days=91))
    out = []
    for sid, source, digest, payload, checksum, ready_ms in con.execute(
        sql, params
    ).fetchall():
        ready = datetime.fromtimestamp(ready_ms / 1000.0, tz=UTC)
        if limits is not None and (sid not in limits or ready > limits[sid]):
            continue
        if not payload or _sha(payload) != checksum:
            raise ValueError("corrupt team news")
        sheet = Sheet.model_validate_json(payload)
        if (sid, source, digest) != (
            sheet.sid,
            sheet.source,
            sheet.digest,
        ) or sheet.received > ready:
            raise ValueError("inconsistent team sheet")
        if sheet.kickoff is None or ready < sheet.kickoff:
            out.append(sheet.model_copy(update={"readable_at": ready}))
    return out


def _resolve(sheets: Iterable[Sheet]) -> dict[str, Sheet]:
    # The primary source owns withdrawals. A later supplemental prediction
    # cannot undo an official XI or fill a missing player from another version.
    latest: dict[tuple[str, str], Sheet] = {}
    conflict = set()
    for sheet in sorted(sheets, key=lambda s: s.received):
        key = (sheet.sid, sheet.source)
        old = latest.get(key)
        if old and old.received == sheet.received and old.digest != sheet.digest:
            conflict.add(key)
        elif old is None or old.received < sheet.received:
            conflict.discard(key)
        latest[key] = sheet
    result = {}
    for key, s in sorted(latest.items(), key=lambda kv: kv[0][1] == "srct"):
        if key in conflict:
            result.pop(s.sid, None)
        else:
            result[s.sid] = s
    return result


def current(
    con: duckdb.DuckDBPyConnection,
    sids: Sequence[str],
    cut: datetime,
    limits: Mapping[str, datetime] | None = None,
) -> dict[str, Sheet]:
    """Pick one latest visible response. Never union positions across versions."""
    return _resolve(_read(con, sids, cut, limits))


def _regular(players: list[Player]) -> tuple[Player, ...] | None:
    freq = Counter(p.stable_id for p in players)
    regular = {k for k, n in freq.most_common(_XI) if n >= _MIN_STARTS}
    if len(regular) != _XI:
        return None
    if len(freq) > _XI and freq.most_common()[_XI][1] == freq.most_common()[_XI - 1][1]:
        return None
    group = {p.stable_id: p for p in players if p.stable_id in regular}
    if any(p.value is None for p in group.values()):
        return None
    return tuple(group.values())


def _reference(
    sheet: Sheet, history: Sequence[Sheet], cut: datetime
) -> dict[str, tuple[Player, ...]] | None:
    if (
        not sheet.confirmed
        or not sheet.visible(cut)
        or any(p.value is None for p in sheet.players)
    ):
        return None
    refs = {}
    previous = _resolve(
        s
        for s in history
        if s.visible(cut) and s.source == sheet.source and s.sid != sheet.sid
    )
    for team in {p.team for p in sheet.players}:
        squads = [
            [p for p in s.players if p.team == team]
            for s in sorted(previous.values(), key=lambda z: z.received)
            if s.confirmed and s.kickoff and cut - timedelta(days=90) <= s.kickoff < cut
        ]
        if sum(bool(s) for s in squads) < _MIN_GAMES:
            return None
        base = _regular([p for squad in squads for p in squad])
        if not base or _value(base) <= 0:
            return None
        refs[team] = base
    return refs


def _value(players: Sequence[Player]) -> float:
    return sum(p.value for p in players if p.value is not None)


def shock(
    sheet: Sheet, history: Sequence[Sheet], cut: datetime
) -> tuple[float, ...] | None:
    """Per side: value loss, missing keeper and top outfield absence."""
    refs = _reference(sheet, history, cut)
    if not refs:
        return None
    features = []
    for side in ("home", "away"):
        xi = [p for p in sheet.players if p.side == side]
        base = refs[xi[0].team]
        keepers = [p for p in base if p.role in _KEEPER]
        if len(keepers) != 1:
            return None
        field = [p for p in base if p.role not in _KEEPER]
        best = max(p.value or 0.0 for p in field)
        leaders = [p for p in field if p.value == best]
        active = {p.stable_id for p in xi}
        features.extend(
            (
                1 - _value(xi) / _value(base),
                float(keepers[0].stable_id not in active),
                sum(p.stable_id not in active for p in leaders) / len(leaders),
            )
        )
    return tuple(features)


def drop(sheet: Sheet, history: Sequence[Sheet], cut: datetime) -> float | None:
    """Percent lost against frequent starters in the two clubs' prior 90 days."""
    refs = _reference(sheet, history, cut)
    if refs is None:
        return None
    combined = sum(_value(xi) for xi in refs.values())
    strength = sum(p.value for p in sheet.players if p.value is not None)
    return round(max(0.0, 1 - strength / combined) * 100, 3)


def value_drop(
    con: duckdb.DuckDBPyConnection, sheet: Sheet, cut: datetime
) -> float | None:
    """Query history only for complete valued sheets."""
    if not sheet.confirmed or any(p.value is None for p in sheet.players):
        return None
    return drop(sheet, _read(con, None, cut), cut)
