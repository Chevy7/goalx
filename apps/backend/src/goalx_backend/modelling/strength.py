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
_PROMOTED_VAR = 0.14
_PROMOTED_PRIOR = -0.18
_HOME_VAR = 0.01
_GLOBAL_HFA_PRIOR = 0.15
_GLOBAL_HFA_STEP = 0.0025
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
    promoted_prior: float = Field(default=_PROMOTED_PRIOR, ge=-1.0, le=0.0)
    promoted_var: float = Field(default=_PROMOTED_VAR, gt=0.0, le=0.40)
    hfa_prior: float | None = Field(default=None, ge=-0.25, le=0.50)
    hfa_decay: float = Field(default=0.75, gt=0.0, le=1.0)
    hfa_pool_weight: float = Field(default=6.0, ge=0.0, le=100.0)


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

    def evolve(
        self,
        env: Environment,
        c: Club,
        g: Fixture,
        *,
        from_env: Environment | None = None,
    ) -> _State:
        elapsed = (g.kickoff - self.last).total_seconds() if self.last else 0
        moved = self.club is not None and self.club.division != c.division
        reset = moved or bool(self.season and self.season != g.season)
        revised = self.club is not None and c.revision != self.club.revision
        noise = env.drift * elapsed / (_WEEK * 4) + 0.04 * reset + 0.025 * revised
        retain = math.exp(-noise / _TEAM_VAR / 2)
        lower_arrival = (
            moved
            and from_env is not None
            and env.level is not None
            and from_env.level is not None
            and env.level > from_env.level
        )
        promoted_entry = (self.club is None and c.promoted) or (
            moved and (c.promoted or lower_arrival)
        )
        # Pool toward a competition-calibrated weaker newcomer prior only at entry.
        prior = env.promoted_prior if promoted_entry else 0.0
        base_var = max(self.var, env.promoted_var) if promoted_entry else self.var
        cap_var = 0.30 if promoted_entry else 0.22
        return _State(
            retain * self.attack + prior,
            retain * self.concede - prior,
            min(base_var + noise, cap_var),
            g.kickoff,
            g.season,
            c,
        )


@dataclass
class _HFAState:
    effect: float = _GLOBAL_HFA_PRIOR
    count: float = 0.0
    season: str = ""


@dataclass
class _Filter:
    teams: dict[str, _State] = field(default_factory=dict)
    venue: dict[str, _HFAState] = field(default_factory=dict)
    global_hfa: float = _GLOBAL_HFA_PRIOR

    def hfa(
        self,
        league: str,
        env: Mapping[str, Environment],
        *,
        season: str | None = None,
    ) -> float:
        """Dynamic per-competition HFA with seasonal decay & global partial pooling."""
        cfg = env.get(league)
        prior = (
            cfg.hfa_prior
            if cfg is not None and cfg.hfa_prior is not None
            else self.global_hfa
        )
        decay = cfg.hfa_decay if cfg is not None else 0.75
        pool_w = cfg.hfa_pool_weight if cfg is not None else 6.0
        state = self.venue.get(league)
        if state is None:
            return prior
        eff = state.effect
        cnt = state.count
        if season and state.season and state.season != season:
            eff = prior + decay * (eff - prior)
            cnt = decay * cnt
        if cnt + pool_w <= 0:
            return prior
        return min(0.5, max(-0.25, (cnt * eff + pool_w * prior) / (cnt + pool_w)))

    def forecast(
        self, g: Fixture, env: Mapping[str, Environment]
    ) -> tuple[_State, _State, Rates]:
        home, away = env[g.home.division], env[g.away.division]
        delta = 0.0
        if g.home.division != g.away.division:
            if home.level is None or away.level is None:
                raise ValueError("missing common scale")
            delta = home.level - away.level
        prev_h = self.teams.get(g.home.team, _State())
        prev_a = self.teams.get(g.away.team, _State())
        from_h = env.get(prev_h.club.division) if prev_h.club is not None else None
        from_a = env.get(prev_a.club.division) if prev_a.club is not None else None
        h = prev_h.evolve(home, g.home, g, from_env=from_h)
        a = prev_a.evolve(away, g.away, g, from_env=from_a)
        tempo = env[g.league].tempo
        hfa_val = self.hfa(g.league, env, season=g.season)

        def rate(z: float) -> float:
            return max(0.08, min(5.0, tempo * math.exp(max(-5.0, min(z, 5.0)))))

        return (
            h,
            a,
            (
                rate(h.attack + a.concede + delta + hfa_val),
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
        cfg = env[g.league]
        prior = cfg.hfa_prior if cfg.hfa_prior is not None else self.global_hfa
        state = self.venue.get(g.league)
        if state is None:
            eff, cnt = prior, 0.0
        elif state.season and state.season != g.season:
            eff = prior + cfg.hfa_decay * (state.effect - prior)
            cnt = cfg.hfa_decay * state.count
        else:
            eff, cnt = state.effect, state.count
        bias = min(0.5, max(-0.25, eff + _HOME_VAR * home))
        self.venue[g.league] = _HFAState(effect=bias, count=cnt + w, season=g.season)
        self.global_hfa = min(
            0.5, max(-0.25, self.global_hfa + _GLOBAL_HFA_STEP * home)
        )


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


class OnlineFilter:
    """Odds-blind, forward-only M2 filter for sequential pre-match rate emission."""

    def __init__(self) -> None:
        self._inner = _Filter()

    def forecast(self, game: Fixture, divisions: Mapping[str, Environment]) -> Rates:
        """Emit pre-match expected ``(home_goals, away_goals)`` without mutating."""
        return self._inner.forecast(game, divisions)[2]

    def update(
        self,
        game: Fixture,
        divisions: Mapping[str, Environment],
        target: Rates,
        weight: int = 1,
    ) -> None:
        """Apply one Fisher scoring step strictly after emitting ``forecast``."""
        self._inner.update(game, divisions, target, weight)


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
