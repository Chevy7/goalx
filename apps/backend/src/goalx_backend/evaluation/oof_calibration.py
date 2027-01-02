"""6-stage forward-only rolling OOF calibration pipeline for M0 and M1 (Ticket 06)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.research_ledger import Access
from goalx_backend.evaluation.challenge import (
    DEFAULT_G3_SEALED_START,
    Design,
    Key,
    Phase,
    Trial,
)
from goalx_backend.evaluation.reliability import (
    Delta,
    Observation,
    fit_hierarchical_cells,
)
from goalx_backend.modelling import calibrated, market_panel
from goalx_backend.modelling.calibrated import (
    MODEL,
    Bucket,
    CalibrationArtifact,
)

_BINS = 10
_MIN_PROB = 1e-6
_MAX_PROB = 1.0 - 1e-6


@dataclass(frozen=True)
class CalibrationSample:
    """One match opportunity entering the rolling OOF calibration pipeline."""

    trial: Trial
    bucket: Bucket
    policy: str
    model: str
    probability: float
    hit: bool
    outcome_code: str
    outcome_class: int
    odds: float
    line: int | None
    market_group: str
    delta_log: Delta
    overdispersed_probability: float | None = None
    classic_triple: tuple[float, float, float] | None = None
    overdispersed_triple: tuple[float, float, float] | None = None
    market_board: market_panel.MarketBoard | None = None
    micro_sigma: float = 0.0


@dataclass(frozen=True)
class BinaryMetrics:
    """Same-denominator binary proper scoring metrics + ECE."""

    n: int
    logloss: float
    brier: float
    ece: float

    def to_dict(self) -> dict[str, int | float]:
        """Serialize metrics deterministically."""
        return {
            "n": self.n,
            "logloss": round(self.logloss, 6),
            "brier": round(self.brier, 6),
            "ece": round(self.ece, 6),
        }


@dataclass(frozen=True)
class FoldSummary:
    """Audit record for one forward-only rolling time fold."""

    fold_index: int
    train_settled_max: datetime
    val_start: datetime
    val_end: datetime
    n_train: int
    n_val: int
    classic_logloss: float
    overdispersed_logloss: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize fold summary."""
        return {
            "fold_index": self.fold_index,
            "train_settled_max": self.train_settled_max.astimezone(UTC).isoformat(),
            "val_start": self.val_start.astimezone(UTC).isoformat(),
            "val_end": self.val_end.astimezone(UTC).isoformat(),
            "n_train": self.n_train,
            "n_val": self.n_val,
            "classic_logloss": round(self.classic_logloss, 6),
            "overdispersed_logloss": round(self.overdispersed_logloss, 6),
        }


@dataclass(frozen=True)
class OOFComparisonTable:
    """Same-denominator ECE / LogLoss / Brier comparison across classic & challenger."""

    classic: BinaryMetrics
    overdispersed: BinaryMetrics
    m0: BinaryMetrics | None
    slices: dict[str, dict[str, dict[str, int | float]]]

    def to_dict(self) -> dict[str, Any]:
        """Serialize full comparison table."""
        return {
            "classic": self.classic.to_dict(),
            "overdispersed": self.overdispersed.to_dict(),
            "m0": self.m0.to_dict() if self.m0 is not None else None,
            "slices": self.slices,
        }


@dataclass(frozen=True)
class PipelineResult:
    """Signed calibration artifact paired with rolling fold & OOF audit summaries."""

    artifact: CalibrationArtifact
    folds: tuple[FoldSummary, ...]
    comparison: OOFComparisonTable


def _clip_prob(p: float) -> float:
    return min(_MAX_PROB, max(_MIN_PROB, float(p)))


