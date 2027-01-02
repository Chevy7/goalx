"""GoalX v4.0.1 Ticket 03 (Ex-H3): OOF micro-uncertainty & live tax stake advice."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from goalx_backend.betting import decision
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.research_ledger import Access
from goalx_backend.data.selection import CanonicalSelectionValuation
from goalx_backend.evaluation.challenge import (
    DEFAULT_G3_SEALED_START,
    Design,
    Key,
    Trial,
)
from goalx_backend.evaluation.oof_calibration import (
    CalibrationSample,
    refresh_calibration_from_json,
    run_oof_calibration_pipeline,
)
from goalx_backend.modelling import calibrated
from goalx_backend.modelling.pricing_kernel import (
    Book1X2Quote,
    BookLineQuote,
    MarketQuotesBundle,
    solve_pricing_kernel,
)
from goalx_backend.modelling.score_matrix import ScoreMatrix


def _calm_pages_for_decision(fid: int, at: datetime, kickoff: datetime):
    """3-sharp-book consistent pages (disp ~ 0.011, fit_rmse ~ 0.004)."""
    target = supply.Target(
        fid=fid,
        sid=f"8800{fid}",
        confirmed_at=at - timedelta(hours=2),
        kickoff=kickoff,
        cutoff=at,
        teams=(f"h{fid}", f"a{fid}", "EPL"),
    )
    common = {
        "requested": at - timedelta(seconds=10),
        "received": at - timedelta(seconds=5),
        "published": at - timedelta(seconds=10),
        "digest": "c" * 64,
        "ref": f"raw://test-t03-calm-{fid}",
    }
    return {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            prices=(
                supply.Price(
                    bookmaker="srct:1x2:177",
                    values=(2.05, 3.55, 3.60),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:545",
                    values=(2.06, 3.54, 3.58),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:474",
                    values=(2.05, 3.55, 3.59),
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
                    values=(0.5, 1.04, 0.88),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:3",
                    values=(0.5, 1.05, 0.87),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:31",
                    values=(0.5, 1.04, 0.88),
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
                    values=(2.5, 0.94, 0.96),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ou:3",
                    values=(2.5, 0.95, 0.95),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ou:31",
                    values=(2.5, 0.94, 0.96),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
    }


def _torn_pages_for_decision(fid: int, at: datetime, kickoff: datetime):
    """3-sharp-book torn pages around same midpoint (disp > 0.025, rmse > 0.015)."""
    target = supply.Target(
        fid=fid,
        sid=f"8800{fid}",
        confirmed_at=at - timedelta(hours=2),
        kickoff=kickoff,
        cutoff=at,
        teams=(f"h{fid}", f"a{fid}", "EPL"),
    )
    common = {
        "requested": at - timedelta(seconds=10),
        "received": at - timedelta(seconds=5),
        "published": at - timedelta(seconds=10),
        "digest": "d" * 64,
        "ref": f"raw://test-t03-torn-{fid}",
    }
    return {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            prices=(
                supply.Price(
                    bookmaker="srct:1x2:177",
                    values=(1.78, 3.70, 4.65),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:545",
                    values=(2.38, 3.40, 2.95),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:474",
                    values=(2.18, 3.55, 3.30),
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
                    values=(0.5, 1.32, 0.68),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:3",
                    values=(0.5, 0.80, 1.14),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:31",
                    values=(0.5, 1.02, 0.90),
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
                    values=(2.5, 1.24, 0.72),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ou:3",
                    values=(2.5, 0.74, 1.22),
                    moved=at - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ou:31",
                    values=(2.5, 0.94, 0.96),
                    moved=at - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
    }


def _build_dev_oof_samples(
    *,
    base: datetime,
    had_price: float,
    tier: str,
    hours: float,
    dims: tuple[str, ...],
    policy: str,
) -> tuple[list[str], list[CalibrationSample], Design, Access]:
    rng = np.random.default_rng(20270102)
    design = Design(
        (
            base,
            base + timedelta(days=20),
            base + timedelta(days=45),
            base + timedelta(days=210),
            DEFAULT_G3_SEALED_START,
            DEFAULT_G3_SEALED_START + timedelta(days=60),
            DEFAULT_G3_SEALED_START + timedelta(days=120),
        )
    )
    cal_start = base + timedelta(days=46)
    samples: list[CalibrationSample] = []
    sids: list[str] = []

    def _one(
        idx: int,
        sample_dims: tuple[str, ...],
        offset_days: int,
        micro_val: float,
    ) -> CalibrationSample:
        sid = f"t03-had-{idx}"
        sids.append(sid)
        cut = cal_start + timedelta(days=offset_days)
        ready = cut + timedelta(hours=3)
        mat = ScoreMatrix.from_overdispersed(1.48, 1.12, rho=-0.04, overdispersion=0.06)
        p_h = min(0.95, max(0.05, mat.had()["h"]))
        hit = bool(rng.random() < p_h)
        bucket = calibrated.Bucket.of("had", had_price, tier, hours, sample_dims)
        key = Key(
            sid=sid,
            version="oof-v401",
            cut=cut,
            market="had",
            line=None,
            benchmark="shin",
            quote="q-t03",
            grade=EvidenceGrade.STRICT,
        )
        return CalibrationSample(
            trial=Trial(key=key, features_at=cut - timedelta(minutes=2), ready=ready),
            bucket=bucket,
            policy=policy,
            model=calibrated.MODEL,
            probability=p_h,
            overdispersed_probability=p_h,
            hit=hit,
            outcome_code="h",
            outcome_class=0 if hit else 2,
            odds=had_price,
            line=None,
            market_group="had",
            delta_log=(
                float(rng.normal(0.0, 0.015)),
                float(rng.normal(0.0, 0.015)),
                float(rng.normal(0.0, 0.003)),
                float(rng.normal(0.0, 0.005)),
            ),
            micro_sigma=micro_val,
        )

    # 80 dense samples across ~190 pre-G3 days (calm-to-normal micro_sigma ~0.0145)
    for i in range(80):
        samples.append(_one(i, dims, int(i * 2.2), float(rng.uniform(0.0135, 0.0155))))
    # 6 sparse child-bucket samples missing one dimension -> shrinks to parent
    sparse_dims = dims[:1] if len(dims) > 1 else ()
    for j in range(6):
        samples.append(_one(500 + j, sparse_dims, 35 + j * 18, 0.0145))

    touched = frozenset(f"sid:{s}" for s in sids)
    access = Access(touched, frozenset(), {}, frozenset({"t03-dev-manifest"}))
    return sids, samples, design, access


@pytest.mark.usefixtures("official_page")
def test_ex_h3_1_oof_pipeline_persists_baseline_micro_and_read_book_widens_torn_fixture(  # noqa: PLR0915
    db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ex-H3.1 (Seam 2): OOF baseline_micro_sigma widens torn book via read_book."""
    from apps.backend.tests.fixtures import decision_pages

    at = datetime(2026, 6, 15, 11, 0, tzinfo=UTC)
    kickoff = (at + timedelta(days=1)).replace(hour=12)
    comp = fx_store.upsert_competition(db, "EPL")
    t1 = fx_store.upsert_team(db, "Arsenal")
    t2 = fx_store.upsert_team(db, "Chelsea")
    t3 = fx_store.upsert_team(db, "Liverpool")
    t4 = fx_store.upsert_team(db, "Spurs")
    f_calm = fx_store.upsert_fixture(db, comp, kickoff.isoformat(), t1, t2)
    f_torn = fx_store.upsert_fixture(db, comp, kickoff.isoformat(), t3, t4)
    db.commit()

    pages_by_fid = {
        f_calm: _calm_pages_for_decision(f_calm, at, kickoff),
        f_torn: _torn_pages_for_decision(f_torn, at, kickoff),
    }
    monkeypatch.setattr(supply, "menu_receipt", decision_pages.receipt)
    monkeypatch.setattr(decision, "official_face", decision_pages.face)
    monkeypatch.setattr(
        supply,
        "latest",
        lambda _c, ids: {fid: pages_by_fid[fid] for fid in ids if fid in pages_by_fid},
    )

    probe = decision.read_book(db, at, [f_calm, f_torn])
    calm_entry = probe[(f_calm, "had", "h")]
    torn_entry = probe[(f_torn, "had", "h")]
    assert calm_entry.reference is not None
    assert calm_entry.reference.kernel is not None
    assert torn_entry.reference is not None
    assert torn_entry.reference.kernel is not None
    k_calm = calm_entry.reference.kernel
    k_torn = torn_entry.reference.kernel

    calm_micro = math.hypot(k_calm.cross_book_dispersion, k_calm.fit_rmse)
    torn_micro = math.hypot(k_torn.cross_book_dispersion, k_torn.fit_rmse)
    assert torn_micro > calm_micro + 0.010

    had_price = calm_entry.face.menu.markets["had"].prices["h"]
    hours = (calm_entry.face.listing.kickoff - at).total_seconds() / 3600.0
    policy_ver = k_calm.verdict("had", "h", None).policy_version

    base = datetime(2025, 8, 1, tzinfo=UTC)
    _sids, samples, design, access = _build_dev_oof_samples(
        base=base,
        had_price=had_price,
        tier=calm_entry.face.tier,
        hours=hours,
        dims=k_calm.market_dims,
        policy=policy_ver,
    )

    # Invariant: G3 sealed sample is hard-blocked before any fit.
    g3_cut = DEFAULT_G3_SEALED_START + timedelta(days=2)
    g3_sample = replace(
        samples[0],
        trial=replace(
            samples[0].trial,
            key=replace(samples[0].trial.key, cut=g3_cut),
            features_at=g3_cut - timedelta(minutes=2),
            ready=g3_cut + timedelta(hours=3),
        ),
    )
    with pytest.raises(PermissionError):
        run_oof_calibration_pipeline(
            [*samples, g3_sample],
            design=design,
            access=access,
            origin="t03-dev-manifest",
            policy_version=policy_ver,
            touch_registration_id="touch-t03-g3-check",
            available=at - timedelta(days=2),
            expires=at + timedelta(days=30),
            min_matches=25,
            min_weeks=8,
            validated=True,
        )

    res = run_oof_calibration_pipeline(
        samples,
        design=design,
        access=access,
        origin="t03-dev-manifest",
        policy_version=policy_ver,
        touch_registration_id="touch-t03-oof",
        available=at - timedelta(days=2),
        expires=at + timedelta(days=30),
        min_matches=25,
        min_weeks=8,
        n_folds=3,
        validated=True,
    )
    art_path = tmp_path / "t03_oof_cal.json"
    calibrated.write_calibration_artifact(art_path, res.artifact)
    raw_json = json.loads(art_path.read_text(encoding="utf-8"))
    assert any(c.get("baseline_micro_sigma", 0.0) > 0.01 for c in raw_json["cells"])

    loaded = calibrated.load_calibration_artifact(
        art_path, expected_model=calibrated.MODEL, expected_policy=policy_ver
    )
    assert loaded.status == "ok"
    assert loaded.artifact is not None

    dense_b = calibrated.Bucket.of(
        "had", had_price, calm_entry.face.tier, hours, k_calm.market_dims
    )
    sparse_dims = k_calm.market_dims[:1] if len(k_calm.market_dims) > 1 else ()
    sparse_b = calibrated.Bucket.of(
        "had", had_price, calm_entry.face.tier, hours, sparse_dims
    )
    res_dense, err_dense = loaded.artifact.resolve(dense_b, policy_ver, at)
    res_sparse, err_sparse = loaded.artifact.resolve(sparse_b, policy_ver, at)
    assert err_dense is None
    assert res_dense is not None
    assert err_sparse is None
    assert res_sparse is not None
    assert res_dense.cell.baseline_micro_sigma > 0.011
    assert res_sparse.shrinkage_level >= 1
    assert res_sparse.cell.baseline_micro_sigma > 0.011

    # End-to-end decision.read_book WITH ZERO manual micro override parameters:
    book = decision.read_book(db, at, [f_calm, f_torn], loaded_calibration=loaded)
    v_calm = book[(f_calm, "had", "h")].value
    v_torn = book[(f_torn, "had", "h")].value
    assert isinstance(v_calm, CanonicalSelectionValuation)
    assert isinstance(v_torn, CanonicalSelectionValuation)

    # Calm fixture A incurs zero double deduction (sigma_p == pure OOF sigma).
    pure_oof = calibrated.estimate(
        k_calm,
        res_dense.cell,
        "h",
        None,
        k_calm.verdict("had", "h", None).p_feasible_min,
        kernel_micro_sigma=0.0,
    )
    assert pure_oof is not None
    assert calm_micro <= res_dense.cell.baseline_micro_sigma
    assert v_calm.sigma_p == pytest.approx(round(pure_oof.sigma, 6), abs=1e-6)

    # Torn fixture B widens sigma_p orthogonally and lowers p_lower / ev_lower.
    assert torn_micro > res_dense.cell.baseline_micro_sigma
    assert v_torn.sigma_p > v_calm.sigma_p + 0.005
    assert v_torn.p_lower < v_calm.p_lower
    assert v_torn.ev_lower < v_calm.ev_lower

    # JSON refresh entrypoint also parses micro_sigma / disp+rmse and persists baseline.
    samples_json = tmp_path / "samples.json"
    out_json = tmp_path / "refreshed_cal.json"
    samples_payload = {
        "origin": "t03-json-refresh",
        "touched_sids": [s.trial.key.sid for s in samples[:20]],
        "sealed_start": DEFAULT_G3_SEALED_START.isoformat(),
        "samples": [
            {
                "sid": s.trial.key.sid,
                "cut": s.trial.key.cut.isoformat(),
                "features_at": s.trial.features_at.isoformat(),
                "ready": s.trial.ready.isoformat() if s.trial.ready else None,
                "market": s.trial.key.market,
                "line": s.line,
                "benchmark": s.trial.key.benchmark,
                "quote": s.trial.key.quote,
                "bucket": s.bucket.to_dict(),
                "policy": policy_ver,
                "probability": s.probability,
                "hit": s.hit,
                "outcome_code": s.outcome_code,
                "outcome_class": s.outcome_class,
                "odds": s.odds,
                "market_group": s.market_group,
                "delta_log": list(s.delta_log),
                **(
                    {"micro_sigma": 0.012}
                    if idx % 2 == 0
                    else {"cross_book_dispersion": 0.010, "fit_rmse": 0.0066}
                ),
            }
            for idx, s in enumerate(samples[:20])
        ],
    }
    samples_json.write_text(json.dumps(samples_payload), encoding="utf-8")
    refresh_calibration_from_json(
        samples_path=samples_json,
        output_path=out_json,
        touch_id="touch-json-t03",
        train_until="2026-06-01T00:00:00Z",
        policy_version=policy_ver,
        min_matches=3,
        min_weeks=2,
        n_folds=2,
        validated=True,
    )
    refreshed = calibrated.load_calibration_artifact(
        out_json, expected_model=calibrated.MODEL, expected_policy=policy_ver
    )
    assert refreshed.status == "ok"
    assert refreshed.artifact is not None
    assert any(
        c.baseline_micro_sigma > 0.011 for c in refreshed.artifact.cells.values()
    )


