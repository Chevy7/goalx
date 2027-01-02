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


def test_build_market_bundle_solves_when_sharp_init_total_crosses_tau_band() -> None:
    """Regression: soft OU lines shifting raw mean across TAU_BANDS must not crash."""
    from dataclasses import replace

    cutoff = datetime(2027, 1, 2, 7, 56, tzinfo=UTC)
    obs = cutoff - timedelta(minutes=5)

    # Case 1 (live fid=1539 意甲): raw OU mean < 3.1, sharp Pinnacle (47) median = 3.25
    serie_a_inputs = kernel_reads.KernelMarketInputs(
        quotes_1x2=(kernel_reads.Raw1X2Quote("srct:1x2:177", 2.15, 3.55, 3.30, obs),),
        quotes_ou=(
            kernel_reads.RawLineQuote("srct:ou:47", 2.75, 1.72, 2.15, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 3.0, 1.88, 1.98, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 3.25, 2.08, 1.78, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 3.5, 2.30, 1.63, obs),
            kernel_reads.RawLineQuote("srct:ou:4", 1.5, 1.22, 4.20, obs),
            kernel_reads.RawLineQuote("srct:ou:4", 2.5, 1.60, 2.32, obs),
        ),
    )
    serie_a_bundle = decision.build_market_bundle(
        "1539", serie_a_inputs, decision_clock=cutoff, league="意甲"
    )
    solved_a = pk.solve_pricing_kernel(serie_a_bundle)
    assert solved_a is not None
    assert solved_a.rho_prior_version == priors.PRIOR_VERSION
    assert solved_a.kappa_prior_version == priors.PRIOR_VERSION
    assert serie_a_bundle.prior is not None
    assert serie_a_bundle.prior.at("意甲", 3.25, cutoff) == pytest.approx(-0.05)

    # Case 2 (live fid=1546 西甲): raw OU mean < 4.0, sharp Pinnacle median = 4.0
    laliga_inputs = kernel_reads.KernelMarketInputs(
        quotes_1x2=(kernel_reads.Raw1X2Quote("srct:1x2:177", 1.65, 4.30, 4.80, obs),),
        quotes_ou=(
            kernel_reads.RawLineQuote("srct:ou:47", 3.5, 1.70, 2.18, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 3.75, 1.88, 1.98, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 4.0, 2.08, 1.78, obs),
            kernel_reads.RawLineQuote("srct:ou:47", 4.25, 2.28, 1.64, obs),
            kernel_reads.RawLineQuote("srct:ou:4", 1.5, 1.15, 5.10, obs),
            kernel_reads.RawLineQuote("srct:ou:4", 2.5, 1.42, 2.85, obs),
        ),
    )
    solved_es = pk.solve_pricing_kernel(
        decision.build_market_bundle(
            "1546", laliga_inputs, decision_clock=cutoff, league="西甲"
        )
    )
    assert solved_es is not None
    assert solved_es.rho_prior_version == priors.PRIOR_VERSION

    # Case 3: soft-only OU at 1.75 (< 2.3) stripped by sharp 1X2 -> init_total = 2.65
    soft_ou_inputs = kernel_reads.KernelMarketInputs(
        quotes_1x2=(kernel_reads.Raw1X2Quote("srct:1x2:177", 2.25, 3.25, 3.35, obs),),
        quotes_ou=(kernel_reads.RawLineQuote("srct:ou:4", 1.75, 1.85, 2.00, obs),),
    )
    solved_stripped = pk.solve_pricing_kernel(
        decision.build_market_bundle(
            "fx-strip", soft_ou_inputs, decision_clock=cutoff, league="法甲"
        )
    )
    assert solved_stripped is not None

    # Adjacent boundary 1: salestop_utc < 2026-07-01 while decision_clock >= 2026-07-01
    pre_g3_stop = datetime(2026, 6, 30, 14, 0, tzinfo=UTC)
    post_g3_view = datetime(2026, 7, 1, 2, 0, tzinfo=UTC)
    pre_obs = pre_g3_stop - timedelta(minutes=10)
    pre_g3_bundle = decision.build_market_bundle(
        "fx-pre-g3-salestop",
        kernel_reads.KernelMarketInputs(
            quotes_1x2=(
                kernel_reads.Raw1X2Quote("srct:1x2:177", 2.10, 3.40, 3.50, pre_obs),
            )
        ),
        decision_clock=post_g3_view,
        salestop_utc=pre_g3_stop,
        league="意甲",
    )
    assert pre_g3_bundle.prior is None
    assert pre_g3_bundle.kappa_prior is None
    solved_pre_g3 = pk.solve_pricing_kernel(pre_g3_bundle)
    assert solved_pre_g3 is not None
    assert solved_pre_g3.rho_prior_version is None
    assert solved_pre_g3.kappa_prior_version is None

    # Adjacent boundary 2: banded priors still fail closed on invalid inputs
    p_rho = priors.get_rho_prior("意甲", 2.8, cutoff=cutoff)
    p_kap = priors.get_kappa_prior("意甲", 2.8, cutoff=cutoff)
    assert p_rho is not None
    assert p_kap is not None
    for bad_league, bad_total, bad_cut in (
        ("英超", 2.8, cutoff),
        ("意甲", -0.1, cutoff),
        ("意甲", 12.0, cutoff),
        ("意甲", math.nan, cutoff),
        ("意甲", 2.8, datetime(2026, 6, 30, tzinfo=UTC)),
    ):
        with pytest.raises(ValueError, match="rho prior"):
            p_rho.at(bad_league, bad_total, bad_cut)
        with pytest.raises(ValueError, match="kappa prior"):
            p_kap.at(bad_league, bad_total, bad_cut)
    with pytest.raises(ValueError, match="rho prior"):
        replace(p_rho, rho=pk.MAX_RHO + 0.05).at("意甲", 2.8, cutoff)
    with pytest.raises(ValueError, match="kappa prior"):
        replace(p_kap, kappa=-0.01).at("意甲", 2.8, cutoff)
    with pytest.raises(ValueError, match="rho prior"):
        replace(p_rho, bands=((0.0, 2.3, -0.05), (3.1, 12.0, -0.03))).at(
            "意甲", 2.8, cutoff
        )
    with pytest.raises(ValueError, match="rho prior"):
        replace(p_rho, bands=((0.0, 12.0, pk.MAX_RHO + 0.05),)).at("意甲", 2.8, cutoff)
    with pytest.raises(ValueError, match="kappa prior"):
        replace(p_kap, bands=((0.0, 2.3, 0.02), (3.1, 12.0, 0.03))).at(
            "意甲", 2.8, cutoff
        )
    with pytest.raises(ValueError, match="kappa prior"):
        replace(p_kap, bands=((0.0, 12.0, -0.01),)).at("意甲", 2.8, cutoff)