def _binary_metrics(probs: Sequence[float], hits: Sequence[bool]) -> BinaryMetrics:
    if not probs:
        return BinaryMetrics(0, 0.0, 0.0, 0.0)
    p = np.asarray([_clip_prob(v) for v in probs], dtype=float)
    y = np.asarray([1.0 if h else 0.0 for h in hits], dtype=float)
    ll = float(-(y * np.log(p) + (1.0 - y) * np.log(1.0 - p)).mean())
    brier = float(np.square(p - y).mean())
    bins = np.minimum(_BINS - 1, (p * _BINS).astype(int))
    ece = 0.0
    n = float(len(p))
    for i in range(_BINS):
        mask = bins == i
        if np.any(mask):
            ece += abs(float(p[mask].mean() - y[mask].mean())) * (float(mask.sum()) / n)
    return BinaryMetrics(len(p), ll, brier, ece)


def _authorize_all_samples(
    samples: Sequence[CalibrationSample],
    *,
    design: Design,
    access: Access,
    origin: str,
    available: datetime,
) -> None:
    """Hard-block SEALED/FORWARD/RESERVED/CONTAMINATED/UNKNOWN BEFORE any fit."""
    if not samples:
        raise ValueError("calibration pipeline requires at least one sample")
    trials = [s.trial for s in samples]
    # First check research ledger allow-list directly (blocks reserved/unknown/contam).
    access.require_development([f"sid:{t.key.sid}" for t in trials], origin=origin)
    for t in trials:
        phase = design.phase(t.key.cut)
        if phase >= Phase.SEALED:
            raise PermissionError("sealed and forward stages cannot enter calibration")
    # Enforce strict per-stage timing, feature cutoffs, and settled labels.
    by_phase: dict[Phase, list[Trial]] = {}
    for t in trials:
        by_phase.setdefault(design.phase(t.key.cut), []).append(t)
    for phase, group in by_phase.items():
        design.authorize(group, access, origin, phase, available)


def _build_slice_key(sample: CalibrationSample) -> str | None:
    if sample.market_group == "hhad" and sample.outcome_code == "d":
        return "hhad_draw"
    if sample.market_group in {"ttg", "crs"}:
        return "ttg_crs"
    if sample.market_group == "had":
        return "had"
    return None


