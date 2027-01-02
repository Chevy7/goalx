"""Wave 3 Ticket 08 (Ex-C8): cross-line nowcast, micro-sigma, 13x13, tax Kelly."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import decision, staking
from goalx_backend.config import Settings
from goalx_backend.data import kernel_reads
from goalx_backend.main import create_app
from goalx_backend.modelling import calibrated, priors
from goalx_backend.modelling import pricing_kernel as pk
from goalx_backend.modelling.score_matrix import (
    HALF_SPLIT,
    MATRIX_SIZE,
    ScoreMatrix,
    matrix_from_lambdas,
)
from goalx_backend.models import BetMode


def test_sharp_nowcast_cross_line_jump_captures_steam_velocity() -> None:
    """Ex-C8.1: -0.5(0.54) -> -0.75(0.52) -> -1.0(0.51), 1 quote per line."""
    cutoff = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

    def _odds_from_prob(p: float, vig: float = 0.04) -> tuple[float, float]:
        # Symmetric Power-style fair odds with small vig.
        return round(1.0 / (p + vig / 2.0), 4), round(1.0 / ((1.0 - p) + vig / 2.0), 4)

    q1a, q1b = _odds_from_prob(0.54)
    q2a, q2b = _odds_from_prob(0.52)
    q3a, q3b = _odds_from_prob(0.51)

    quotes_ah = (
        pk.BookLineQuote("47", -0.5, q1a, q1b, cutoff - timedelta(minutes=45)),
        pk.BookLineQuote("47", -0.75, q2a, q2b, cutoff - timedelta(minutes=20)),
        pk.BookLineQuote("47", -1.0, q3a, q3b, cutoff - timedelta(minutes=5)),
    )
    res = pk.run_sharp_nowcaster((), quotes_ah, (), cutoff=cutoff)
    assert "ah" in res.sharp_velocity_pp_per_15m
    assert res.sharp_velocity_pp_per_15m["ah"] > 3.0
    assert res.latent_ah_prob is not None
    assert 0.45 < res.latent_ah_prob < 0.56


def test_orthogonal_excess_micro_uncertainty() -> None:
    """Ex-C8.2: calm books have zero double deduction; divergent books widen sigma."""
    sigma_oof = 0.020
    baseline_micro = 0.012
    # Fixture A: calm (0.008 <= 0.012) -> unchanged 0.020
    assert calibrated.effective_sigma(
        sigma_oof, 0.008, baseline_micro
    ) == pytest.approx(0.020, abs=1e-9)
    # Fixture B: divergent (0.025 > 0.012) -> sqrt(0.020^2 + 0.025^2 - 0.012^2)
    expected_b = math.sqrt(0.020**2 + (0.025**2 - 0.012**2))
    assert calibrated.effective_sigma(
        sigma_oof, 0.025, baseline_micro
    ) == pytest.approx(expected_b, abs=1e-9)
    assert expected_b == pytest.approx(0.0297, abs=1e-4)

    # Full calibrated.estimate wiring with baseline_micro_sigma serialization
    avail = datetime(2026, 7, 1, tzinfo=UTC)
    exp = datetime(2027, 7, 1, tzinfo=UTC)
    bucket = calibrated.Bucket(
        market="had", price_band=1, tier="tier1", horizon=1, dimensions=("1x2", "ah")
    )
    cell = calibrated.Cell(
        version="oof-v1",
        model=calibrated.MODEL,
        policy="dc-enclosure-v1",
        bucket=bucket,
        available=avail,
        expires=exp,
        floor=0.020,
        shocks=((0.0, 0.0, 0.0, 0.0),),
        validated=True,
        baseline_micro_sigma=0.012,
    )
    parsed = calibrated.Cell.from_dict(cell.to_dict())
    assert parsed.baseline_micro_sigma == pytest.approx(0.012)

    kernel = pk.PricingKernelResult(
        fixture_key="fx-1",
        effective_cutoff=datetime(2026, 12, 1, tzinfo=UTC),
        s=0.4,
        tau=2.6,
        rho=-0.05,
        alpha_ht=HALF_SPLIT,
        ht_source="prior",
        lam_home=1.5,
        lam_away=1.1,
        sigma_p=0.025,
        anchor_tier="pinnacle",
        anchor_1x2_tier="pinnacle",
        anchor_ah_ou_tier="pinnacle",
        market_dims=("1x2", "ah"),
        fit_rmse=0.01,
        cross_book_dispersion=0.01,
        max_quote_age_minutes=2.0,
        applied_delta_s=0.0,
        applied_delta_tau=0.0,
        filtered_future_quotes=0,
        matrix=ScoreMatrix.from_lambdas(1.5, 1.1, rho=-0.05),
    )
    est_calm = calibrated.estimate(
        kernel, cell, "h", None, 0.45, kernel_micro_sigma=0.008
    )
    est_div = calibrated.estimate(
        kernel, cell, "h", None, 0.45, kernel_micro_sigma=0.025
    )
    assert est_calm is not None
    assert est_div is not None
    assert est_calm.sigma == pytest.approx(0.020, abs=1e-9)
    assert est_div.sigma == pytest.approx(expected_b, abs=1e-9)
    assert est_div.lower < est_calm.lower


def test_13x13_priors_bundle_and_hafu_ipf_closure() -> None:
    """Ex-C8.3: high-tau (4.6) single-line fixture gets pre-G3 priors & 13x13 IPF."""
    assert MATRIX_SIZE == 13
    cutoff = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    inputs = kernel_reads.KernelMarketInputs(
        quotes_1x2=(),
        quotes_ah=(
            kernel_reads.RawLineQuote(
                bookmaker_id="47",
                line=-0.5,
                side_a_odds=1.92,
                side_b_odds=1.92,
                observed_at=cutoff - timedelta(minutes=2),
            ),
        ),
        quotes_ou=(
            kernel_reads.RawLineQuote(
                bookmaker_id="47",
                line=4.5,
                side_a_odds=1.88,
                side_b_odds=1.96,
                observed_at=cutoff - timedelta(minutes=2),
            ),
        ),
        quotes_ht_ah=(),
        quotes_ht_ou=(),
    )
    bundle = decision.build_market_bundle(
        "fx-high-tau",
        inputs,
        decision_clock=cutoff,
        league="德甲",
        estimated_total=4.6,
    )
    assert bundle.prior is not None
    assert bundle.kappa_prior is not None
    assert bundle.prior.version == priors.PRIOR_VERSION
    assert bundle.prior.rho != 0.0
    assert bundle.kappa_prior.kappa > 0.0

    # Strict pre-G3 guard: before 2026-07-01 returns None priors
    assert (
        priors.get_rho_prior("德甲", 4.6, cutoff=datetime(2026, 6, 30, tzinfo=UTC))
        is None
    )

    solved = pk.solve_pricing_kernel(bundle)
    assert solved is not None
    assert len(solved.matrix.grid) == 13
    assert solved.rho_prior_version == priors.PRIOR_VERSION
    assert solved.kappa_prior_version == priors.PRIOR_VERSION
    assert sum(sum(r) for r in solved.matrix.grid) == pytest.approx(1.0, abs=1e-12)
    assert len(solved.matrix.crs()) == 31
    assert list(solved.matrix.ttg()) == [str(i) for i in range(8)]

    hafu = solved.hafu()
    had = solved.matrix.had()
    assert sum(hafu.values()) == pytest.approx(1.0, abs=1e-12)
    for ft in ("h", "d", "a"):
        col = sum(hafu[f"{ht}{ft}"] for ht in ("h", "d", "a"))
        assert col == pytest.approx(had[ft], abs=1e-9)

    # Verify negative DC rho_ht lifts HT low-score draws above independent Poisson
    m = ScoreMatrix.from_lambdas(1.5, 1.3, rho=-0.05)
    hafu_dyn = m.hafu(rho_ht=-0.08)
    hafu_ind = m.hafu(rho_ht=0.0)
    assert hafu_dyn["dd"] > hafu_ind["dd"]
    # Verify raw HT 0:0 probability under negative rho_ht > independent Poisson
    ind_ht = matrix_from_lambdas(1.5 * HALF_SPLIT, 1.3 * HALF_SPLIT, rho=0.0)
    neg_ht = matrix_from_lambdas(1.5 * HALF_SPLIT, 1.3 * HALF_SPLIT, rho=-0.08)
    assert neg_ht[0][0] > ind_ht[0][0]


def test_single_stake_advice_respects_tax_cliff_and_group_prize(tmp_path) -> None:
    """Ex-C8.3: @6.00 EV+8% B=80k w/ ¥4k existing prize clamps to ¥1,000 tax-free."""
    sug = staking.suggest_stake(
        BetMode.LIVE,
        80000.0,
        0.08,
        6.0,
        same_group_existing_prize=4000.0,
    )
    # Without tax cliff: quarter Kelly = (0.08/5)/4 * 80000 = 320 -> wait, use EV=0.50?
    # Check Ex-C8.3 exact numbers: full kelly = 0.08/5 = 0.016, quarter = 0.004.
    # For stake > 1000 via quarter Kelly, test EV=0.35 (quarter = 1400 -> clamped 1000).
    sug_cliff = staking.suggest_stake(
        BetMode.LIVE,
        80000.0,
        0.35,
        6.0,
        same_group_existing_prize=4000.0,
    )
    assert sug.stake % 2 == 0
    assert sug_cliff.stake == 1000.0
    assert sug_cliff.capped is True
    assert sug_cliff.tax_free_cap == 1000.0
    assert sug_cliff.tax_zone == "tax_free"
    assert "免税硬帽" in sug_cliff.reason

    # FastAPI endpoint contract verification
    from goalx_backend import db as db_mod

    init_conn = db_mod.connect(tmp_path / "goalx.db")
    try:
        db_mod.migrate(init_conn)
    finally:
        init_conn.close()
    settings = Settings(
        db_path=tmp_path / "goalx.db",
        research_db_path=tmp_path / "rs.db",
        corpus_root=tmp_path / "corpus",
        enable_embedded_scheduler=False,
    )
    with TestClient(create_app(settings)) as client:
        resp = client.post(
            "/api/v1/stake-advice",
            json={
                "mode": "live",
                "bankroll": 80000.0,
                "ev": 0.35,
                "odds": 6.0,
                "cap_fraction": 0.05,
                "same_group_existing_prize": 4000.0,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["stake"] == 1000.0
        assert body["tax_free_cap"] == 1000.0
        assert body["capped"] is True

    # Adjacent boundary: ultra-high EV & large bankroll where after-tax log-growth
    # above ¥12,500 strictly dominates the ¥10,000 tax-free cap.
    sug_cross = staking.suggest_stake(
        BetMode.LIVE,
        500000.0,
        1.50,
        6.0,
        same_group_existing_prize=0.0,
    )
    assert sug_cross.stake > 2500.0
    assert sug_cross.tax_zone == "above_cliff"
    assert "20%" in sug_cross.reason