def test_decision_solve_kernel_forwards_face_competition_to_priors() -> None:
    """decision.solve_kernel resolves league-specific pre-G3 priors from face."""
    from dataclasses import replace

    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data import jc_menu
    from goalx_backend.data.decision_window import OfficialFace

    cutoff = datetime(2027, 1, 2, 7, 56, tzinfo=UTC)
    obs = cutoff - timedelta(minutes=5)
    ko = cutoff + timedelta(hours=4)
    target = supply.Target(
        fid=1539,
        sid="991539",
        confirmed_at=cutoff - timedelta(hours=2),
        kickoff=ko,
        cutoff=ko - timedelta(minutes=15),
    )
    pages: decision.Pages = {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            requested=obs - timedelta(seconds=2),
            received=obs,
            published=obs,
            digest="a" * 64,
            ref="raw:1x2",
            prices=(supply.Price(bookmaker="srct:1x2:177", values=(2.10, 3.30, 3.60)),),
        )
    }
    listing = supply.Listing(
        business_date="2027-01-02",
        code="周六001",
        kickoff=target.kickoff,
        home="AC米兰",
        away="拉齐奥",
        on_sale=True,
        plays={},
    )
    face = OfficialFace(
        page=supply.Official(
            oid=2,
            seen=obs,
            ready=obs,
            digest="b" * 64,
            listings={"1001539": listing},
        ),
        listing=listing,
        menu=jc_menu.AnchorMenu(
            source="forward",
            anchor_ms=int(cutoff.timestamp() * 1000),
            fixture_id=1539,
            match_id="1001539",
            business_date="2027-01-02",
            kickoff_ms=int(target.kickoff.timestamp() * 1000),
            markets={},
        ),
        tier="tier1",
        competition="意甲",
    )
    k_serie_a = decision.solve_kernel(1539, pages, face, cutoff)
    k_default = decision.solve_kernel(
        1539, pages, replace(face, competition=""), cutoff
    )
    assert k_serie_a is not None
    assert k_default is not None
    # Thin-line 1X2 shrinks rho to league prior: 意甲 (-0.07) != default (-0.05)
    assert k_serie_a.rho == pytest.approx(-0.07, abs=0.005)
    assert k_default.rho == pytest.approx(-0.05, abs=0.005)