def test_ex_h3_boundary_legacy_zero_baseline_artifact_widens_extreme_torn_book(
    tmp_path: Path,
) -> None:
    """Ex-H3 boundary: legacy zero-baseline artifact widens hypot=0.05 torn book."""
    at = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
    bundle = MarketQuotesBundle(
        fixture_key="legacy-calm-2book",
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
            BookLineQuote("srct:ou:47", 2.5, 1.92, 1.98, at - timedelta(minutes=2)),
        ),
    )
    calm_kernel = solve_pricing_kernel(bundle)
    assert calm_kernel is not None
    torn_kernel = replace(calm_kernel, cross_book_dispersion=0.04, fit_rmse=0.03)
    assert math.hypot(
        torn_kernel.cross_book_dispersion, torn_kernel.fit_rmse
    ) == pytest.approx(0.05)

    bucket = calibrated.Bucket.of("had", 2.45, "tier1", 6.0, calm_kernel.market_dims)
    legacy_cell = calibrated.Cell(
        version="oof:m1-joint-v1:legacy",
        model=calibrated.MODEL,
        policy="strict_change_5m",
        bucket=bucket,
        available=at - timedelta(days=5),
        expires=at + timedelta(days=25),
        floor=0.018,
        shocks=((0.02, 0.0, 0.0, 0.0), (0.0, 0.02, 0.0, 0.0)),
        validated=True,
        baseline_micro_sigma=0.0,
    )
    legacy_art = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version="strict_change_5m",
        train_window_bounds=("2025-08-01T00:00:00+00:00", "2026-06-01T00:00:00+00:00"),
        touch_registration_id="touch-legacy",
        available=at - timedelta(days=5),
        expires=at + timedelta(days=25),
        cells={bucket: legacy_cell},
    )
    legacy_path = tmp_path / "legacy_cal.json"
    calibrated.write_calibration_artifact(legacy_path, legacy_art)
    raw_legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    assert "baseline_micro_sigma" not in raw_legacy["cells"][0]

    loaded_legacy = calibrated.load_calibration_artifact(
        legacy_path, expected_model=calibrated.MODEL, expected_policy="strict_change_5m"
    )
    assert loaded_legacy.status == "ok"
    assert loaded_legacy.artifact is not None
    disk_cell = loaded_legacy.artifact.cells[bucket]
    assert disk_cell.baseline_micro_sigma == 0.0

    p_h = calibrated.projection(calm_kernel.matrix, calm_kernel.alpha_ht, "had", None)[
        "h"
    ]
    pure_oof = calibrated.estimate(
        calm_kernel, disk_cell, "h", None, p_h, kernel_micro_sigma=0.0
    )
    est_calm = calibrated.estimate(calm_kernel, disk_cell, "h", None, p_h)
    est_torn = calibrated.estimate(torn_kernel, disk_cell, "h", None, p_h)
    assert pure_oof is not None
    assert est_calm is not None
    assert est_torn is not None

    # Calm 2-book fixture incurs zero double deduction on legacy zero-baseline cell.
    assert est_calm.sigma == pytest.approx(pure_oof.sigma, rel=1e-9, abs=1e-9)
    # Extreme torn book (hypot = 0.05) widens sigma_eff and tightens p_lower!
    expected_torn = math.sqrt(
        pure_oof.sigma**2 + (0.05**2 - calibrated.DEFAULT_LEGACY_CALM_MICRO_SIGMA**2)
    )
    assert est_torn.sigma == pytest.approx(expected_torn, rel=1e-9, abs=1e-9)
    assert est_torn.sigma > est_calm.sigma + 0.02
    assert est_torn.lower < est_calm.lower


