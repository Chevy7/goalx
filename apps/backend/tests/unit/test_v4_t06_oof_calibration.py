"""Ticket 06 (Ex-V4-5): M0/M1 rolling OOF calibration, shrinkage, and retirement."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from goalx_backend.config import Settings
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    BookLineQuote,
    MarketQuotesBundle,
    solve_pricing_kernel,
)

T0 = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


def _solve_kernel_with_total(lam_target_total: float, *, at: datetime = T0):
    line_ou = round(lam_target_total * 2.0) / 2.0
    # Balanced symmetric fixture around lam_target_total / 2 each side
    over_odds = 1.92 if lam_target_total >= line_ou else 2.05
    under_odds = 1.98 if lam_target_total >= line_ou else 1.85
    bundle = MarketQuotesBundle(
        fixture_key=f"sym-{lam_target_total}",
        decision_clock=at,
        salestop_utc=at + timedelta(hours=2),
        competition_tier="tier1",
        kickoff_utc=at + timedelta(hours=6),
        quotes_1x2=(
            Book1X2Quote("srct:1x2:177", 2.45, 3.40, 2.45, at - timedelta(minutes=2)),
            Book1X2Quote("srct:1x2:545", 2.46, 3.38, 2.46, at - timedelta(minutes=2)),
        ),
        quotes_ah=(
            BookLineQuote("srct:ah:47", 0.0, 1.95, 1.95, at - timedelta(minutes=2)),
        ),
        quotes_ou=(
            BookLineQuote(
                "srct:ou:47", line_ou, over_odds, under_odds, at - timedelta(minutes=2)
            ),
        ),
    )
    return solve_pricing_kernel(bundle)


def test_calibrated_estimate_perturbs_intensities_in_log_space() -> None:
    """Identical log-intensity shock scales low & high scoring fixtures identically."""
    low = _solve_kernel_with_total(1.60)
    high = _solve_kernel_with_total(3.60)
    delta_eta = 0.10

    def _sigma_from_single_home_shock(kernel):
        bucket = calibrated.Bucket.of("had", 2.45, "tier1", 6.0, kernel.market_dims)
        cell = calibrated.Cell(
            version="test-log-v1",
            model=calibrated.MODEL,
            policy="strict",
            bucket=bucket,
            available=T0 - timedelta(days=1),
            expires=T0 + timedelta(days=1),
            floor=0.0,
            shocks=((delta_eta, 0.0, 0.0, 0.0),),
            validated=True,
        )
        p = calibrated.projection(kernel.matrix, kernel.alpha_ht, "had", None)["h"]
        est = calibrated.estimate(kernel, cell, "h", None, p)
        assert est is not None
        # Independent ground truth using multiplicative exp(±delta_eta)
        from goalx_backend.modelling.score_matrix import ScoreMatrix

        p_plus = ScoreMatrix.from_lambdas(
            kernel.lam_home * math.exp(delta_eta), kernel.lam_away, rho=kernel.rho
        ).had()["h"]
        p_minus = ScoreMatrix.from_lambdas(
            kernel.lam_home * math.exp(-delta_eta), kernel.lam_away, rho=kernel.rho
        ).had()["h"]
        expected_sigma = abs(p_plus - p_minus) / 2.0
        assert est.sigma == pytest.approx(expected_sigma, rel=1e-9, abs=1e-9)
        # Ensure it strictly differs from linear additive perturbation
        lin_plus = ScoreMatrix.from_lambdas(
            kernel.lam_home + delta_eta, kernel.lam_away, rho=kernel.rho
        ).had()["h"]
        lin_minus = ScoreMatrix.from_lambdas(
            kernel.lam_home - delta_eta, kernel.lam_away, rho=kernel.rho
        ).had()["h"]
        assert abs(est.sigma - abs(lin_plus - lin_minus) / 2.0) > 1e-4
        return est

    _sigma_from_single_home_shock(low)
    _sigma_from_single_home_shock(high)

    # Extreme shock still fails closed cleanly (returns None, no overflow).
    bucket = calibrated.Bucket.of("had", 2.45, "tier1", 6.0, low.market_dims)
    extreme = calibrated.Cell(
        version="test-log-v1",
        model=calibrated.MODEL,
        policy="strict",
        bucket=bucket,
        available=T0 - timedelta(days=1),
        expires=T0 + timedelta(days=1),
        floor=0.0,
        shocks=((12.0, 0.0, 0.0, 0.0),),
        validated=True,
    )
    assert calibrated.estimate(low, extreme, "h", None, 0.3) is None


def test_bucket_parent_hierarchy_coarsens_bottom_up() -> None:
    leaf = calibrated.Bucket.of("had", 2.2, "tier1", 1.5, ("ah", "ou"))
    parents = calibrated.parent_buckets(leaf)
    assert len(parents) == 4
    assert parents[0] == calibrated.Bucket("had", leaf.price_band, "tier1", 0, ())
    assert parents[1] == calibrated.Bucket(
        "had", leaf.price_band, "tier1", calibrated.WILDCARD_HORIZON, ()
    )
    assert parents[2] == calibrated.Bucket(
        "had",
        leaf.price_band,
        calibrated.WILDCARD_TIER,
        calibrated.WILDCARD_HORIZON,
        (),
    )
    assert parents[3] == calibrated.Bucket(
        "had",
        calibrated.WILDCARD_BAND,
        calibrated.WILDCARD_TIER,
        calibrated.WILDCARD_HORIZON,
        (),
    )


def _sample_artifact(
    *,
    model: str = calibrated.MODEL,
    policy: str = "strict_change_5m",
    version: str = "m1-oof-20260501",
    validated: bool = True,
) -> calibrated.CalibrationArtifact:
    b = calibrated.Bucket.of("had", 2.2, "tier1", 1.5, ("ah", "ou"))
    cell = calibrated.Cell(
        version=version,
        model=model,
        policy=policy,
        bucket=b,
        available=T0 - timedelta(days=10),
        expires=T0 + timedelta(days=30),
        floor=0.012,
        shocks=((0.02, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0)),
        validated=validated,
        shrinkage_level=0,
        source_bucket=b,
        support_matches=140,
        support_weeks=34,
    )
    return calibrated.CalibrationArtifact.build(
        model_version=model,
        policy_version=policy,
        train_window_bounds=(
            (T0 - timedelta(days=180)).isoformat(),
            (T0 - timedelta(days=10)).isoformat(),
        ),
        touch_registration_id="touch-dev-001",
        available=T0 - timedelta(days=10),
        expires=T0 + timedelta(days=30),
        cells={b: cell},
        insufficient_buckets=frozenset(),
        oof_audit={"m1_classic": {"logloss": 1.02}},
        version_prefix="m1-oof",
    )


def test_calibration_artifact_roundtrip_and_fail_closed_loader(tmp_path: Path) -> None:
    # Default Settings remains fail-closed (None).
    assert Settings().calibration_artifact_path is None

    missing = calibrated.load_calibration_artifact(tmp_path / "nope.json")
    assert missing.status == "missing"
    assert missing.artifact is None
    assert missing.reason == "calibration_missing"

    none_loaded = calibrated.load_calibration_artifact(None)
    assert none_loaded.status == "missing"
    assert none_loaded.reason == "calibration_missing"

    art = _sample_artifact()
    path = tmp_path / "cal.json"
    digest = calibrated.write_calibration_artifact(path, art)
    assert digest == art.sha256

    loaded = calibrated.load_calibration_artifact(
        path, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert loaded.status == "ok"
    assert loaded.artifact is not None
    assert loaded.artifact.sha256 == digest
    assert loaded.artifact.artifact_version == art.artifact_version
    assert loaded.artifact.touch_registration_id == "touch-dev-001"
    assert loaded.reason is None

    # Corrupt SHA-256 -> version mismatch
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["oof_audit"]["m1_classic"]["logloss"] = 0.01
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps(raw), encoding="utf-8")
    bad_hash = calibrated.load_calibration_artifact(
        tampered, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert bad_hash.status == "version_mismatch"
    assert bad_hash.reason == "calibration_version_mismatch"

    # Model version mismatch -> version mismatch
    bad_model = calibrated.load_calibration_artifact(
        path, expected_model="other-model-v9", expected_policy="strict_change_5m"
    )
    assert bad_model.status == "version_mismatch"
    assert bad_model.reason == "calibration_version_mismatch"

    # Policy version mismatch -> version mismatch
    bad_policy = calibrated.load_calibration_artifact(
        path, expected_model=calibrated.MODEL, expected_policy="relaxed_v0"
    )
    assert bad_policy.status == "version_mismatch"
    assert bad_policy.reason == "calibration_version_mismatch"

    # Invalid JSON -> version mismatch
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    bad_json = calibrated.load_calibration_artifact(corrupt)
    assert bad_json.status == "version_mismatch"
    assert bad_json.reason == "calibration_version_mismatch"

    # Watermark tag changes immediately on artifact promotion / replacement
    tag_none = calibrated.active_calibration_version_tag(None)
    tag_ok = calibrated.active_calibration_version_tag(
        path, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert tag_none == "none"
    assert art.sha256[:12] in tag_ok
    assert tag_ok != tag_none

    art2 = replace(art, touch_registration_id="touch-dev-002")
    art2 = calibrated.CalibrationArtifact.build(
        model_version=art2.model_version,
        policy_version=art2.policy_version,
        train_window_bounds=art2.train_window_bounds,
        touch_registration_id=art2.touch_registration_id,
        available=art2.available,
        expires=art2.expires,
        cells=art2.cells,
        insufficient_buckets=art2.insufficient_buckets,
        oof_audit=art2.oof_audit,
        version_prefix="m1-oof",
    )
    path2 = tmp_path / "cal2.json"
    calibrated.write_calibration_artifact(path2, art2)
    tag_ok2 = calibrated.active_calibration_version_tag(
        path2, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert tag_ok2 != tag_ok


def _make_design_and_access(
    sids: list[str],
    *,
    reserved: frozenset[str] = frozenset(),
    extra_touched: frozenset[str] = frozenset(),
    origin: str = "manifest-dev-v1",
):
    from goalx_backend.data.research_ledger import Access
    from goalx_backend.evaluation.challenge import Design

    base = datetime(2025, 1, 1, tzinfo=UTC)
    design = Design(
        (
            base,  # TRAIN start
            base + timedelta(days=30),  # INNER start
            base + timedelta(days=60),  # CALIBRATION start
            base + timedelta(days=360),  # DEVELOPMENT start
            base + timedelta(days=450),  # SEALED start
            base + timedelta(days=540),  # FORWARD start
            base + timedelta(days=630),  # FORWARD end
        )
    )
    touched = frozenset(f"sid:{s}" for s in sids) | extra_touched
    access = Access(touched, reserved, {}, frozenset({origin}))
    return base, design, access


def _make_oof_samples(
    base: datetime,
    *,
    n_main: int = 120,
    n_sparse: int = 8,
    n_top_sparse: int = 6,
    policy: str = "strict_change_5m",
):
    import numpy as np

    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.evaluation.challenge import Key, Trial
    from goalx_backend.evaluation.oof_calibration import CalibrationSample
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    rng = np.random.default_rng(20261230)
    cal_start = base + timedelta(days=61)
    samples: list[CalibrationSample] = []
    sids: list[str] = []

    def _build_one(
        idx: int,
        market: str,
        odds: float,
        tier: str,
        hours: float,
        dims: tuple[str, ...],
        line: int | None,
        lam_h: float,
        lam_a: float,
        kappa: float,
        *,
        outcome_code: str,
        offset_days: int,
    ) -> CalibrationSample:
        sid = f"m-{market}-{idx}"
        sids.append(sid)
        cut = cal_start + timedelta(days=offset_days)
        ready = cut + timedelta(hours=3)
        classic = ScoreMatrix.from_lambdas(lam_h, lam_a, rho=-0.04)
        over = ScoreMatrix.from_overdispersed(
            lam_h, lam_a, rho=-0.04, overdispersion=kappa, gamma_diag=0.05
        )
        p_true = calibrated.projection(over, 0.45, market, line)[outcome_code]
        p_true = min(0.95, max(0.05, p_true))
        hit = bool(rng.random() < p_true)
        p_cls = calibrated.projection(classic, 0.45, market, line)[outcome_code]
        p_cls = min(0.98, max(0.02, p_cls))
        # Determine 3-way outcome class for 1X2/HHAD
        had_probs = over.had()
        draw_roll = float(rng.random())
        if draw_roll < had_probs["h"]:
            outcome_cls = 0
        elif draw_roll < had_probs["h"] + had_probs["d"]:
            outcome_cls = 1
        else:
            outcome_cls = 2
        if market in {"had", "hhad"}:
            hit = (
                (outcome_code == "h" and outcome_cls == 0)
                or (outcome_code == "d" and outcome_cls == 1)
                or (outcome_code == "a" and outcome_cls == 2)
            )
        bucket = calibrated.Bucket.of(market, odds, tier, hours, dims)
        key = Key(
            sid,
            "oof-v1",
            cut,
            "hhad" if market == "hhad" else "had",
            -1 if market == "hhad" else None,
            "shin",
            "q-1",
            EvidenceGrade.STRICT,
        )
        trial = Trial(key, cut - timedelta(minutes=1), ready)
        return CalibrationSample(
            trial=trial,
            bucket=bucket,
            policy=policy,
            model=calibrated.MODEL,
            probability=p_cls,
            overdispersed_probability=min(0.98, max(0.02, p_true)),
            hit=hit,
            outcome_code=outcome_code,
            outcome_class=outcome_cls,
            odds=odds,
            line=line,
            market_group=market,
            delta_log=(
                float(rng.normal(0.0, 0.03)),
                float(rng.normal(0.0, 0.03)),
                float(rng.normal(0.0, 0.005)),
                float(rng.normal(0.0, 0.01)),
            ),
            classic_triple=(
                classic.had()["h"],
                classic.had()["d"],
                classic.had()["a"],
            ),
            overdispersed_triple=(
                over.had()["h"],
                over.had()["d"],
                over.had()["a"],
            ),
        )

    # Dense parent bucket: HAD tier1 odds~2.2 horizon<2h full dims ("ah","ou")
    for i in range(n_main):
        samples.append(
            _build_one(
                i,
                "had",
                2.20,
                "tier1",
                1.5,
                ("ah", "ou"),
                None,
                1.45,
                1.10,
                0.08,
                outcome_code="h",
                offset_days=int(i * 1.7),
            )
        )
    # Sparse 8-match child bucket: same market/band/tier/horizon but missing "ou"
    for j in range(n_sparse):
        samples.append(
            _build_one(
                1000 + j,
                "had",
                2.20,
                "tier1",
                1.5,
                ("ah",),
                None,
                1.40,
                1.15,
                0.08,
                outcome_code="h",
                offset_days=40 + j * 15,
            )
        )
    # HHAD(-1) draw slice for same-denominator comparison
    for j in range(24):
        samples.append(
            _build_one(
                2000 + j,
                "hhad",
                3.40,
                "tier1",
                1.5,
                ("ah", "ou"),
                -1,
                1.65,
                1.05,
                0.10,
                outcome_code="d",
                offset_days=20 + j * 9,
            )
        )
    # Unsupported top market bucket (ttg with only 6 matches)
    for k in range(n_top_sparse):
        samples.append(
            _build_one(
                3000 + k,
                "ttg",
                3.80,
                "tier2",
                5.0,
                ("ou",),
                None,
                1.30,
                1.20,
                0.10,
                outcome_code="2",
                offset_days=50 + k * 20,
            )
        )
    return sids, samples


def test_oof_pipeline_blocks_sealed_reserved_contaminated_and_unknown() -> None:
    from goalx_backend.evaluation.oof_calibration import run_oof_calibration_pipeline

    base = datetime(2025, 1, 1, tzinfo=UTC)
    sids, samples = _make_oof_samples(base, n_main=40, n_sparse=4, n_top_sparse=2)
    _, design, access = _make_design_and_access(sids)

    # 1. Reserved SID -> immediate PermissionError
    _, design_r, access_r = _make_design_and_access(
        sids, reserved=frozenset({f"sid:{sids[0]}"})
    )
    with pytest.raises(PermissionError):
        run_oof_calibration_pipeline(
            samples,
            design=design_r,
            access=access_r,
            origin="manifest-dev-v1",
            policy_version="strict_change_5m",
            touch_registration_id="touch-r",
            available=base + timedelta(days=360),
            expires=base + timedelta(days=440),
            min_matches=20,
            min_weeks=5,
        )

    # 2. Unknown SID -> immediate PermissionError
    _, design_u, access_u = _make_design_and_access(sids[1:])
    with pytest.raises(PermissionError):
        run_oof_calibration_pipeline(
            samples,
            design=design_u,
            access=access_u,
            origin="manifest-dev-v1",
            policy_version="strict_change_5m",
            touch_registration_id="touch-u",
            available=base + timedelta(days=360),
            expires=base + timedelta(days=440),
            min_matches=20,
            min_weeks=5,
        )

    # 3. Sample inside Phase.SEALED -> immediate PermissionError
    sealed_cut = base + timedelta(days=460)
    sealed_sample = replace(
        samples[0],
        trial=replace(
            samples[0].trial,
            key=replace(samples[0].trial.key, cut=sealed_cut),
            features_at=sealed_cut - timedelta(minutes=1),
            ready=sealed_cut + timedelta(hours=3),
        ),
    )
    with pytest.raises(PermissionError):
        run_oof_calibration_pipeline(
            [*samples, sealed_sample],
            design=design,
            access=access,
            origin="manifest-dev-v1",
            policy_version="strict_change_5m",
            touch_registration_id="touch-sealed",
            available=base + timedelta(days=360),
            expires=base + timedelta(days=440),
            min_matches=20,
            min_weeks=5,
        )

    # 4. Future feature leakage -> immediate PermissionError
    future_feat = replace(
        samples[0],
        trial=replace(
            samples[0].trial,
            features_at=samples[0].trial.key.cut + timedelta(seconds=1),
        ),
    )
    with pytest.raises(PermissionError):
        run_oof_calibration_pipeline(
            [future_feat, *samples[1:]],
            design=design,
            access=access,
            origin="manifest-dev-v1",
            policy_version="strict_change_5m",
            touch_registration_id="touch-leak",
            available=base + timedelta(days=360),
            expires=base + timedelta(days=440),
            min_matches=20,
            min_weeks=5,
        )


def test_oof_pipeline_shrinkage_audit_and_artifact_signing(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    from goalx_backend.evaluation.oof_calibration import run_oof_calibration_pipeline

    base = datetime(2025, 1, 1, tzinfo=UTC)
    sids, samples = _make_oof_samples(base, n_main=160, n_sparse=8, n_top_sparse=6)
    _, design, access = _make_design_and_access(sids)
    available = base + timedelta(days=360)
    expires = base + timedelta(days=440)

    res = run_oof_calibration_pipeline(
        samples,
        design=design,
        access=access,
        origin="manifest-dev-v1",
        policy_version="strict_change_5m",
        touch_registration_id="touch-dev-oof-1",
        available=available,
        expires=expires,
        min_matches=100,
        min_weeks=20,
        n_folds=3,
        validated=True,
    )

    # Rolling forward-only folds: every training row settled before val fold start
    assert len(res.folds) >= 2
    for fold in res.folds:
        assert fold.n_train > 0
        assert fold.n_val > 0
        assert fold.train_settled_max < fold.val_start

    art = res.artifact
    assert art.touch_registration_id == "touch-dev-oof-1"
    assert art.model_version == calibrated.MODEL
    assert art.policy_version == "strict_change_5m"

    # Dense 5D bucket resolves at shrinkage_level == 0
    dense_bucket = calibrated.Bucket.of("had", 2.20, "tier1", 1.5, ("ah", "ou"))
    resolved_dense, err_dense = art.resolve(
        dense_bucket, "strict_change_5m", available + timedelta(days=5)
    )
    assert err_dense is None
    assert resolved_dense is not None
    assert resolved_dense.shrinkage_level == 0
    assert resolved_dense.cell.support_matches >= 100

    # Sparse 8-match child shrinks bottom-up to qualified parent (level >= 1)
    sparse_bucket = calibrated.Bucket.of("had", 2.20, "tier1", 1.5, ("ah",))
    resolved_sparse, err_sparse = art.resolve(
        sparse_bucket, "strict_change_5m", available + timedelta(days=5)
    )
    assert err_sparse is None
    assert resolved_sparse is not None
    assert resolved_sparse.shrinkage_level >= 1
    assert resolved_sparse.cell.source_bucket is not None
    assert resolved_sparse.cell.source_bucket != sparse_bucket
    assert resolved_sparse.cell.support_matches >= 100

    # Top unsupported market bucket fails closed as insufficient_calibration_support
    ttg_bucket = calibrated.Bucket.of("ttg", 3.80, "tier2", 5.0, ("ou",))
    resolved_ttg, err_ttg = art.resolve(
        ttg_bucket, "strict_change_5m", available + timedelta(days=5)
    )
    assert resolved_ttg is None
    assert err_ttg == "insufficient_calibration_support"

    # Same-denominator classic vs overdispersed audit (incl. hhad_draw & ttg_crs)
    comp = res.comparison
    assert comp.classic.n == comp.overdispersed.n > 0
    assert math.isfinite(comp.classic.logloss)
    assert math.isfinite(comp.overdispersed.logloss)
    assert math.isfinite(comp.classic.brier)
    assert math.isfinite(comp.classic.ece)
    assert "hhad_draw" in comp.slices
    assert "ttg_crs" in comp.slices
    assert (
        comp.slices["hhad_draw"]["classic"]["n"]
        == comp.slices["hhad_draw"]["overdispersed"]["n"]
    )
    assert (
        comp.slices["ttg_crs"]["classic"]["n"]
        == comp.slices["ttg_crs"]["overdispersed"]["n"]
    )

    # Round-trip serialized artifact keeps shrinkage and audit summary intact
    path = tmp_path / "oof_cal.json"
    calibrated.write_calibration_artifact(path, art)
    reloaded = calibrated.load_calibration_artifact(
        path, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert reloaded.status == "ok"
    assert reloaded.artifact is not None
    assert reloaded.artifact.sha256 == art.sha256
    r_sparse, r_err = reloaded.artifact.resolve(
        sparse_bucket, "strict_change_5m", available + timedelta(days=5)
    )
    assert r_err is None
    assert r_sparse is not None
    assert r_sparse.shrinkage_level >= 1


def _sharp_pages_for_decision(fid: int, at: datetime, kickoff: datetime):
    from goalx_backend.data import decision_supply as supply

    target = supply.Target(
        fid=fid,
        sid="88001",
        confirmed_at=at - timedelta(hours=2),
        kickoff=kickoff,
        cutoff=at,
        teams=("h1", "a1", "EPL"),
    )
    common = dict(  # noqa: C408
        requested=at - timedelta(seconds=10),
        received=at - timedelta(seconds=5),
        published=at - timedelta(seconds=10),
        digest="b" * 64,
        ref="raw://test-t06",
    )
    return {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            prices=(
                supply.Price(
                    bookmaker="srct:1x2:177",
                    values=(1.90, 3.60, 4.20),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:545",
                    values=(1.92, 3.55, 4.15),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
        "ah": supply.Page(
            target=target,
            market="ah",
            prices=(
                supply.Price(
                    bookmaker="srct:ah:47",
                    values=(0.5, 0.90, 0.95),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:3",
                    values=(0.5, 0.91, 0.94),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
        "ou": supply.Page(
            target=target,
            market="ou",
            prices=(
                supply.Price(
                    bookmaker="srct:ou:47",
                    values=(2.5, 0.88, 0.97),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
    }


def _artifact_for_decision(
    at: datetime,
    *,
    bucket_market: str = "had",
    include_insufficient_ttg: bool = True,
    price: float = 2.15,
    tier: str = "tier1",
    hours: float = 25.0,
    dims: tuple[str, ...] = ("ah", "ou"),
    policy: str = "strict_change_5m",
) -> calibrated.CalibrationArtifact:
    # Build matching bucket for test fixture (decision_pages uses default tier & hours)
    b = calibrated.Bucket.of(bucket_market, price, tier, hours, dims)  # type: ignore[arg-type]
    cell = calibrated.Cell(
        version="oof-decision-v1",
        model=calibrated.MODEL,
        policy=policy,
        bucket=b,
        available=at - timedelta(days=5),
        expires=at + timedelta(days=30),
        floor=0.015,
        shocks=((0.02, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0)),
        validated=True,
        shrinkage_level=0,
        source_bucket=b,
        support_matches=130,
        support_weeks=32,
    )
    insuff = (
        frozenset(
            {
                calibrated.Bucket(
                    "ttg",
                    calibrated.WILDCARD_BAND,
                    calibrated.WILDCARD_TIER,
                    calibrated.WILDCARD_HORIZON,
                    (),
                )
            }
        )
        if include_insufficient_ttg
        else frozenset()
    )
    return calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version=policy,
        train_window_bounds=(
            (at - timedelta(days=180)).isoformat(),
            (at - timedelta(days=5)).isoformat(),
        ),
        touch_registration_id="touch-dev-decision",
        available=at - timedelta(days=5),
        expires=at + timedelta(days=30),
        cells={b: cell},
        insufficient_buckets=insuff,
        oof_audit={"source": "unit-test"},
        version_prefix="oof",
    )


@pytest.mark.usefixtures("official_page")
def test_read_book_fail_closed_and_certified_with_loaded_artifact(
    db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.backend.tests.fixtures import decision_pages

    from goalx_backend.betting import decision
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data.selection import CanonicalSelectionValuation, Unpriced

    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    kickoff = (at + timedelta(days=1)).replace(hour=12)
    pages = _sharp_pages_for_decision(1, at, kickoff)
    monkeypatch.setattr(supply, "menu_receipt", decision_pages.receipt)
    monkeypatch.setattr(decision, "official_face", decision_pages.face)
    monkeypatch.setattr(supply, "latest", lambda _c, ids: dict.fromkeys(ids, pages))

    # 1. Missing artifact -> Unpriced("calibration_missing")
    missing = calibrated.load_calibration_artifact(tmp_path / "missing.json")
    book_missing = decision.read_book(db, at, [1], loaded_calibration=missing)
    e_miss = book_missing[(1, "had", "h")]
    assert isinstance(e_miss.value, Unpriced)
    assert "calibration_missing" in e_miss.value.reasons

    # 2. Corrupt SHA-256 -> Unpriced("calibration_version_mismatch")
    bad_file = tmp_path / "bad.json"
    bad_file.write_text('{"sha256": "deadbeef", "cells": []}', encoding="utf-8")
    corrupt = calibrated.load_calibration_artifact(bad_file)
    book_bad = decision.read_book(db, at, [1], loaded_calibration=corrupt)
    e_bad = book_bad[(1, "had", "h")]
    assert isinstance(e_bad.value, Unpriced)
    assert "calibration_version_mismatch" in e_bad.value.reasons

    # 3. Valid artifact matching HAD bucket emits CanonicalSelectionValuation.
    probe_book = decision.read_book(db, at, [1])
    probe_entry = probe_book[(1, "had", "h")]
    face = probe_entry.face
    ref_kernel = probe_entry.reference.kernel
    assert ref_kernel is not None
    had_price = face.menu.markets["had"].prices["h"]
    hours = (face.listing.kickoff - at).total_seconds() / 3600.0
    policy_ver = ref_kernel.verdict("had", "h", None).policy_version
    art = _artifact_for_decision(
        at,
        bucket_market="had",
        price=had_price,
        tier=face.tier,
        hours=hours,
        dims=ref_kernel.market_dims,
        policy=policy_ver,
    )
    art_path = tmp_path / "valid.json"
    calibrated.write_calibration_artifact(art_path, art)
    loaded = calibrated.load_calibration_artifact(
        art_path, expected_model=calibrated.MODEL, expected_policy=policy_ver
    )
    assert loaded.status == "ok"

    book_ok = decision.read_book(db, at, [1], loaded_calibration=loaded)
    e_ok = book_ok[(1, "had", "h")]
    assert isinstance(e_ok.value, CanonicalSelectionValuation)
    assert e_ok.value.calibration_version == art.artifact_version
    assert art.sha256[:12] in e_ok.value.calibration_version
    assert e_ok.value.sigma_p >= 0.015

    # 4. Insufficient top parent bucket -> Unpriced("insufficient_calibration_support")
    # Filter identifiable ttg selection so PYTHONHASHSEED order never picks '1'.
    ttg_keys = [
        k
        for k in sorted(book_ok)
        if k[1] == "ttg" and ref_kernel.verdict("ttg", k[2], None).identifiable
    ]
    assert ttg_keys
    e_ttg = book_ok[ttg_keys[0]]
    assert isinstance(e_ttg.value, Unpriced)
    assert "insufficient_calibration_support" in e_ttg.value.reasons


@pytest.mark.usefixtures("official_page")
def test_cross_endpoint_canonical_valuation_consistency_and_watermark(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.backend.tests.fixtures import decision_pages
    from fastapi.testclient import TestClient

    from goalx_backend.api import fixtures as fixtures_api
    from goalx_backend.betting import decision, saleable
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data import fixtures as fx_store
    from goalx_backend.db import connect, migrate
    from goalx_backend.main import create_app
    from goalx_backend.models import MatchCodeInput

    at = datetime(2026, 10, 17, 11, tzinfo=UTC)
    kickoff = (at + timedelta(days=1)).replace(hour=12)
    path = tmp_path / "app.sqlite"
    conn = connect(path)
    migrate(conn)
    comp = fx_store.upsert_competition(conn, "EPL")
    h = fx_store.upsert_team(conn, "Home")
    a = fx_store.upsert_team(conn, "Away")
    fx_id = fx_store.upsert_fixture(conn, comp, kickoff.isoformat(), h, a)
    assert fx_id == 1
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fx_id,
            kind="jingcai",
            business_date="2026-10-17",
            code="周六001",
            source_match_id="99901",
            is_single=True,
        ),
    )
    conn.commit()

    pages = _sharp_pages_for_decision(1, at, kickoff)
    monkeypatch.setattr(supply, "menu_receipt", decision_pages.receipt)
    monkeypatch.setattr(decision, "official_face", decision_pages.face)
    monkeypatch.setattr(supply, "latest", lambda _c, ids: dict.fromkeys(ids, pages))

    probe_entry = decision.read_book(conn, at, [1])[(1, "had", "h")]
    ref_kernel = probe_entry.reference.kernel
    assert ref_kernel is not None
    face = probe_entry.face
    had_price = face.menu.markets["had"].prices["h"]
    hours = (face.listing.kickoff - at).total_seconds() / 3600.0
    policy_ver = ref_kernel.verdict("had", "h", None).policy_version
    art = _artifact_for_decision(
        at,
        bucket_market="had",
        price=had_price,
        tier=face.tier,
        hours=hours,
        dims=ref_kernel.market_dims,
        policy=policy_ver,
    )
    art_path = tmp_path / "promoted_cal.json"
    calibrated.write_calibration_artifact(art_path, art)

    # Watermark changes immediately when artifact is configured vs None
    settings_none = Settings(
        db_path=path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
        calibration_artifact_path=None,
    )
    settings_ok = Settings(
        db_path=path,
        research_db_path=tmp_path / "rs.sqlite",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
        calibration_artifact_path=art_path,
    )
    wm_none = fixtures_api._live_today_cache_key(
        conn,
        settings_none,
        start="2026-10-17",
        days=1,
        window="day",
        normalized_leagues=(),
        include_all_markets=False,
    ).valuation_artifact_ver
    wm_ok = fixtures_api._live_today_cache_key(
        conn,
        settings_ok,
        start="2026-10-17",
        days=1,
        window="day",
        normalized_leagues=(),
        include_all_markets=False,
    ).valuation_artifact_ver
    assert wm_none != wm_ok
    assert art.sha256[:12] in wm_ok
    conn.close()

    with TestClient(create_app(settings=settings_ok)) as client:
        at_iso = at.isoformat()
        research = client.get("/api/v1/fixtures/1/research", params={"as_of": at_iso})
        assert research.status_code == 200, research.text
        goals = client.get(
            "/api/v1/markets/goals", params={"date": "2026-10-17", "as_of": at_iso}
        )
        assert goals.status_code == 200, goals.text

        r_vals = {
            (v["market_code"], v["selection_code"]): v
            for v in research.json()["valuations"]
        }
        g_vals = {
            (v["market_code"], v["selection_code"]): v
            for row in goals.json()
            for v in row["valuations"]
        }
        had_h = r_vals[("had", "h")]
        assert had_h["status"] == "priced"
        assert had_h["calibration_version"] == art.artifact_version
        assert had_h["policy_version"] == saleable.STRICT.version
        if ("had", "h") in g_vals:
            assert g_vals[("had", "h")]["calibration_version"] == art.artifact_version
            assert g_vals[("had", "h")]["p_hat"] == pytest.approx(had_h["p_hat"])
            assert g_vals[("had", "h")]["sigma_p"] == pytest.approx(had_h["sigma_p"])


def test_legacy_6league_active_paths_retired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Active orchestration and probe versioning are decoupled from legacy dc_model."""
    from goalx_backend import flows
    from goalx_backend.betting import auto_strategy, probes

    # 1. engine_version_triple binds calibrated.MODEL, not legacy dc_model
    estimator, calibration, fp = auto_strategy.engine_version_triple(
        probes.AUTO_V2_PARAMS
    )
    assert calibrated.MODEL in estimator
    assert "dc" not in estimator.lower()
    assert calibration
    assert fp

    # 2. weekly_refresh_flow and daily_capture_flow do not call legacy dc forecast chain
    monkeypatch.setattr(
        flows,
        "fd_history_import_flow",
        lambda: {"rows": 0, "written": 0, "skipped": 0},
    )
    monkeypatch.setattr(
        flows,
        "jingcai_snapshot_flow",
        lambda: {
            "matches": 0,
            "snapshots": 0,
            "no_market_matches": 0,
            "empty_markets": [],
        },
    )
    monkeypatch.setattr(flows.tasks, "freshness_shadow_day", lambda: {"ok": True})

    def _boom(*_args, **_kwargs):
        raise AssertionError("legacy 6-league task must not be called")

    monkeypatch.setattr(flows.tasks, "weekly_train", _boom)
    monkeypatch.setattr(flows.tasks, "forecast_daily", _boom)

    weekly = flows.weekly_refresh_flow()
    assert weekly["status"] == "retired_legacy_6league"
    assert weekly["trained"] == {}

    daily = flows.daily_capture_flow()
    assert daily["forecast"] == {"status": "retired_legacy_6league", "generated": 0}


