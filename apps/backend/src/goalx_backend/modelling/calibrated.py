"""Frozen out-of-fold uncertainty cells, versioned artifact loader, and projection."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from goalx_backend.modelling.identification import Market
from goalx_backend.modelling.pricing_kernel import (
    DEFAULT_K_CONSERVATIVE,
    PricingKernelResult,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix

MODEL = "m1-joint-v1"
ARTIFACT_SCHEMA_VERSION = 1


def implementation_versions() -> dict[str, str]:
    """Return M1 model, calibration schema, and numeric dependency versions."""
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

    deps: dict[str, str] = {
        "model": MODEL,
        "calibration_schema": str(ARTIFACT_SCHEMA_VERSION),
    }
    for pkg in ("numpy", "scipy"):
        try:
            deps[pkg] = version(pkg)
        except PackageNotFoundError:
            deps[pkg] = "unknown"
    return deps


_ODDS_CUTS = (1.8, 2.5, 4.0, 10.0)
_HOUR_CUTS = (2, 6, 12)
_MAX_LOG_SHOCK = 4.0
_MAX_PERTURBED_RATE = 10.0
_MAX_SIGMA = 0.5
_VALID_MARKETS: frozenset[str] = frozenset({"had", "hhad", "ttg", "crs", "hafu"})

WILDCARD_BAND = -1
WILDCARD_HORIZON = -1
WILDCARD_TIER = "*"
WILDCARD_DIMENSIONS: tuple[str, ...] = ()

HIERARCHY_LEVEL_NAMES: tuple[str, ...] = (
    "exact_5d",
    "drop_dimensions",
    "drop_horizon",
    "drop_tier",
    "market_top",
)

type CalibrationLoadStatus = Literal["ok", "missing", "version_mismatch"]
type CalibrationHealthStatus = Literal[
    "healthy",
    "expiring_soon",
    "expired_fail_closed",
    "missing",
    "version_mismatch",
]

DEFAULT_CALIBRATION_WARN_HOURS = 168.0
#: Conservative calm-book micro-sigma baseline for legacy zero-baseline artifacts
#: (sits just above SINGLE_ANCHOR_DISPERSION_PRIOR = 0.018 so calm 1-2 book fixtures
#: suffer zero double-deduction while torn books always widen sigma_eff).
DEFAULT_LEGACY_CALM_MICRO_SIGMA = 0.020


@dataclass(frozen=True)
class CalibrationHealth:
    """Read-only health & expiry sentinel state for a CalibrationArtifact."""

    status: CalibrationHealthStatus
    diagnostic_only: bool
    artifact_version: str | None
    sha256: str | None
    expires_at: str | None
    remaining_hours: float | None
    reason: str | None

    def to_dict(self) -> dict[str, Any]:
        """Serialize health snapshot deterministically for ops API / CLI."""
        return {
            "status": self.status,
            "diagnostic_only": self.diagnostic_only,
            "artifact_version": self.artifact_version,
            "sha256": self.sha256,
            "expires_at": self.expires_at,
            "remaining_hours": self.remaining_hours,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Bucket:
    """Predeclared 5D discretization. Never select cells by realized error."""

    market: Market
    price_band: int
    tier: str
    horizon: int
    dimensions: tuple[str, ...]

    @classmethod
    def of(
        cls,
        market: Market,
        odds: float,
        tier: str,
        hours: float,
        dimensions: tuple[str, ...],
    ) -> Bucket:
        """Build identical training and serving keys."""
        return cls(
            market,
            sum(odds >= x for x in _ODDS_CUTS),
            tier,
            sum(hours >= x for x in _HOUR_CUTS),
            tuple(sorted(dimensions)),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize bucket key deterministically."""
        return {
            "market": self.market,
            "price_band": self.price_band,
            "tier": self.tier,
            "horizon": self.horizon,
            "dimensions": list(self.dimensions),
        }

    def canonical_key(self) -> str:
        """Deterministic cell identifier for cross-leg common-mode grouping."""
        dims = ",".join(self.dimensions)
        return f"{self.market}|b{self.price_band}|{self.tier}|h{self.horizon}|d:{dims}"

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Bucket:
        """Parse and validate a serialized bucket key."""
        market_raw = raw["market"]
        if not isinstance(market_raw, str) or market_raw not in _VALID_MARKETS:
            raise ValueError("invalid bucket market")
        price_band = raw["price_band"]
        horizon = raw["horizon"]
        tier = raw["tier"]
        dimensions = raw["dimensions"]
        if (
            type(price_band) is not int
            or type(horizon) is not int
            or not isinstance(tier, str)
            or not isinstance(dimensions, list)
            or any(not isinstance(d, str) for d in dimensions)
        ):
            raise ValueError("invalid bucket fields")
        return cls(
            cast(Market, market_raw),
            price_band,
            tier,
            horizon,
            tuple(sorted(dimensions)),
        )