def _rolling_folds(  # noqa: C901, PLR0915 - single forward-only fold audit loop
    ordered: Sequence[CalibrationSample],
    *,
    n_folds: int,
) -> tuple[list[FoldSummary], list[Observation], dict[str, Any]]:
    total = len(ordered)
    eff_folds = max(1, min(n_folds, max(1, total // 2)))
    chunk = max(1, total // (eff_folds + 1))
    folds: list[FoldSummary] = []
    oof_obs: list[Observation] = []
    m0_probs: list[float] = []
    m0_hits: list[bool] = []
    classic_all_p: list[float] = []
    over_all_p: list[float] = []
    all_hits: list[bool] = []
    slice_data: dict[str, tuple[list[float], list[float], list[bool]]] = {}

    for fold_idx in range(eff_folds):
        val_start_idx = chunk * (fold_idx + 1)
        val_end_idx = (
            total if fold_idx == eff_folds - 1 else min(total, val_start_idx + chunk)
        )
        if val_start_idx >= val_end_idx:
            break
        val_slice = ordered[val_start_idx:val_end_idx]
        val_start = val_slice[0].trial.key.cut
        val_end = val_slice[-1].trial.key.cut
        # Strict forward-only purge: only matches settled strictly before val_start.
        train_slice = [
            s
            for s in ordered[:val_start_idx]
            if s.trial.ready is not None and s.trial.ready < val_start
        ]
        if not train_slice:
            continue
        train_settled_max = max(
            s.trial.ready for s in train_slice if s.trial.ready is not None
        )
        # Optional M0 consensus fit strictly on earlier settled boards.
        m0_models: dict[market_panel.Segment, market_panel.Skill | None] = {}
        boards_by_seg: dict[
            market_panel.Segment, list[tuple[market_panel.MarketBoard, int, datetime]]
        ] = {}
        for ts in train_slice:
            if ts.market_board is not None and ts.trial.ready is not None:
                boards_by_seg.setdefault(ts.market_board.segment, []).append(
                    (ts.market_board, ts.outcome_class, ts.trial.ready)
                )
        for seg, hist in boards_by_seg.items():
            m0_models[seg] = market_panel.train(hist, before=val_start)

        fc: list[float] = []
        fo: list[float] = []
        fh: list[bool] = []
        for vs in val_slice:
            p_c = _clip_prob(vs.probability)
            p_o = _clip_prob(
                vs.overdispersed_probability
                if vs.overdispersed_probability is not None
                else vs.probability
            )
            fc.append(p_c)
            fo.append(p_o)
            fh.append(vs.hit)
            classic_all_p.append(p_c)
            over_all_p.append(p_o)
            all_hits.append(vs.hit)
            sk = _build_slice_key(vs)
            if sk is not None:
                bucket_lists = slice_data.setdefault(sk, ([], [], []))
                bucket_lists[0].append(p_c)
                bucket_lists[1].append(p_o)
                bucket_lists[2].append(vs.hit)
            if vs.market_board is not None:
                model_seg = m0_models.get(vs.market_board.segment)
                cons = market_panel.consensus(vs.market_board, model_seg)
                if cons is not None and vs.outcome_class in (0, 1, 2):
                    m0_probs.append(_clip_prob(cons.probs[vs.outcome_class]))
                    m0_hits.append(vs.hit)
            oof_obs.append(
                Observation(
                    trial=vs.trial,
                    fitted_until=train_settled_max,
                    group=vs.bucket,
                    policy=vs.policy,
                    model=vs.model,
                    probability=p_c,
                    hit=vs.hit,
                    delta=vs.delta_log,
                    micro_sigma=vs.micro_sigma,
                )
            )
        folds.append(
            FoldSummary(
                fold_index=fold_idx,
                train_settled_max=train_settled_max,
                val_start=val_start,
                val_end=val_end,
                n_train=len(train_slice),
                n_val=len(val_slice),
                classic_logloss=_binary_metrics(fc, fh).logloss,
                overdispersed_logloss=_binary_metrics(fo, fh).logloss,
            )
        )

    slices_out: dict[str, dict[str, dict[str, int | float]]] = {}
    for sk, (cp, op, hs) in sorted(slice_data.items()):
        slices_out[sk] = {
            "classic": _binary_metrics(cp, hs).to_dict(),
            "overdispersed": _binary_metrics(op, hs).to_dict(),
        }
    summary = {
        "classic": _binary_metrics(classic_all_p, all_hits),
        "overdispersed": _binary_metrics(over_all_p, all_hits),
        "m0": _binary_metrics(m0_probs, m0_hits) if m0_probs else None,
        "slices": slices_out,
    }
    return folds, oof_obs, summary


def run_oof_calibration_pipeline(  # noqa: PLR0913 - explicit pipeline contract
    samples: Sequence[CalibrationSample],
    *,
    design: Design,
    access: Access,
    origin: str,
    policy_version: str,
    touch_registration_id: str,
    available: datetime,
    expires: datetime,
    min_matches: int = 100,
    min_weeks: int = 30,
    n_folds: int = 3,
    validated: bool = False,
    version_prefix: str = "oof",
) -> PipelineResult:
    """
    Execute the 6-stage forward-only rolling OOF calibration pipeline.

    1. Research ledger & sealed-window hard block (before any fit).
    2. Forward-only rolling time folds (zero in-fold self-calibration leakage).
    3. M0 consensus training on strictly settled earlier folds.
    4. M1 classic vs overdispersed same-denominator ECE/LogLoss/Brier comparison.
    5. 5D bucket calibration & log-space covariance with bottom-up shrinkage.
    6. Immutable SHA-256 signed CalibrationArtifact emission.
    """
    _authorize_all_samples(
        samples,
        design=design,
        access=access,
        origin=origin,
        available=available,
    )
    if expires <= available:
        raise ValueError("artifact expires must exceed available")
    if any(
        s.model != MODEL
        or s.policy != policy_version
        or not (0.0 < s.probability < 1.0)
        or not all(math.isfinite(x) for x in s.delta_log)
        or isinstance(s.micro_sigma, bool)
        or not math.isfinite(s.micro_sigma)
        or s.micro_sigma < 0.0
        for s in samples
    ):
        raise ValueError("invalid calibration sample")

    ordered = sorted(samples, key=lambda s: (s.trial.key.cut, s.trial.key.sid))
    train_start = ordered[0].trial.key.cut.astimezone(UTC).isoformat()
    train_end = ordered[-1].trial.key.cut.astimezone(UTC).isoformat()

    folds, oof_obs, audit_raw = _rolling_folds(ordered, n_folds=n_folds)
    if not folds:
        raise ValueError("insufficient strictly-purged forward folds")

    # Fit 5D bucket cells strictly on genuinely out-of-fold observations whose
    # `fitted_until = train_settled_max < val_start <= cut`. Never fabricate
    # synthetic `fitted_until` timestamps for fold-0 training-only rows.
    deduped_obs: list[Observation] = []
    seen_keys: set[tuple[str, str, int | None, calibrated.Bucket]] = set()
    for obs in oof_obs:
        if not (obs.fitted_until < obs.trial.key.cut):
            continue
        obs_key = (
            obs.trial.key.sid,
            obs.trial.key.market,
            obs.trial.key.line,
            obs.group,
        )
        if obs_key in seen_keys:
            continue
        seen_keys.add(obs_key)
        deduped_obs.append(obs)

    provisional_version = f"{version_prefix}:{MODEL}:{train_start[:10]}"
    raw_cells, insufficient = fit_hierarchical_cells(
        deduped_obs,
        version=provisional_version,
        policy=policy_version,
        available=available,
        expires=expires,
        min_matches=min_matches,
        min_weeks=min_weeks,
        validated=validated,
    )

    comparison = OOFComparisonTable(
        classic=audit_raw["classic"],
        overdispersed=audit_raw["overdispersed"],
        m0=audit_raw["m0"],
        slices=audit_raw["slices"],
    )
    oof_audit: dict[str, Any] = {
        "folds": [f.to_dict() for f in folds],
        "comparison": comparison.to_dict(),
        "total_samples": len(ordered),
        "oof_samples": len(oof_obs),
        "fitted_buckets": len(raw_cells),
        "insufficient_buckets": len(insufficient),
    }

    # Build preliminary artifact for content hash, then stamp final version.
    prelim = CalibrationArtifact.build(
        model_version=MODEL,
        policy_version=policy_version,
        train_window_bounds=(train_start, train_end),
        touch_registration_id=touch_registration_id,
        available=available,
        expires=expires,
        cells=raw_cells,
        insufficient_buckets=insufficient,
        oof_audit=oof_audit,
        version_prefix=version_prefix,
    )
    final_version = prelim.artifact_version
    stamped_cells = {b: replace(c, version=final_version) for b, c in raw_cells.items()}
    artifact = CalibrationArtifact.build(
        model_version=MODEL,
        policy_version=policy_version,
        train_window_bounds=(train_start, train_end),
        touch_registration_id=touch_registration_id,
        available=available,
        expires=expires,
        cells=stamped_cells,
        insufficient_buckets=insufficient,
        oof_audit=oof_audit,
        version_prefix=version_prefix,
    )
    return PipelineResult(artifact=artifact, folds=tuple(folds), comparison=comparison)


def _parse_utc_iso(raw: object, *, label: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty ISO-8601 UTC timestamp")
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{label} must be timezone-aware")
    return dt.astimezone(UTC)


def _parse_calibration_sample(raw: Mapping[str, Any]) -> CalibrationSample:
    cut = _parse_utc_iso(raw["cut"], label="sample.cut")
    features_at = _parse_utc_iso(raw["features_at"], label="sample.features_at")
    ready_raw = raw.get("ready")
    ready = _parse_utc_iso(ready_raw, label="sample.ready") if ready_raw else None
    market_raw = str(raw["market"])
    if market_raw not in {"had", "hhad"}:
        raise ValueError(f"invalid sample market: {market_raw!r}")
    line_raw = raw.get("line")
    line = int(line_raw) if line_raw is not None else None
    grade_raw = str(raw.get("grade", "strict")).lower()
    grade = EvidenceGrade.STRICT if grade_raw == "strict" else EvidenceGrade.SOURCE
    key = Key(
        sid=str(raw["sid"]),
        version=str(raw.get("version", "v1")),
        cut=cut,
        market=market_raw,
        line=line,
        benchmark=str(raw["benchmark"]),
        quote=str(raw["quote"]),
        grade=grade,
    )
    delta_raw = raw["delta_log"]
    if not isinstance(delta_raw, list) or len(delta_raw) != 4:  # noqa: PLR2004
        raise ValueError("sample.delta_log must contain 4 finite floats")
    delta: Delta = (
        float(delta_raw[0]),
        float(delta_raw[1]),
        float(delta_raw[2]),
        float(delta_raw[3]),
    )
    over_raw = raw.get("overdispersed_probability")
    micro_sigma = _parse_sample_micro_sigma(raw)
    return CalibrationSample(
        trial=Trial(key=key, features_at=features_at, ready=ready),
        bucket=Bucket.from_dict(raw["bucket"]),
        policy=str(raw["policy"]),
        model=str(raw.get("model", MODEL)),
        probability=float(raw["probability"]),
        hit=bool(raw["hit"]),
        outcome_code=str(raw["outcome_code"]),
        outcome_class=int(raw["outcome_class"]),
        odds=float(raw["odds"]),
        line=line,
        market_group=str(raw["market_group"]),
        delta_log=delta,
        overdispersed_probability=float(over_raw) if over_raw is not None else None,
        micro_sigma=micro_sigma,
    )


def _parse_nonneg_float(raw_val: object, *, label: str) -> float:
    if isinstance(raw_val, bool) or not isinstance(raw_val, int | float):
        raise ValueError(f"{label} must be a finite non-negative number")
    val = float(raw_val)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{label} must be a finite non-negative number")
    return val


def _parse_sample_micro_sigma(raw: Mapping[str, Any]) -> float:
    micro_raw = raw.get("micro_sigma")
    if micro_raw is not None:
        return _parse_nonneg_float(micro_raw, label="sample.micro_sigma")
    disp_raw = raw.get("cross_book_dispersion")
    rmse_raw = raw.get("fit_rmse")
    if disp_raw is None and rmse_raw is None:
        return 0.0
    disp = (
        _parse_nonneg_float(disp_raw, label="sample.cross_book_dispersion")
        if disp_raw is not None
        else 0.0
    )
    rmse = (
        _parse_nonneg_float(rmse_raw, label="sample.fit_rmse")
        if rmse_raw is not None
        else 0.0
    )
    return math.hypot(disp, rmse)


def _resolve_design_and_sealed_start(
    payload: Mapping[str, Any],
    *,
    sealed_start_override: str | None,
    samples: Sequence[CalibrationSample],
) -> tuple[Design, datetime]:
    edges_raw = payload.get("design_edges")
    if sealed_start_override is not None:
        sealed_start = _parse_utc_iso(sealed_start_override, label="sealed_start")
    elif "sealed_start" in payload and payload["sealed_start"] is not None:
        sealed_start = _parse_utc_iso(payload["sealed_start"], label="sealed_start")
    elif isinstance(edges_raw, list) and len(edges_raw) == 7:  # noqa: PLR2004
        sealed_start = _parse_utc_iso(edges_raw[4], label="design_edges[4]")
    else:
        sealed_start = DEFAULT_G3_SEALED_START

    if isinstance(edges_raw, list) and len(edges_raw) == 7:  # noqa: PLR2004
        edges = tuple(
            _parse_utc_iso(e, label=f"design_edges[{i}]")
            for i, e in enumerate(edges_raw)
        )
        design = Design(edges)
    else:
        earliest = min(s.trial.key.cut for s in samples) - timedelta(days=1)
        span = max(timedelta(days=4), sealed_start - earliest)
        step = span / 4
        design = Design(
            (
                earliest,
                earliest + step,
                earliest + step * 2,
                earliest + step * 3,
                sealed_start,
                sealed_start + timedelta(days=30),
                sealed_start + timedelta(days=60),
            )
        )
    return design, sealed_start


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True),
        encoding="utf-8",
    )
    tmp.replace(path)


def refresh_calibration_from_json(  # noqa: PLR0913 - explicit CLI contract
    *,
    samples_path: Path,
    output_path: Path,
    touch_id: str,
    train_until: str,
    policy_version: str = "strict_change_5m",
    valid_days: int = 60,
    sealed_start: str | None = None,
    report_output: Path | None = None,
    min_matches: int = 1,
    min_weeks: int = 1,
    n_folds: int = 3,
    validated: bool = False,
) -> dict[str, Any]:
    """
    Controlled dev-set rolling OOF calibration refresh (never edits live config).

    Hard-validates non-empty ``touch_id``, ``train_until < sealed_start``, and
    zero sealed/forward/reserved/contaminated samples BEFORE fitting.
    """
    if not touch_id or not touch_id.strip():
        raise ValueError("touch_registration_id (--touch-id) must be non-empty")
    if valid_days <= 0:
        raise ValueError("valid_days must be positive")
    train_until_dt = _parse_utc_iso(train_until, label="train_until")

    payload = json.loads(samples_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("samples JSON must be an object")
    raw_samples = payload.get("samples")
    if not isinstance(raw_samples, list) or not raw_samples:
        raise ValueError("samples JSON must include a non-empty 'samples' list")
    samples = [_parse_calibration_sample(item) for item in raw_samples]

    design, sealed_start_dt = _resolve_design_and_sealed_start(
        payload,
        sealed_start_override=sealed_start,
        samples=samples,
    )
    if train_until_dt >= sealed_start_dt:
        raise PermissionError(
            f"train_until ({train_until_dt.isoformat()}) must be strictly before "
            f"sealed_start ({sealed_start_dt.isoformat()})"
        )
    for sample in samples:
        if sample.trial.key.cut >= sealed_start_dt:
            raise PermissionError(
                f"sample {sample.trial.key.sid} cut "
                f"{sample.trial.key.cut.isoformat()} crosses sealed_start "
                f"{sealed_start_dt.isoformat()}"
            )
        if sample.trial.key.cut > train_until_dt:
            raise PermissionError(
                f"sample {sample.trial.key.sid} cut "
                f"{sample.trial.key.cut.isoformat()} exceeds train_until "
                f"{train_until_dt.isoformat()}"
            )

    origin = str(payload.get("origin") or "calibration-refresh-dev")
    touched = frozenset(f"sid:{s}" for s in payload.get("touched_sids", ()))
    reserved = frozenset(f"sid:{s}" for s in payload.get("reserved_sids", ()))
    contaminated = frozenset(f"sid:{s}" for s in payload.get("contaminated_sids", ()))
    access = Access(
        touched=touched | contaminated,
        reserved=reserved | contaminated,
        attempts={},
        origins=frozenset({origin}),
    )

    latest_ready = max(
        (s.trial.ready for s in samples if s.trial.ready is not None),
        default=train_until_dt,
    )
    available = max(train_until_dt, latest_ready) + timedelta(seconds=1)
    expires = available + timedelta(days=valid_days)

    result = run_oof_calibration_pipeline(
        samples,
        design=design,
        access=access,
        origin=origin,
        policy_version=policy_version,
        touch_registration_id=touch_id.strip(),
        available=available,
        expires=expires,
        min_matches=min_matches,
        min_weeks=min_weeks,
        n_folds=n_folds,
        validated=validated,
    )
    sha256 = calibrated.write_calibration_artifact(output_path, result.artifact)
    report: dict[str, Any] = {
        "artifact_path": str(output_path),
        "artifact_version": result.artifact.artifact_version,
        "sha256": sha256,
        "model_version": result.artifact.model_version,
        "policy_version": result.artifact.policy_version,
        "touch_registration_id": result.artifact.touch_registration_id,
        "train_window_bounds": list(result.artifact.train_window_bounds),
        "sealed_start": sealed_start_dt.isoformat(),
        "available": result.artifact.available.isoformat(),
        "expires": result.artifact.expires.isoformat(),
        "folds": [f.to_dict() for f in result.folds],
        "comparison": result.comparison.to_dict(),
    }
    if report_output is not None:
        _write_json_atomic(report_output, report)
        report["report_path"] = str(report_output)
    return report