def test_ex_h3_2_stake_advice_queries_v2_live_tax_group_and_baker_mchale(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Ex-H3.2 (Seam 1): stake-advice queries v2 live exposure + Baker-McHale."""
    from fastapi.testclient import TestClient

    from goalx_backend import db as db_mod
    from goalx_backend import storage_schemas as schemas
    from goalx_backend.betting import staking
    from goalx_backend.betting import store as bt_store
    from goalx_backend.config import Settings
    from goalx_backend.main import create_app
    from goalx_backend.models import BetMode, LegInput, MarketKind, MatchCodeInput, Tier
    from goalx_backend.storage_layout import StorageLayout

    v2_root = tmp_path / "v2root"
    layout = StorageLayout(state_root=v2_root, lake_root=v2_root / "lake")
    versions = schemas.init_storage_v2(layout)
    assert versions == {"catalog": 2, "reference": 2, "workstation": 2}

    conn = db_mod.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        ta = fx_store.upsert_team(conn, "阿森纳")
        tb = fx_store.upsert_team(conn, "切尔西")
        tc = fx_store.upsert_team(conn, "利物浦")
        td = fx_store.upsert_team(conn, "热刺")
        f_open = fx_store.upsert_fixture(
            conn, comp, "2027-01-02T12:30:00+00:00", ta, tb
        )
        f_target = fx_store.upsert_fixture(
            conn, comp, "2027-01-02T15:00:00+00:00", tc, td
        )
        f_next = fx_store.upsert_fixture(
            conn, comp, "2027-01-03T15:00:00+00:00", ta, tc
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_open,
                kind="jingcai",
                business_date="2027-01-02",
                code="周六001",
            ),
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_target,
                kind="jingcai",
                business_date="2027-01-02",
                code="周六002",
            ),
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_next,
                kind="jingcai",
                business_date="2027-01-03",
                code="周日001",
            ),
        )

        # Open live bet in tax_group 2027-01-02 locking ¥4,500 potential gross payout:
        b_live = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 2250.0)
        bt_store.add_leg(
            conn,
            b_live,
            LegInput(
                fixture_id=f_open,
                market_code="had",
                selection_code="h",
                locked_odds=2.00,
            ),
        )
        # Open paper bet in 2027-01-02 must never consume live tax-free headroom:
        b_paper = bt_store.create_bet(conn, BetMode.PAPER, MarketKind.FIXED, 4000.0)
        bt_store.add_leg(
            conn,
            b_paper,
            LegInput(
                fixture_id=f_target,
                market_code="had",
                selection_code="h",
                locked_odds=2.50,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    settings = Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_dir,
        enable_embedded_scheduler=False,
    )
    expected_shrink = staking.baker_mchale_shrinkage(0.30, 0.02)
    assert 0.99 < expected_shrink < 1.0

    with TestClient(create_app(settings=settings)) as client:
        # 1. Ex-H3.2 primary case without manual same_group_existing_prize or ev:
        for extra in ({}, {"ev": 0.35}):
            resp = client.post(
                "/api/v1/stake-advice",
                json={
                    "mode": "live",
                    "bankroll": 100_000.0,
                    "odds": 5.00,
                    "p_hat": 0.30,
                    "sigma_p": 0.02,
                    "tax_group": "2027-01-02",
                    **extra,
                },
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["same_group_existing_prize"] == 4500.0
            assert body["tax_free_cap"] == 1100.0
            assert body["stake"] == 1100.0
            assert body["stake"] % 2 == 0
            assert body["capped"] is True
            assert body["tax_zone"] == "tax_free"
            assert body["shrinkage_factor"] == pytest.approx(expected_shrink, rel=1e-6)
            assert "4500.00" in body["reason"]
            assert "1100" in body["reason"]
            assert "Baker-McHale" in body["reason"]

        # 2a. Moderate sigma_p (ev_lower > 0): Baker-McHale shrinks stake, and
        # co-supplied un-shrunk point ev=0.16 is clamped down to ev_lower=0.07!
        sharp = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "live",
                "bankroll": 50_000.0,
                "ev": 0.07,
                "odds": 2.00,
                "p_hat": 0.58,
                "sigma_p": 0.005,
                "tax_group": "2027-01-03",
            },
        ).json()
        moderate = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "live",
                "bankroll": 50_000.0,
                "ev": 0.16,
                "odds": 2.00,
                "p_hat": 0.58,
                "sigma_p": 0.03,
                "tax_group": "2027-01-03",
            },
        ).json()
        assert moderate["stake"] > 0.0
        assert moderate["shrinkage_factor"] < sharp["shrinkage_factor"]
        assert moderate["stake"] < sharp["stake"]
        assert moderate["full_kelly_fraction"] == pytest.approx(0.07, abs=1e-6)
        assert sharp["stake"] % 2 == 0
        assert moderate["stake"] % 2 == 0

        # 2b. Wide sigma_p=0.18 (p_lower=0.31, ev_lower=-0.38 <= 0): co-supplied
        # positive ev=0.14 MUST NOT bypass p_lower; live stake is blocked to 0.0!
        wide_noisy = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "live",
                "bankroll": 20_000.0,
                "ev": 0.14,
                "odds": 2.00,
                "p_hat": 0.58,
                "sigma_p": 0.18,
                "tax_group": "2027-01-03",
            },
        ).json()
        assert wide_noisy["stake"] == 0.0
        assert wide_noisy["tier"] == "ev_non_positive"

        # 3. Optional draft legs exclude mutually exclusive open bet on same fixture:
        mutex = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "live",
                "bankroll": 100_000.0,
                "odds": 5.00,
                "p_hat": 0.30,
                "sigma_p": 0.02,
                "tax_group": "2027-01-02",
                "legs": [
                    {
                        "fixture_id": f_open,
                        "market_code": "had",
                        "selection_code": "a",
                    }
                ],
            },
        ).json()
        assert mutex["same_group_existing_prize"] == 0.0
        assert mutex["tax_free_cap"] == 2000.0
        assert mutex["stake"] == 2000.0

        # 4. Adjacent boundary: mode == 'paper' keeps flat staking (2% = ¥2,000):
        paper = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "paper",
                "bankroll": 100_000.0,
                "odds": 5.00,
                "p_hat": 0.30,
                "sigma_p": 0.02,
                "tax_group": "2027-01-02",
            },
        )
        assert paper.status_code == 200
        p_body = paper.json()
        assert p_body["tier"] == "flat"
        assert p_body["stake"] == 2000.0
        assert p_body["same_group_existing_prize"] == 0.0
        assert p_body["shrinkage_factor"] == 1.0

        # 5. Parsing guard: missing both ev & p_hat -> 422; sigma_p w/o p_hat -> 422:
        assert (
            client.post(
                "/api/v1/stake-advice",
                json={"mode": "live", "bankroll": 10_000.0, "odds": 2.0},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/stake-advice",
                json={
                    "mode": "live",
                    "bankroll": 10_000.0,
                    "ev": 0.05,
                    "odds": 2.0,
                    "sigma_p": 0.02,
                },
            ).status_code
            == 422
        )
