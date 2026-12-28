"""Per-league, as-of process panel for DC. No outcome, quote or holdout inputs."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date

import numpy as np

from goalx_backend.modelling.dc_model import DCArtifact
from goalx_backend.modelling.xg_dc import XGRow, fit_xg_dc

type GameKey = tuple[str, str, str]
_MIN_PAIRS = 20
_SEASON_START = 7
_MIN_WEEKS = 2
_SCALE_WINDOW = 80
_MAX_BOOT = 12
_STALE = 56
_MAX_GAPS = 7


@dataclass(frozen=True)
class ProcessGame:
    """Full-time local stats with explicit native or estimated npxG."""

    row: XGRow
    home_xgot: float | None
    away_xgot: float | None
    origin: str


@dataclass(frozen=True)
class Recency:
    """Team and source clock measured at one forecast."""

    last: str | None
    age: int | None
    missing: int

    @property
    def weight(self) -> float:
        """Attenuate for idle time and missed fixtures independently."""
        if self.age is None or self.age >= _STALE or self.missing >= _MAX_GAPS:
            return 0.0
        # Seven-day grace, then two-week and two-game half lives.
        fade = min(1.0, (_STALE - self.age) / 14, (_MAX_GAPS - self.missing) / 2)
        return fade * 2.0 ** (-max(0, self.age - 7) / 14 - self.missing / 2)


@dataclass(frozen=True)
class Freshness:
    """Weaker side sets the match weight."""

    weight: float
    cutoff: str | None
    reason: str | None
    teams: dict[str, dict[str, Recency]]


@dataclass(frozen=True)
class Panel:
    """Unique games and the source coverage behind a single league fit."""

    rows: list[XGRow]
    clocks: dict[str, dict[str, Recency]]
    switched: int
    with_xgot: int
    unscaled: int

    def for_match(self, home: str, away: str) -> Freshness:
        """Keep the original outage visible after a source switch."""
        teams = {t: self.clocks[t] for t in (home, away)}
        combined = [cc["combined"] for cc in teams.values()]
        latest = min(x.last or "" for x in combined) or None
        old = min((cc["understat"] for cc in teams.values()), key=lambda c: c.weight)
        reason = None
        if old.age is None:
            reason = "understat_missing"
        elif old.weight < 1:
            reason = f"understat_stale_{old.age}d_missing_{old.missing}"
        return Freshness(min(x.weight for x in combined), latest, reason, teams)


def _key(row: XGRow) -> GameKey:
    return row.match_date, row.home_team, row.away_team


@dataclass
class _Scale:
    pairs: deque[tuple[float, float]]

    def ratio(self) -> float | None:
        if len(self.pairs) < _MIN_PAIRS:
            return None
        denom = sum(x for x, _ in self.pairs)
        return sum(y for _, y in self.pairs) / denom if denom > 0 else None


def _aligned(g: ProcessGame, n: _Scale, o: _Scale) -> tuple[XGRow, bool] | None:
    base = n.ratio()
    if base is None or base <= 0:
        return None
    r = g.row
    h, a = r.xg_home * base, r.xg_away * base
    on = o.ratio()
    if g.home_xgot is not None and g.away_xgot is not None and on and on > 0:
        # xGOT is post-shot. Only use a small calibrated process feature
        # when both sides have npxG and there is independent paired support.
        h = 0.8 * h + 0.2 * g.home_xgot * on
        a = 0.8 * a + 0.2 * g.away_xgot * on
        return XGRow(*_key(r), h, a), True
    return XGRow(*_key(r), h, a), False


def _clocks(
    played: set[GameKey], sources: dict[str, set[GameKey]], cut: date
) -> dict[str, dict[str, Recency]]:
    games: dict[str, set[GameKey]] = defaultdict(set)
    for k in played:
        for t in k[1:]:
            games[t].add(k)
    result: dict[str, dict[str, Recency]] = {}
    for team, keys in games.items():
        result[team] = {}
        for src, history in sources.items():
            present = keys.intersection(history)
            last = max((key[0] for key in present), default=None)
            age = (cut - date.fromisoformat(last)).days if last else None
            result[team][src] = Recency(
                last, age, sum(1 for k in keys if last is None or k[0] > last)
            )
    return result


def prepare(
    external: list[XGRow], local: list[ProcessGame], completed: list[GameKey], cut: date
) -> Panel:
    """Use earlier paired days in this league-season and one row per match."""
    until = cut.isoformat()
    refs = {_key(r): r for r in external if r.match_date <= until}
    deep = {_key(g.row): g for g in local if g.row.match_date <= until}
    staged = dict(refs)
    scales: dict[tuple[int, str], _Scale] = defaultdict(
        lambda: _Scale(deque(maxlen=_SCALE_WINDOW))
    )
    with_xgot = unscaled = 0
    # Consume an entire day before adding it to the calibration window.
    by_day: dict[str, list[GameKey]] = defaultdict(list)
    for key in sorted(deep):
        by_day[key[0]].append(key)
    for day, keys in by_day.items():
        dt = date.fromisoformat(day)
        season = dt.year - int(dt.month < _SEASON_START)
        for key in keys:
            if key in refs:
                continue
            g = deep[key]
            pair = _aligned(g, scales[season, g.origin], scales[season, "xgot"])
            if pair is None:
                unscaled += 1
                continue
            staged[key], used = pair
            with_xgot += int(used)
        for key in keys:
            if key in refs:
                g = deep[key]
                ref = refs[key].xg_home + refs[key].xg_away
                scales[season, g.origin].pairs.append(
                    (g.row.xg_home + g.row.xg_away, ref)
                )
                if g.home_xgot is not None and g.away_xgot is not None:
                    scales[season, "xgot"].pairs.append(
                        (g.home_xgot + g.away_xgot, ref)
                    )
    played = {k for k in completed if k[0] <= until} | set(refs) | set(deep)
    clocks = _clocks(
        played,
        {"understat": set(refs), "deep": set(deep), "combined": set(staged)},
        cut,
    )
    return Panel(
        [staged[k] for k in sorted(staged)],
        clocks,
        len(staged) - len(refs),
        with_xgot,
        unscaled,
    )


def week_bootstrap(
    rows: list[XGRow], competition: str, count: int
) -> tuple[DCArtifact, ...]:
    """Refit by ISO week once per league, anchored at the original as-of date."""
    blocks: dict[tuple[int, int], list[XGRow]] = defaultdict(list)
    for r in rows:
        blocks[date.fromisoformat(r.match_date).isocalendar()[:2]].append(r)
    if len(blocks) < _MIN_WEEKS or count <= 0:
        return ()
    groups = list(blocks.values())
    cut = date.fromisoformat(max(r.match_date for r in rows))
    rng = np.random.default_rng(714)
    models = []
    for _ in range(min(count, _MAX_BOOT)):
        sample = [
            row
            for i in rng.integers(len(groups), size=len(groups))
            for row in groups[i]
        ]
        try:
            models.append(fit_xg_dc(sample, competition=competition, as_of=cut))
        except ValueError:
            continue
    return tuple(models)
