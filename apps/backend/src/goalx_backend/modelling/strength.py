"""
M2. A small, odds-blind, forward-only Poisson state filter.

Attack and concession are deviations from a division's prior on the log
scale. European fixtures use the host competition tempo and the difference
of two pre-estimated common-scale ratings. No inferred cross-division default.
All environment parameters and revision IDs must be frozen before the fold.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from random import Random
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

type Nonempty = Annotated[str, Field(min_length=1)]
type Quantity = Annotated[float, Field(ge=0)]
type Rates = tuple[float, float]

_MAX_DRAWS = 64
_MIN_WEEKS = 4
_TEAM_VAR = 0.08
_HOME_VAR = 0.01
_WEEK = 7 * 86400


class _Record(BaseModel):
    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )


class Environment(_Record):
    """Neutral scoring rate, monthly log variance and optional interleague rating."""

    tempo: float = Field(gt=0, le=5)
    drift: float = Field(gt=0, le=0.1)
    level: float | None = Field(default=None, ge=-1, le=1)


class Club(_Record):
    """Persistent team identity and last observed coach/roster change token."""

    team: Nonempty
    division: Nonempty
    revision: str = ""
    promoted: bool = False


class Fixture(_Record):
    """Allowlisted fundamentals. Home divisions may differ from the competition."""

    sid: Nonempty
    home: Club
    away: Club
    kickoff: AwareDatetime
    league: Nonempty
    season: Nonempty

    @model_validator(mode="after")
    def distinct(self) -> Self:
        """A local derby still requires two club IDs."""
        if self.home.team == self.away.team:
            raise ValueError("same team")
        return self


class Process(_Record):
    """Paired effective npxG after source alignment, optional xGOT and exclusions."""

    effective: tuple[Quantity, Quantity]
    published: AwareDatetime


class Completed(_Record):
    """Goals and process observations have distinct availability clocks."""

    game: Fixture
    goals: tuple[Annotated[int, Field(ge=0)], Annotated[int, Field(ge=0)]]
    released: AwareDatetime
    process: Process | None = None

    @model_validator(mode="after")
    def after_kickoff(self) -> Self:
        """Malformed publication metadata cannot accelerate an update."""
        if self.released <= self.game.kickoff or (
            self.process and self.process.published <= self.game.kickoff
        ):
            raise ValueError("invalid release clock")
        return self

    def targets(self, cut: datetime) -> Rates:
        """Share weight between correlated goal and process channels."""
        h, a = self.goals
        if self.process is None or self.process.published > cut:
            return h, a
        x, y = self.process.effective
        return (h + x) / 2, (a + y) / 2


@dataclass(frozen=True)
class Prediction:
    """Intensities, aggregate log variance and paired block refits."""

    home: float
    away: float
    variance: float
    draws: tuple[Rates, ...]


@dataclass
class _State:
    attack: float = 0
    concede: float = 0
    var: float = _TEAM_VAR
    last: datetime | None = None
    season: str = ""
    club: Club | None = None

    def evolve(self, env: Environment, c: Club, g: Fixture) -> _State:
        elapsed = (g.kickoff - self.last).total_seconds() if self.last else 0
        moved = self.club is not None and self.club.division != c.division
        reset = moved or bool(self.season and self.season != g.season)
        revised = self.club is not None and c.revision != self.club.revision
        noise = env.drift * elapsed / (_WEEK * 4) + 0.04 * reset + 0.025 * revised
        retain = math.exp(-noise / _TEAM_VAR / 2)
        # Pool toward a weaker newcomer prior only at entry, not every week.
        prior = -0.10 if c.promoted and (self.club is None or moved) else 0
        return _State(
            retain * self.attack + prior,
            retain * self.concede - prior,
            min(self.var + noise, 0.22),
            g.kickoff,
            g.season,
            c,
        )


@dataclass
class _Filter:
    teams: dict[str, _State] = field(default_factory=dict)
    venue: dict[str, float] = field(default_factory=dict)

    def forecast(
        self, g: Fixture, env: Mapping[str, Environment]
    ) -> tuple[_State, _State, Rates]:
        home, away = env[g.home.division], env[g.away.division]
        delta = 0.0
        if g.home.division != g.away.division:
            if home.level is None or away.level is None:
                raise ValueError("missing common scale")
            delta = home.level - away.level
        h = self.teams.get(g.home.team, _State()).evolve(home, g.home, g)
        a = self.teams.get(g.away.team, _State()).evolve(away, g.away, g)
        tempo = env[g.league].tempo

        def rate(z: float) -> float:
            return max(0.08, min(5.0, tempo * math.exp(max(-5.0, min(z, 5.0)))))

        return (
            h,
            a,
            (
                rate(h.attack + a.concede + delta + self.venue.get(g.league, 0.15)),
                rate(a.attack + h.concede - delta),
            ),
        )

    def update(
        self, g: Fixture, env: Mapping[str, Environment], y: Rates, w: int
    ) -> None:
        h, a, (x, z) = self.forecast(g, env)
        # One diagonal Fisher scoring step with a shared prior for each side.
        home = w * (y[0] - x) / (1 + w * x * (h.var + a.var + _HOME_VAR))
        away = w * (y[1] - z) / (1 + w * z * (h.var + a.var))
        for c, s, att, con in ((g.home, h, home, away), (g.away, a, away, home)):
            s.attack += s.var * att
            s.concede += s.var * con
            s.var /= 1 + w * (x + z) * s.var / 2
            self.teams[c.team] = s
        bias = self.venue.get(g.league, 0.15) + _HOME_VAR * home
        self.venue[g.league] = min(0.5, max(-0.25, bias))


@dataclass(frozen=True)
class Model:
    """One fold, reusable over all of its targets. No receipt or price input."""

    cut: datetime
    divisions: Mapping[str, Environment]
    central: _Filter
    ensemble: tuple[_Filter, ...]
    seen: frozenset[str]

    def predict(self, game: Fixture) -> Prediction:
        """Project to kickoff without mutating the fold or other predictions."""
        if game.kickoff <= self.cut or game.sid in self.seen:
            raise ValueError("in-sample or beyond decision cut")
        h, a, (x, y) = self.central.forecast(game, self.divisions)
        pairs = tuple(f.forecast(game, self.divisions)[2] for f in self.ensemble)
        return Prediction(x, y, 2 * (h.var + a.var) + _HOME_VAR, pairs)


def fit(
    rows: Sequence[Completed],
    divisions: Mapping[str, Environment],
    cut: datetime,
    *,
    draws: int = 0,
) -> Model:
    """Refit in time order, with paired teams and channels per week."""
    if cut.utcoffset() is None or not 0 <= draws <= _MAX_DRAWS:
        raise ValueError("invalid fold")
    panel = sorted(
        (r for r in rows if r.released <= cut),
        key=lambda r: (r.game.kickoff, r.game.sid),
    )
    seen = frozenset(r.game.sid for r in panel)
    if len(panel) != len(seen):
        raise ValueError("duplicate game")
    weeks = [r.game.kickoff.astimezone(UTC).isocalendar()[:2] for r in panel]
    blocks = sorted(set(weeks))
    rng = Random(120928)  # noqa: S311 - deterministic week resampling
    samples = [
        Counter(rng.choices(blocks, k=len(blocks)))
        for _ in range(draws)
        if len(blocks) >= _MIN_WEEKS
    ]
    central = _Filter()
    ensemble = tuple(_Filter() for _ in samples)
    for r, key in zip(panel, weeks, strict=True):
        target = r.targets(cut)
        central.update(r.game, divisions, target, 1)
        for model, weights in zip(ensemble, samples, strict=True):
            if count := weights[key]:
                model.update(r.game, divisions, target, count)
    return Model(cut, dict(divisions), central, ensemble, seen)
