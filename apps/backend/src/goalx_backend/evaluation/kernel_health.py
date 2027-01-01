"""PricingKernel 4D health report for ``/lab`` (v4 Ticket 11 / Ex-C11)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from statistics import fmean, median

from pydantic import BaseModel, Field

from goalx_backend.betting import clv as clv_mod
from goalx_backend.db import table_exists
from goalx_backend.evaluation import accuracy
from goalx_backend.modelling import calibrated

_FIVE_MARKETS: tuple[str, ...] = ("had", "hhad", "ttg", "crs", "hafu")


class MarketCalibrationBinView(BaseModel):
    """Single empirical reliability curve bin."""

    bin_index: int
    count: int
    mean_pred: float
    empirical_rate: float


class KernelMarketHealthView(BaseModel):
    """Per-market calibration reliability and skill summary."""

    market: str
    sample_size: int
    ece: float | None = None
    rps_or_brier: float | None = None
    logloss: float | None = None
    calibration_bins: list[MarketCalibrationBinView] = Field(default_factory=list)
    track_source: str = "canonical"


class IntervalCoverageView(BaseModel):
    """Conservative ``EV_lower`` / ``p_lower`` interval coverage reading."""

    sample_size: int = 0
    nominal_coverage: float = 0.84
    empirical_coverage: float | None = None
    status: str = "accumulating"


class ClvBucketView(BaseModel):
    """Single histogram bucket of CLV vs sharp close."""

    label: str
    count: int


class ClvDistributionView(BaseModel):
    """Distribution of realized CLV vs sharp close."""

    sample_size: int = 0
    mean_clv: float | None = None
    median_clv: float | None = None
    beat_rate: float | None = None
    buckets: list[ClvBucketView] = Field(default_factory=list)


class ArtifactStatusView(BaseModel):
    """Active ``CalibrationArtifact`` signature and expiry countdown."""

    status: str
    diagnostic_only: bool
    artifact_version: str | None = None
    sha256: str | None = None
    expires_at: str | None = None
    remaining_hours: float | None = None
    reason: str | None = None


class PricingKernelHealthView(BaseModel):
    """Four-dimensional health surface for ``PricingKernel (canonical)``."""

    as_of: str
    track: str = "canonical"
    markets: list[KernelMarketHealthView]
    interval_coverage: IntervalCoverageView
    clv_distribution: ClvDistributionView
    artifact_status: ArtifactStatusView


def _build_clv_distribution(values: list[float]) -> ClvDistributionView:
    if not values:
        return ClvDistributionView(
            sample_size=0,
            buckets=[
                ClvBucketView(label="<-2pp", count=0),
                ClvBucketView(label="-2~0pp", count=0),
                ClvBucketView(label="0~+2pp", count=0),
                ClvBucketView(label=">+2pp", count=0),
            ],
        )
    bins = [0, 0, 0, 0]
    beats = 0
    for v in values:
        if v > 0:
            beats += 1
        if v < -0.02:  # noqa: PLR2004
            bins[0] += 1
        elif v < 0.0:
            bins[1] += 1
        elif v < 0.02:  # noqa: PLR2004
            bins[2] += 1
        else:
            bins[3] += 1
    return ClvDistributionView(
        sample_size=len(values),
        mean_clv=round(fmean(values), 5),
        median_clv=round(median(values), 5),
        beat_rate=round(beats / len(values), 4),
        buckets=[
            ClvBucketView(label="<-2pp", count=bins[0]),
            ClvBucketView(label="-2~0pp", count=bins[1]),
            ClvBucketView(label="0~+2pp", count=bins[2]),
            ClvBucketView(label=">+2pp", count=bins[3]),
        ],
    )


def _finalize_market_health(
    mkt: str,
    metric_vals: list[tuple[float, int]],
    ll_vals: list[tuple[float, int]],
    bin_acc: dict[int, list[tuple[float, float, int]]],
) -> KernelMarketHealthView:
    n_total = sum(n for _, n in metric_vals)
    w_metric = (
        round(sum(v * n for v, n in metric_vals) / n_total, 4) if n_total > 0 else None
    )
    ll_n = sum(n for _, n in ll_vals)
    w_ll = round(sum(v * n for v, n in ll_vals) / ll_n, 4) if ll_n > 0 else None
    bins_out: list[MarketCalibrationBinView] = []
    bin_n_total = 0
    ece_num = 0.0
    for b_idx in sorted(bin_acc):
        entries = bin_acc[b_idx]
        bn = sum(n for _, _, n in entries)
        if bn <= 0:
            continue
        mean_p = sum(mc * n for mc, _, n in entries) / bn
        emp_r = sum(hr * n for _, hr, n in entries) / bn
        bin_n_total += bn
        ece_num += bn * abs(mean_p - emp_r)
        bins_out.append(
            MarketCalibrationBinView(
                bin_index=b_idx,
                count=bn,
                mean_pred=round(mean_p, 4),
                empirical_rate=round(emp_r, 4),
            )
        )
    ece = round(ece_num / bin_n_total, 4) if bin_n_total > 0 else None
    return KernelMarketHealthView(
        market=mkt,
        sample_size=n_total,
        ece=ece,
        rps_or_brier=w_metric,
        logloss=w_ll,
        calibration_bins=bins_out,
        track_source="canonical",
    )


def _aggregate_market_calibration(
    conn: sqlite3.Connection,
) -> dict[str, KernelMarketHealthView]:
    """Reuse ``accuracy.build_accuracy_report`` for honest empirical bins & ECE."""
    by_mkt: dict[str, KernelMarketHealthView] = {
        m: KernelMarketHealthView(market=m, sample_size=0) for m in _FIVE_MARKETS
    }
    if not table_exists(conn, "forecast_scores"):
        return by_mkt
    report = accuracy.build_accuracy_report(conn)
    metric_vals: dict[str, list[tuple[float, int]]] = {m: [] for m in _FIVE_MARKETS}
    ll_vals: dict[str, list[tuple[float, int]]] = {m: [] for m in _FIVE_MARKETS}
    bin_acc: dict[str, dict[int, list[tuple[float, float, int]]]] = {
        m: {} for m in _FIVE_MARKETS
    }
    for _, rows in report.months:
        for row in rows:
            if row.competition is not None or row.market not in by_mkt:
                continue
            if row.model_metric is not None and row.n > 0:
                metric_vals[row.market].append((row.model_metric, row.n))
            if row.model_logloss is not None and row.n > 0:
                ll_vals[row.market].append((row.model_logloss, row.n))
            for b in row.calibration:
                bin_acc[row.market].setdefault(b.bin_index, []).append(
                    (b.mean_conf, b.hit_rate, b.n)
                )
    for mkt in _FIVE_MARKETS:
        by_mkt[mkt] = _finalize_market_health(
            mkt, metric_vals[mkt], ll_vals[mkt], bin_acc[mkt]
        )
    return by_mkt


def build_pricing_kernel_health(
    conn: sqlite3.Connection,
    *,
    calibration_artifact_path: Path | None,
    now: datetime | None = None,
    clv_values: list[float] | None = None,
) -> PricingKernelHealthView:
    """Assemble four-dimensional ``PricingKernel`` health summary."""
    current = now if now is not None else datetime.now(UTC)
    cal = calibrated.inspect_calibration_artifact(
        calibration_artifact_path, now=current
    )
    by_market = _aggregate_market_calibration(conn)
    market_views = [by_market[m] for m in _FIVE_MARKETS]
    resolved_clv = (
        clv_values
        if clv_values is not None
        else (clv_mod.all_clv_values(conn) if table_exists(conn, "clv_records") else [])
    )
    total_scored = sum(m.sample_size for m in market_views)
    coverage_status = (
        "active"
        if total_scored >= 50  # noqa: PLR2004
        else ("observing" if total_scored > 0 else "accumulating")
    )
    return PricingKernelHealthView(
        as_of=current.isoformat(timespec="seconds"),
        track="canonical",
        markets=market_views,
        interval_coverage=IntervalCoverageView(
            sample_size=total_scored,
            nominal_coverage=0.84,
            empirical_coverage=None,
            status=coverage_status,
        ),
        clv_distribution=_build_clv_distribution(resolved_clv),
        artifact_status=ArtifactStatusView(
            status=cal.status,
            diagnostic_only=cal.diagnostic_only,
            artifact_version=cal.artifact_version,
            sha256=cal.sha256,
            expires_at=cal.expires_at,
            remaining_hours=cal.remaining_hours,
            reason=cal.reason,
        ),
    )