def test_pool_views_handle_apac_without_fd_league_skip(db) -> None:
    """APAC competitions (e.g. J1) are priced via unified euro devig, never skipped."""
    from goalx_backend.data import pool as pool_store

    pid = pool_store.upsert_pool_period(
        db, "ttt14", "26299", "2026-11-02T14:00:00+00:00"
    )
    pool_store.replace_pool_matches(
        db,
        pid,
        [
            pool_store.PoolMatchInput(
                match_seq=1,
                source_match_id=None,
                league="日职",
                kickoff_utc="2026-11-02T10:00:00+00:00",
                home_team="川崎前锋",
                away_team="横滨水手",
                euro_odds=(2.05, 3.55, 3.45),
            )
        ],
    )
    views = pool_store.match_views(db, pid, "2026-11-02T08:00:00+00:00")
    assert len(views) == 1
    probs = [s.prob for s in views[0].selections]
    assert all(p is not None and 0.0 < p < 1.0 for p in probs)
    assert sum(p for p in probs if p is not None) == pytest.approx(1.0, abs=1e-3)
    assert all(s.prob_source == "euro_devig" for s in views[0].selections)


def test_oof_pipeline_dedups_by_sample_key_and_no_synthetic_fitted_until(
    monkeypatch,
) -> None:
    """Same sid across distinct markets is retained; no cut-1us fabrication."""
    from goalx_backend.data.pit import EvidenceGrade
    from goalx_backend.evaluation import oof_calibration
    from goalx_backend.evaluation.challenge import Key, Trial

    base = datetime(2025, 1, 1, tzinfo=UTC)
    sids, samples = _make_oof_samples(base, n_main=30, n_sparse=0, n_top_sparse=0)
    # Add a second market (hhad) sharing the exact same sid as a late `had` sample
    base_sample = next(s for s in reversed(samples) if s.trial.key.market == "had")
    extra_key = Key(
        base_sample.trial.key.sid,
        base_sample.trial.key.version,
        base_sample.trial.key.cut,
        "hhad",
        -1,
        base_sample.trial.key.benchmark,
        base_sample.trial.key.quote,
        EvidenceGrade.STRICT,
    )
    extra_bucket = calibrated.Bucket.of("hhad", 3.40, "tier1", 1.5, ("ah", "ou"))
    samples.append(
        replace(
            base_sample,
            trial=Trial(
                extra_key, base_sample.trial.features_at, base_sample.trial.ready
            ),
            bucket=extra_bucket,
            market_group="hhad",
            line=-1,
        )
    )
    _, design, access = _make_design_and_access(sids)
    captured_obs: list = []
    real_fit = oof_calibration.fit_hierarchical_cells

    def _spy_fit(obs, **kwargs):
        captured_obs.extend(obs)
        return real_fit(obs, **kwargs)

    monkeypatch.setattr(oof_calibration, "fit_hierarchical_cells", _spy_fit)

    res = oof_calibration.run_oof_calibration_pipeline(
        samples,
        design=design,
        access=access,
        origin="manifest-dev-v1",
        policy_version="strict_change_5m",
        touch_registration_id="touch-dev-dedup",
        available=base + timedelta(days=360),
        expires=base + timedelta(days=440),
        min_matches=5,
        min_weeks=2,
        n_folds=3,
    )
    # Fold-0 synthetic `cut - 1us` timestamps must never appear.
    assert captured_obs
    for obs in captured_obs:
        assert obs.fitted_until < obs.trial.key.cut
        assert obs.fitted_until != obs.trial.key.cut - timedelta(microseconds=1)
    # Both markets for the shared sid must be preserved in fit observations.
    shared_markets = {
        obs.trial.key.market
        for obs in captured_obs
        if obs.trial.key.sid == base_sample.trial.key.sid
    }
    assert shared_markets == {"had", "hhad"}
    assert res.artifact is not None