def parent_buckets(bucket: Bucket) -> tuple[Bucket, ...]:
    """Return strict bottom-up coarsening chain (levels 1..4) for 5D shrinkage."""
    market = bucket.market
    return (
        Bucket(market, bucket.price_band, bucket.tier, bucket.horizon, ()),
        Bucket(market, bucket.price_band, bucket.tier, WILDCARD_HORIZON, ()),
        Bucket(market, bucket.price_band, WILDCARD_TIER, WILDCARD_HORIZON, ()),
        Bucket(market, WILDCARD_BAND, WILDCARD_TIER, WILDCARD_HORIZON, ()),
    )


@dataclass(frozen=True)
class Cell:
    """OOF error floor and columns of the log-space covariance square root."""

    version: str
    model: str
    policy: str
    bucket: Bucket
    available: datetime
    expires: datetime
    floor: float
    shocks: tuple[tuple[float, float, float, float], ...]
    validated: bool
    shrinkage_level: int = 0
    source_bucket: Bucket | None = None
    support_matches: int = 0
    support_weeks: int = 0
    insufficient_support: bool = False
    calibration_slope: float | None = None
    calibration_intercept: float = 0.0
    baseline_micro_sigma: float = 0.0

    def applicable(self, bucket: Bucket, policy: str, cutoff: datetime) -> bool:
        """A missing or expired certification yields diagnostic probabilities only."""
        return (
            self.validated
            and not self.insufficient_support
            and self.model == MODEL
            and bool(self.version)
            and self.policy == policy
            and self.bucket == bucket
            and self.available.utcoffset() is not None
            and self.expires.utcoffset() is not None
            and self.available < cutoff < self.expires
            and 0 <= self.floor <= _MAX_SIGMA
            and bool(self.shocks)
            and all(math.isfinite(x) for axis in self.shocks for x in axis)
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize cell deterministically."""
        out: dict[str, Any] = {
            "version": self.version,
            "model": self.model,
            "policy": self.policy,
            "bucket": self.bucket.to_dict(),
            "available": self.available.astimezone(UTC).isoformat(),
            "expires": self.expires.astimezone(UTC).isoformat(),
            "floor": float(self.floor),
            "shocks": [[float(x) for x in axis] for axis in self.shocks],
            "validated": bool(self.validated),
            "shrinkage_level": int(self.shrinkage_level),
            "source_bucket": (
                self.source_bucket.to_dict() if self.source_bucket is not None else None
            ),
            "support_matches": int(self.support_matches),
            "support_weeks": int(self.support_weeks),
            "insufficient_support": bool(self.insufficient_support),
            "calibration_slope": (
                float(self.calibration_slope)
                if self.calibration_slope is not None
                else None
            ),
            "calibration_intercept": float(self.calibration_intercept),
        }
        if self.baseline_micro_sigma > 0.0:
            out["baseline_micro_sigma"] = float(self.baseline_micro_sigma)
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> Cell:
        """Parse and validate a serialized cell."""
        available = _parse_aware_utc(str(raw["available"]))
        expires = _parse_aware_utc(str(raw["expires"]))
        bucket = Bucket.from_dict(raw["bucket"])
        src_raw = raw.get("source_bucket")
        source_bucket = Bucket.from_dict(src_raw) if src_raw is not None else None
        raw_shocks = raw["shocks"]
        if not isinstance(raw_shocks, list):
            raise ValueError("invalid shocks")
        shocks: list[tuple[float, float, float, float]] = []
        for axis in raw_shocks:
            if not isinstance(axis, list) or len(axis) != 4:  # noqa: PLR2004
                raise ValueError("invalid shock axis")
            vals = (float(axis[0]), float(axis[1]), float(axis[2]), float(axis[3]))
            if not all(math.isfinite(x) for x in vals):
                raise ValueError("non-finite shock")
            shocks.append(vals)
        floor = float(raw["floor"])
        if not math.isfinite(floor) or not (0.0 <= floor <= _MAX_SIGMA):
            raise ValueError("invalid floor")
        slope_raw = raw.get("calibration_slope")
        slope = float(slope_raw) if slope_raw is not None else None
        if slope is not None and not math.isfinite(slope):
            raise ValueError("invalid calibration_slope")
        intercept = float(raw.get("calibration_intercept", 0.0))
        if not math.isfinite(intercept):
            raise ValueError("invalid calibration_intercept")
        baseline_micro = float(raw.get("baseline_micro_sigma", 0.0))
        if not math.isfinite(baseline_micro) or baseline_micro < 0.0:
            raise ValueError("invalid baseline_micro_sigma")
        return cls(
            version=str(raw["version"]),
            model=str(raw["model"]),
            policy=str(raw["policy"]),
            bucket=bucket,
            available=available,
            expires=expires,
            floor=floor,
            shocks=tuple(shocks),
            validated=bool(raw["validated"]),
            shrinkage_level=int(raw.get("shrinkage_level", 0)),
            source_bucket=source_bucket,
            support_matches=int(raw.get("support_matches", 0)),
            support_weeks=int(raw.get("support_weeks", 0)),
            insufficient_support=bool(raw.get("insufficient_support", False)),
            calibration_slope=slope,
            calibration_intercept=intercept,
            baseline_micro_sigma=baseline_micro,
        )


def _parse_aware_utc(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return dt.astimezone(UTC)


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _payload_sha256(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _bucket_sort_key(bucket: Bucket) -> tuple[str, int, str, int, tuple[str, ...]]:
    return (
        bucket.market,
        bucket.price_band,
        bucket.tier,
        bucket.horizon,
        bucket.dimensions,
    )


@dataclass(frozen=True)
class ResolvedCell:
    """Cell resolved for a query bucket along with effective shrinkage depth."""

    cell: Cell
    shrinkage_level: int
    resolved_from: Bucket


@dataclass(frozen=True)
class CalibrationArtifact:
    """Immutable SHA-256 signed OOF calibration artifact."""

    artifact_version: str
    sha256: str
    model_version: str
    policy_version: str
    train_window_bounds: tuple[str, str]
    touch_registration_id: str
    available: datetime
    expires: datetime
    cells: Mapping[Bucket, Cell]
    insufficient_buckets: frozenset[Bucket]
    oof_audit: Mapping[str, Any]
    schema_version: int = ARTIFACT_SCHEMA_VERSION

    @classmethod
    def build(  # noqa: PLR0913 - explicit artifact provenance fields
        cls,
        *,
        model_version: str,
        policy_version: str,
        train_window_bounds: tuple[str, str],
        touch_registration_id: str,
        available: datetime,
        expires: datetime,
        cells: Mapping[Bucket, Cell],
        insufficient_buckets: frozenset[Bucket] = frozenset(),
        oof_audit: Mapping[str, Any] | None = None,
        version_prefix: str = "oof",
    ) -> CalibrationArtifact:
        """Compute canonical SHA-256 and construct a signed immutable artifact."""
        if available.utcoffset() is None or expires.utcoffset() is None:
            raise ValueError("artifact validity window must be timezone-aware")
        if expires <= available:
            raise ValueError("artifact expires must exceed available")
        if not touch_registration_id.strip():
            raise ValueError("touch_registration_id is required")
        audit = dict(oof_audit) if oof_audit is not None else {}
        body: dict[str, Any] = {
            "schema_version": ARTIFACT_SCHEMA_VERSION,
            "model_version": model_version,
            "policy_version": policy_version,
            "train_window_bounds": [train_window_bounds[0], train_window_bounds[1]],
            "touch_registration_id": touch_registration_id,
            "available": available.astimezone(UTC).isoformat(),
            "expires": expires.astimezone(UTC).isoformat(),
            "cells": [cells[b].to_dict() for b in sorted(cells, key=_bucket_sort_key)],
            "insufficient_buckets": [
                b.to_dict() for b in sorted(insufficient_buckets, key=_bucket_sort_key)
            ],
            "oof_audit": audit,
        }
        digest = _payload_sha256(body)
        artifact_version = f"{version_prefix}:{model_version}:{digest[:12]}"
        return cls(
            artifact_version=artifact_version,
            sha256=digest,
            model_version=model_version,
            policy_version=policy_version,
            train_window_bounds=(train_window_bounds[0], train_window_bounds[1]),
            touch_registration_id=touch_registration_id,
            available=available.astimezone(UTC),
            expires=expires.astimezone(UTC),
            cells=dict(cells),
            insufficient_buckets=frozenset(insufficient_buckets),
            oof_audit=audit,
            schema_version=ARTIFACT_SCHEMA_VERSION,
        )

    def _unsigned_payload(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "model_version": self.model_version,
            "policy_version": self.policy_version,
            "train_window_bounds": [
                self.train_window_bounds[0],
                self.train_window_bounds[1],
            ],
            "touch_registration_id": self.touch_registration_id,
            "available": self.available.astimezone(UTC).isoformat(),
            "expires": self.expires.astimezone(UTC).isoformat(),
            "cells": [
                self.cells[b].to_dict()
                for b in sorted(self.cells, key=_bucket_sort_key)
            ],
            "insufficient_buckets": [
                b.to_dict()
                for b in sorted(self.insufficient_buckets, key=_bucket_sort_key)
            ],
            "oof_audit": dict(self.oof_audit),
        }

    def to_payload(self) -> dict[str, Any]:
        """Return signed JSON-serializable payload dict."""
        body = self._unsigned_payload()
        body["sha256"] = self.sha256
        body["artifact_version"] = self.artifact_version
        return body

    def resolve(
        self, bucket: Bucket, policy: str, cutoff: datetime
    ) -> tuple[ResolvedCell | None, str | None]:
        """Walk bottom-up (exact -> parents) to resolve a qualified cell."""
        if (
            self.model_version != MODEL
            or self.policy_version != policy
            or cutoff.utcoffset() is None
            or not (self.available < cutoff < self.expires)
        ):
            return None, "calibration_version_mismatch"
        saw_insufficient = False
        chain = (bucket, *parent_buckets(bucket))
        for depth, candidate_key in enumerate(chain):
            cell = self.cells.get(candidate_key)
            if cell is not None:
                if cell.insufficient_support:
                    saw_insufficient = True
                    continue
                if cell.applicable(candidate_key, policy, cutoff):
                    effective_level = max(depth, cell.shrinkage_level)
                    source = (
                        cell.source_bucket
                        if cell.source_bucket is not None
                        else candidate_key
                    )
                    return ResolvedCell(cell, effective_level, source), None
            elif candidate_key in self.insufficient_buckets:
                saw_insufficient = True
        if saw_insufficient:
            return None, "insufficient_calibration_support"
        return None, "calibration_missing"


@dataclass(frozen=True)
class LoadedCalibration:
    """Result of loading a versioned calibration artifact (fail-closed)."""

    status: CalibrationLoadStatus
    artifact: CalibrationArtifact | None
    reason: str | None


def serialize_calibration_artifact(artifact: CalibrationArtifact) -> str:
    """Serialize artifact to deterministic JSON text."""
    return json.dumps(
        artifact.to_payload(), sort_keys=True, indent=2, ensure_ascii=True
    )


def write_calibration_artifact(path: Path, artifact: CalibrationArtifact) -> str:
    """Atomically write signed JSON artifact and return its content SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(serialize_calibration_artifact(artifact), encoding="utf-8")
    tmp_path.replace(path)
    return artifact.sha256


_CACHE_LOCK = threading.Lock()
_FILE_CACHE: dict[tuple[str, int, int], CalibrationArtifact | None] = {}


def _build_artifact_from_dict(
    raw: Mapping[str, Any], stored_sha: str, stored_ver: str
) -> CalibrationArtifact | None:
    schema_version = int(raw["schema_version"])
    if schema_version != ARTIFACT_SCHEMA_VERSION:
        return None
    bounds = raw["train_window_bounds"]
    if (
        not isinstance(bounds, list)
        or len(bounds) != 2  # noqa: PLR2004
        or not all(isinstance(x, str) for x in bounds)
    ):
        return None
    touch_id = raw["touch_registration_id"]
    if not isinstance(touch_id, str) or not touch_id.strip():
        return None
    available = _parse_aware_utc(str(raw["available"]))
    expires = _parse_aware_utc(str(raw["expires"]))
    if expires <= available:
        return None
    cells = {c.bucket: c for c in (Cell.from_dict(cr) for cr in raw["cells"])}
    insufficient = frozenset(
        Bucket.from_dict(b_raw) for b_raw in raw.get("insufficient_buckets", [])
    )
    oof_audit = raw.get("oof_audit", {})
    if not isinstance(oof_audit, dict):
        return None
    return CalibrationArtifact(
        artifact_version=stored_ver,
        sha256=stored_sha,
        model_version=str(raw["model_version"]),
        policy_version=str(raw["policy_version"]),
        train_window_bounds=(bounds[0], bounds[1]),
        touch_registration_id=touch_id,
        available=available,
        expires=expires,
        cells=cells,
        insufficient_buckets=insufficient,
        oof_audit=oof_audit,
        schema_version=schema_version,
    )


def _parse_and_verify_artifact(path: Path) -> CalibrationArtifact | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    stored_sha = raw.get("sha256")
    stored_ver = raw.get("artifact_version")
    if not isinstance(stored_sha, str) or not isinstance(stored_ver, str):
        return None
    unsigned = {k: v for k, v in raw.items() if k not in {"sha256", "artifact_version"}}
    if not hmac.compare_digest(_payload_sha256(unsigned), stored_sha):
        return None
    try:
        return _build_artifact_from_dict(raw, stored_sha, stored_ver)
    except (KeyError, TypeError, ValueError):
        return None


def _lookup_cached_artifact(path: Path) -> CalibrationArtifact | None:
    st = path.stat()
    cache_key = (str(path.resolve(strict=False)), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        hit = cache_key in _FILE_CACHE
        cached = _FILE_CACHE.get(cache_key)
    if hit:
        return cached
    artifact = _parse_and_verify_artifact(path)
    with _CACHE_LOCK:
        if len(_FILE_CACHE) > 32:  # noqa: PLR2004
            _FILE_CACHE.clear()
        _FILE_CACHE[cache_key] = artifact
    return artifact


def load_calibration_artifact(
    path: Path | None,
    *,
    expected_model: str = MODEL,
    expected_policy: str | None = None,
) -> LoadedCalibration:
    """Load and verify a SHA-256 + version signed artifact (fail-closed)."""
    if path is None or not path.is_file():
        return LoadedCalibration("missing", None, "calibration_missing")
    try:
        artifact = _lookup_cached_artifact(path)
    except OSError:
        return LoadedCalibration("missing", None, "calibration_missing")
    version_ok = (
        artifact is not None
        and artifact.model_version == expected_model
        and (expected_policy is None or artifact.policy_version == expected_policy)
    )
    if not version_ok or artifact is None:
        return LoadedCalibration(
            "version_mismatch", None, "calibration_version_mismatch"
        )
    return LoadedCalibration("ok", artifact, None)


def active_calibration_version_tag(
    path: Path | None,
    *,
    expected_model: str = MODEL,
    expected_policy: str | None = None,
) -> str:
    """Return compact watermark tag for live snapshot cache invalidation."""
    loaded = load_calibration_artifact(
        path, expected_model=expected_model, expected_policy=expected_policy
    )
    if loaded.status == "ok" and loaded.artifact is not None:
        return loaded.artifact.artifact_version
    if loaded.status == "version_mismatch":
        return "version_mismatch"
    return "none"


def inspect_calibration_artifact(
    path: Path | None,
    *,
    now: datetime,
    expected_model: str = MODEL,
    expected_policy: str | None = None,
    warn_hours: float = DEFAULT_CALIBRATION_WARN_HOURS,
) -> CalibrationHealth:
    """Evaluate signed calibration artifact health and remaining validity window."""
    loaded = load_calibration_artifact(
        path, expected_model=expected_model, expected_policy=expected_policy
    )
    if loaded.status == "missing":
        return CalibrationHealth(
            status="missing",
            diagnostic_only=True,
            artifact_version=None,
            sha256=None,
            expires_at=None,
            remaining_hours=None,
            reason=loaded.reason or "calibration_missing",
        )
    if loaded.status == "version_mismatch" or loaded.artifact is None:
        return CalibrationHealth(
            status="version_mismatch",
            diagnostic_only=True,
            artifact_version=None,
            sha256=None,
            expires_at=None,
            remaining_hours=None,
            reason=loaded.reason or "calibration_version_mismatch",
        )
    artifact = loaded.artifact
    aware_now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    remaining_hours = (artifact.expires - aware_now).total_seconds() / 3600.0
    expires_at = artifact.expires.astimezone(UTC).isoformat()
    if remaining_hours <= 0.0:
        return CalibrationHealth(
            status="expired_fail_closed",
            diagnostic_only=True,
            artifact_version=artifact.artifact_version,
            sha256=artifact.sha256,
            expires_at=expires_at,
            remaining_hours=round(remaining_hours, 2),
            reason="calibration_expired",
        )
    if remaining_hours <= warn_hours:
        return CalibrationHealth(
            status="expiring_soon",
            diagnostic_only=False,
            artifact_version=artifact.artifact_version,
            sha256=artifact.sha256,
            expires_at=expires_at,
            remaining_hours=round(remaining_hours, 2),
            reason="calibration_expiring_soon",
        )
    return CalibrationHealth(
        status="healthy",
        diagnostic_only=False,
        artifact_version=artifact.artifact_version,
        sha256=artifact.sha256,
        expires_at=expires_at,
        remaining_hours=round(remaining_hours, 2),
        reason=None,
    )


def projection(
    matrix: ScoreMatrix,
    split: float | tuple[float, float],
    market: Market,
    line: float | None,
) -> dict[str, float]:
    """Read a legal marginal without substituting one market for another."""
    if market == "hhad":
        return (
            matrix.hhad(line) if line is not None and float(line).is_integer() else {}
        )
    if market == "hafu":
        return matrix.hafu(half_split=split)
    if market == "ttg":
        return matrix.ttg()
    if market == "crs":
        return matrix.crs()
    return matrix.had()


@dataclass(frozen=True)
class Estimate:
    """One conservative envelope, also consumed directly by ticket allocation."""

    point: float
    sigma: float
    feasible: float

    @property
    def lower(self) -> float:
        """Take the conservative envelope once."""
        return max(
            0.0, min(self.feasible, self.point - DEFAULT_K_CONSERVATIVE * self.sigma)
        )

    @property
    def upper(self) -> float:
        """Display upper side of the calibrated band."""
        return min(1.0, self.point + DEFAULT_K_CONSERVATIVE * self.sigma)


def effective_sigma(
    sigma_oof: float,
    sigma_micro: float,
    baseline_micro_sigma: float = 0.0,
) -> float:
    """
    Orthogonally combine OOF cell sigma with excess per-fixture micro uncertainty.

    ``sqrt(sigma_oof^2 + max(0, sigma_micro^2 - baseline_micro_sigma^2))``:
    calm fixtures (``sigma_micro <= baseline``) incur zero double deduction.
    """
    excess_var = max(0.0, sigma_micro * sigma_micro - baseline_micro_sigma**2)
    return math.sqrt(sigma_oof * sigma_oof + excess_var)


def estimate(
    kernel: PricingKernelResult,
    cell: Cell,
    code: str,
    line: float | None,
    feasible_min: float,
    *,
    kernel_micro_sigma: float | None = None,
) -> Estimate | None:
    """Propagate covariance with log-intensity central perturbations of ScoreMatrix."""
    market = cell.bucket.market
    base_split = kernel.half_split
    p = projection(kernel.matrix, base_split, market, line).get(code)
    if p is None or not 0 < p < 1 or not 0 <= feasible_min <= p:
        return None
    variance = 0.0
    for d_eta_h, d_eta_a, dr, ds in cell.shocks:
        if abs(d_eta_h) > _MAX_LOG_SHOCK or abs(d_eta_a) > _MAX_LOG_SHOCK:
            return None
        ends: list[float] = []
        for sign in (-1, 1):
            h = kernel.lam_home * math.exp(sign * d_eta_h)
            a = kernel.lam_away * math.exp(sign * d_eta_a)
            rho = kernel.rho + sign * dr
            if kernel.alpha_ht_home == kernel.alpha_ht_away:
                split: float | tuple[float, float] = kernel.alpha_ht + sign * ds
                split_ok = 0 < split < 1
            else:
                sh = kernel.alpha_ht_home + sign * ds
                sa = kernel.alpha_ht_away + sign * ds
                split = (sh, sa)
                split_ok = 0 < sh < 1 and 0 < sa < 1
            if (
                not math.isfinite(h)
                or not math.isfinite(a)
                or min(h, a) <= 0
                or max(h, a) > _MAX_PERTURBED_RATE
                or not split_ok
                or min(1 - h * a * rho, 1 + h * rho, 1 + a * rho, 1 - rho) < 0
            ):
                return None
            grid = ScoreMatrix.from_overdispersed(
                h, a, rho=rho, overdispersion=kernel.kappa
            )
            ends.append(projection(grid, split, market, line)[code])
        variance += ((ends[1] - ends[0]) / 2) ** 2
    sigma_oof = max(math.sqrt(variance), cell.floor)
    kernel_micro = (
        kernel_micro_sigma
        if kernel_micro_sigma is not None
        else math.hypot(kernel.cross_book_dispersion, kernel.fit_rmse)
    )
    effective_baseline = (
        cell.baseline_micro_sigma
        if cell.baseline_micro_sigma > 0.0
        else DEFAULT_LEGACY_CALM_MICRO_SIGMA
    )
    if math.isfinite(kernel_micro):
        sigma = effective_sigma(sigma_oof, max(0.0, kernel_micro), effective_baseline)
    else:
        sigma = sigma_oof
    if not 0 < sigma <= _MAX_SIGMA:
        return None
    return Estimate(p, sigma, feasible_min)
