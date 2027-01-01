"""Tests for Ticket 04: clock-policy decoupling (G1=Option A) and steam lag."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from goalx_backend.betting.pricing_gate import (
    SelectionCandidate,
    evaluate_selection_admission,
)

CUT = datetime(2026, 12, 31, 9, 30, tzinfo=UTC)  # 17:30 CST
SALESTOP = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)  # 18:00 CST
PUBLISHED_2_5H_AGO = CUT - timedelta(hours=2, minutes=30)  # 15:00 CST


def _make_candidate(
    *,
    fixture_id: str = "fx-alpha",
    odds: float = 2.10,
    p_point: float = 0.524,
    sigma_p: float = 0.02,
    decision_clock: datetime = CUT,
    quote_observed_at: datetime = PUBLISHED_2_5H_AGO,
    salestop_utc: datetime | None = SALESTOP,
    sharp_quote_age_minutes: float = 1.0,
    sharp_prob_drift: float | None = 0.042,
    jc_repriced: bool = False,
    synchronous_sharp_count: int = 3,
    sharp_velocity_pp_per_15m: float | None = 4.2,
    confirmed_age_seconds: float | None = 120.0,
    use_confirmed_menu_policy: bool = True,
) -> SelectionCandidate:
    return SelectionCandidate(
        fixture_id=fixture_id,
        market_code="had",
        selection_code="h",
        odds=odds,
        p_point=p_point,
        sigma_p=sigma_p,
        decision_clock=decision_clock,
        quote_observed_at=quote_observed_at,
        salestop_utc=salestop_utc,
        sharp_quote_age_minutes=sharp_quote_age_minutes,
        anchor_tier="pinnacle",
        is_open=True,
        identity_confirmed=True,
        sharp_prob_drift=sharp_prob_drift,
        jc_repriced=jc_repriced,
        synchronous_sharp_count=synchronous_sharp_count,
        sharp_velocity_pp_per_15m=sharp_velocity_pp_per_15m,
        confirmed_age_seconds=confirmed_age_seconds,
        use_confirmed_menu_policy=use_confirmed_menu_policy,
    )


def test_ex_e4_positive_steam_lag_admitted_with_unchanged_published_at() -> None:
    cand = _make_candidate()
    dec = evaluate_selection_admission(cand, k=1.5)
    assert dec.admitted is True
    assert dec.reason_codes == ()
    assert "stale_source_change" not in dec.reason_codes
    assert dec.ev_lower > 0.0
    assert dec.adverse_selection_flag is False
    assert dec.positive_steam_lag is True
    assert dec.steam_lag_note is not None
    assert "3" in dec.steam_lag_note


def test_ex_e4_adverse_drift_and_velocity_hard_rejected() -> None:
    # Ex-E4 Match B: sharp drift -4.0pp while JC unchanged -> hard reject
    bad_drift = _make_candidate(
        fixture_id="fx-beta",
        sharp_prob_drift=-0.04,
        sharp_velocity_pp_per_15m=0.0,
        synchronous_sharp_count=0,
    )
    dec_drift = evaluate_selection_admission(bad_drift, k=1.5)
    assert dec_drift.admitted is False
    assert dec_drift.adverse_selection_flag is True
    assert "adverse_selection_stale_trap" in dec_drift.reason_codes
    assert dec_drift.positive_steam_lag is False
    assert dec_drift.steam_lag_note is None

    # Velocity-only adverse move (-3.5pp/15m) with drift=None
    bad_vel = _make_candidate(
        fixture_id="fx-beta-vel",
        sharp_prob_drift=None,
        sharp_velocity_pp_per_15m=-3.5,
        synchronous_sharp_count=2,
    )
    dec_vel = evaluate_selection_admission(bad_vel, k=1.5)
    assert dec_vel.admitted is False
    assert dec_vel.adverse_selection_flag is True
    assert dec_vel.reason_codes.count("adverse_selection_stale_trap") == 1
    assert dec_vel.positive_steam_lag is False

    # Already repriced JC quote does NOT trigger stale adverse trap
    repriced = _make_candidate(
        fixture_id="fx-repriced",
        sharp_prob_drift=-0.04,
        sharp_velocity_pp_per_15m=-3.5,
        jc_repriced=True,
    )
    dec_repriced = evaluate_selection_admission(repriced, k=1.5)
    assert dec_repriced.admitted is True
    assert dec_repriced.adverse_selection_flag is False
    assert dec_repriced.positive_steam_lag is False


def test_ex_e4_confirmation_freshness_boundaries_and_missing() -> None:
    stale_10m = _make_candidate(confirmed_age_seconds=600.0)
    dec_10m = evaluate_selection_admission(stale_10m, k=1.5)
    assert dec_10m.admitted is False
    assert "stale_confirmation" in dec_10m.reason_codes
    assert dec_10m.positive_steam_lag is False

    just_over = _make_candidate(confirmed_age_seconds=360.1)
    assert (
        "stale_confirmation"
        in evaluate_selection_admission(just_over, k=1.5).reason_codes
    )

    exact_limit = _make_candidate(confirmed_age_seconds=360.0)
    dec_exact = evaluate_selection_admission(exact_limit, k=1.5)
    assert dec_exact.admitted is True
    assert dec_exact.positive_steam_lag is True

    negative_age = _make_candidate(confirmed_age_seconds=-1.0)
    assert (
        "stale_confirmation"
        in evaluate_selection_admission(negative_age, k=1.5).reason_codes
    )

    missing = _make_candidate(confirmed_age_seconds=None)
    dec_missing = evaluate_selection_admission(missing, k=1.5)
    assert dec_missing.admitted is False
    assert "confirmation_unknown" in dec_missing.reason_codes

    nan_vel = _make_candidate(sharp_velocity_pp_per_15m=float("nan"))
    assert (
        "velocity_invalid" in evaluate_selection_admission(nan_vel, k=1.5).reason_codes
    )


def test_ex_e4_steam_lag_conditions_and_strict_backward_compat() -> None:
    # Velocity-only positive trigger (drift=None, sync=2, vel=+1.5)
    vel_only = _make_candidate(
        sharp_prob_drift=None,
        synchronous_sharp_count=2,
        sharp_velocity_pp_per_15m=1.5,
    )
    dec_vel_only = evaluate_selection_admission(vel_only, k=1.5)
    assert dec_vel_only.admitted is True
    assert dec_vel_only.positive_steam_lag is True

    # Drift-only positive trigger (vel=None, sync=2, drift=+0.01)
    drift_only = _make_candidate(
        sharp_prob_drift=0.01,
        synchronous_sharp_count=2,
        sharp_velocity_pp_per_15m=None,
    )
    dec_drift_only = evaluate_selection_admission(drift_only, k=1.5)
    assert dec_drift_only.admitted is True
    assert dec_drift_only.positive_steam_lag is True

    # Outside mainstream low-FLB odds band -> admitted but not flagged
    low_odds = _make_candidate(odds=1.25, p_point=0.90, sigma_p=0.01)
    dec_low = evaluate_selection_admission(low_odds, k=1.5)
    assert dec_low.admitted is True
    assert dec_low.positive_steam_lag is False

    high_odds = _make_candidate(odds=5.00, p_point=0.26, sigma_p=0.01)
    dec_high = evaluate_selection_admission(high_odds, k=1.5)
    assert dec_high.admitted is True
    assert dec_high.positive_steam_lag is False

    # Only 1 synchronous sharp book -> admitted but not flagged
    single_sharp = _make_candidate(synchronous_sharp_count=1)
    assert evaluate_selection_admission(single_sharp, k=1.5).positive_steam_lag is False

    # Legacy strict caller (use_confirmed_menu_policy=False): ignores confirmed_age
    # and does not emit positive_steam_lag
    legacy = SelectionCandidate(
        fixture_id="fx-legacy",
        market_code="had",
        selection_code="h",
        odds=2.10,
        p_point=0.524,
        sigma_p=0.02,
        decision_clock=CUT,
        quote_observed_at=PUBLISHED_2_5H_AGO,
        salestop_utc=SALESTOP,
        sharp_quote_age_minutes=1.0,
    )
    dec_legacy = evaluate_selection_admission(legacy, k=1.5)
    assert dec_legacy.admitted is True
    assert dec_legacy.positive_steam_lag is False
    assert dec_legacy.steam_lag_note is None


def test_decision_evidence_and_reference_nowcast_wiring() -> None:
    from goalx_backend.betting import decision, saleable
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.modelling.pricing_kernel import (
        PricingKernelResult,
        SharpNowcastResult,
    )
    from goalx_backend.modelling.score_matrix import ScoreMatrix

    ms = int(CUT.timestamp() * 1000)
    # 6-arg legacy positional call still works with safe defaults
    plain = saleable.DecisionEvidence(ms + 60_000, ms, False, ms, ms, ms)
    assert plain.synchronous_sharp_count == 0
    assert plain.sharp_velocity_pp_per_15m is None
    assert plain.positive_steam_lag is False

    # Nowcast-enriched DecisionEvidence
    enriched = saleable.DecisionEvidence(
        ms + 60_000,
        ms,
        False,
        ms,
        ms,
        ms,
        synchronous_sharp_count=3,
        sharp_velocity_pp_per_15m=3.2,
        positive_steam_lag=True,
    )
    assert enriched.synchronous_sharp_count == 3
    assert enriched.sharp_velocity_pp_per_15m == 3.2
    assert enriched.positive_steam_lag is True

    # Reference wires sharp velocity and adverse/positive steam lag
    mat = ScoreMatrix.from_lambdas(1.25, 1.25)
    nowcast_up = SharpNowcastResult(
        latent_prob_1x2={"h": 0.52, "d": 0.26, "a": 0.22},
        latent_ah_prob=None,
        latent_ou_prob=None,
        sharp_velocity_pp_per_15m={"1x2_h": 2.4, "1x2_d": -0.8, "1x2_a": -1.6},
        max_abs_velocity_pp_per_15m=2.4,
        synchronous_sharp_count=3,
        active_sharp_families=("pinnacle", "crown", "sbobet"),
        filtered_future_quotes=0,
    )
    nowcast_down = SharpNowcastResult(
        latent_prob_1x2={"h": 0.44, "d": 0.28, "a": 0.28},
        latent_ah_prob=None,
        latent_ou_prob=None,
        sharp_velocity_pp_per_15m={"1x2_h": -3.5, "1x2_d": 1.5, "1x2_a": 2.0},
        max_abs_velocity_pp_per_15m=3.5,
        synchronous_sharp_count=3,
        active_sharp_families=("pinnacle", "crown", "sbobet"),
        filtered_future_quotes=0,
    )
    dummy_kernel_up = PricingKernelResult(
        fixture_key="1",
        effective_cutoff=CUT,
        s=0.0,
        tau=2.5,
        rho=0.0,
        alpha_ht=0.45,
        ht_source="prior",
        lam_home=1.25,
        lam_away=1.25,
        sigma_p=0.02,
        anchor_tier="pinnacle",
        anchor_1x2_tier="pinnacle",
        anchor_ah_ou_tier="none",
        market_dims=("1x2",),
        fit_rmse=0.0,
        cross_book_dispersion=0.0,
        max_quote_age_minutes=1.0,
        applied_delta_s=0.0,
        applied_delta_tau=0.0,
        filtered_future_quotes=0,
        matrix=mat,
        nowcast=nowcast_up,
    )
    from dataclasses import replace

    dummy_kernel_down = replace(dummy_kernel_up, nowcast=nowcast_down)
    play = supply.Play(
        change=PUBLISHED_2_5H_AGO,
        closes=SALESTOP,
        status="Selling",
        single=True,
        parlay=True,
        prices={"h": 2.10, "d": 3.40, "a": 3.50},
        line=None,
    )
    listing = supply.Listing(
        kickoff=SALESTOP + timedelta(hours=1),
        business_date="2026-12-31",
        code="周四001",
        on_sale=True,
        home="A",
        away="B",
        plays={"had": play},
    )
    ref_up = decision.Reference(
        pages={},
        kernel=dummy_kernel_up,
        previous=None,
        previous_pages={},
        prior_listing=listing,
    )
    assert ref_up.sharp_velocity("had", "h") == 2.4
    assert ref_up.sharp_velocity("hhad", "h") is None
    assert ref_up.positive_steam_lag("had", "h", play, 2.10) is True
    assert ref_up.positive_steam_lag("had", "h", play, 1.20) is False

    ref_down = decision.Reference(
        pages={},
        kernel=dummy_kernel_down,
        previous=None,
        previous_pages={},
        prior_listing=listing,
    )
    assert ref_down.sharp_velocity("had", "h") == -3.5
    assert ref_down.positive_steam_lag("had", "h", play, 2.10) is False

    # Verify adverse() catches velocity <= -3.0 when previous kernel is present
    # even if static de-vigged probability drift is small (0.0).
    from unittest.mock import patch

    from goalx_backend.modelling.pricing_kernel import MarketIdentifiabilityVerdict

    ok_verdict = MarketIdentifiabilityVerdict(
        True, "ok", 1, None, 0.0, 1.0, 1, "pinnacle"
    )
    ref_adv = decision.Reference(
        pages={},
        kernel=dummy_kernel_down,
        previous=dummy_kernel_up,
        previous_pages={},
        prior_listing=listing,
    )
    with patch.object(PricingKernelResult, "verdict", return_value=ok_verdict):
        assert ref_adv.adverse("had", "h", play, None) is True
        # Repriced higher odds is no longer a stale adverse trap
        play_up = play.model_copy(update={"prices": {"h": 2.30, "d": 3.40, "a": 3.50}})
        assert ref_adv.adverse("had", "h", play_up, None) is False
        # Calm velocity with zero drift is not adverse
        ref_calm = decision.Reference(
            pages={},
            kernel=dummy_kernel_up,
            previous=dummy_kernel_up,
            previous_pages={},
            prior_listing=listing,
        )
        assert ref_calm.adverse("had", "h", play, None) is False


def _build_synthetic_window(
    cut: datetime,
    fixtures_spec: list[
        tuple[int, float, datetime, datetime, tuple[float, float, float]]
    ],
):
    from goalx_backend.data import decision_supply as supply
    from goalx_backend.data import decision_window, jc_calculator, jc_menu

    cut_ms = int(cut.timestamp() * 1000)
    faces: dict[int, decision_window.OfficialFace] = {}
    pages: dict[int, dict[supply.Market, supply.Page]] = {}
    for fid, home_odds, changed, seen, sharp_1x2 in fixtures_spec:
        kickoff = cut + timedelta(hours=3)
        changed_ms = int(changed.timestamp() * 1000)
        seen_ms = int(seen.timestamp() * 1000)
        prices = {"h": home_odds, "d": 3.40, "a": 3.60}
        play = supply.Play(
            change=changed,
            closes=kickoff,
            status=jc_calculator.POOL_STATUS_SELLING,
            single=True,
            parlay=True,
            prices=prices,
            line=None,
        )
        market = jc_menu.MarketMenu(
            market_code="had",
            prices=prices,
            goal_line=None,
            sale_state="on_sale",
            single_eligible=True,
            parlay_eligible=True,
            pool_status=jc_calculator.POOL_STATUS_SELLING,
            published_at=changed_ms,
            last_seen_at=seen_ms,
            locally_visible=True,
            confirmations=1,
            confirmed_from=changed_ms,
            content_hashes=("a" * 64,),
            gone_seen_at=None,
            stopped_seen_at=None,
        )
        mid = f"m{fid}"
        listing = supply.Listing(
            kickoff=kickoff,
            business_date=cut.date().isoformat(),
            code=f"周四{fid % 1000:03d}",
            on_sale=True,
            home=f"H{fid}",
            away=f"A{fid}",
            plays={"had": play},
        )
        official = supply.Official(
            oid=fid,
            seen=seen,
            ready=cut,
            digest="a" * 64,
            listings={mid: listing},
        )
        menu = jc_menu.AnchorMenu(
            fixture_id=fid,
            match_id=mid,
            business_date=cut.date().isoformat(),
            kickoff_ms=int(kickoff.timestamp() * 1000),
            anchor_ms=cut_ms,
            source="sporttery",
            markets={"had": market},
            parlay_formulas={"had": frozenset({"2x1"})},
        )
        faces[fid] = decision_window.OfficialFace(official, listing, menu, "tier1")
        ref_page = supply.Page(
            target=supply.Target(
                fid=fid,
                sid=f"s{fid}",
                confirmed_at=changed,
                kickoff=kickoff,
                cutoff=kickoff - timedelta(minutes=5),
            ),
            market="1x2",
            requested=seen,
            received=seen,
            published=seen,
            digest="b" * 64,
            ref=f"ref/{fid}",
            prices=(supply.Price(bookmaker="177", values=sharp_1x2),),
        )
        pages[fid] = {"1x2": ref_page}
    return decision_window.DecisionWindow(pages=pages, faces=faces)


def _seed_v2_reopen_settings(tmp_path):
    from goalx_backend import storage_schemas
    from goalx_backend.config import Settings
    from goalx_backend.storage_layout import StorageLayout

    state_root = tmp_path / "state"
    corpus_root = tmp_path / "lake"
    layout = StorageLayout(state_root=state_root, lake_root=corpus_root)
    storage_schemas.init_storage_v2(layout)
    return Settings(
        state_root=state_root,
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=corpus_root,
    )


def _make_multiweek_windows(
    *, weeks: int, pairs_per_week: list[int], strict_fresh: bool = False
):
    """Build synthetic forward windows across ``weeks`` distinct ISO weeks."""
    windows = []
    steam_fids: set[int] = set()
    fid_seq = 1000
    base_monday = datetime(2026, 10, 5, 9, 30, tzinfo=UTC)  # 2026-W41
    for w in range(weeks):
        cut = base_monday + timedelta(weeks=w)
        seen = cut - timedelta(minutes=2)
        changed = seen if strict_fresh else cut - timedelta(hours=2, minutes=30)
        n_pairs = pairs_per_week[w]
        entry_specs = []
        followup_specs = []
        for p in range(n_pairs):
            fa = fid_seq
            fb = fid_seq + 1
            fid_seq += 2
            entry_specs.append((fa, 2.10, changed, seen, (2.00, 3.40, 3.60)))
            entry_specs.append((fb, 2.10, changed, seen, (2.00, 3.40, 3.60)))
            if p == 0:
                steam_fids.add(fa)
            # Follow-up cut 10m later: sharp moves favorably on even p, adversely on odd
            f_cut = cut + timedelta(minutes=10)
            f_seen = f_cut - timedelta(minutes=1)
            f_odds = 1.95 if p % 2 == 0 else 2.10
            # Even p repriced after entry cut yet >5m before f_cut (so strict=0!)
            f_changed = cut + timedelta(minutes=4) if p % 2 == 0 else changed
            f_sharp = (1.88, 3.55, 3.90) if p % 2 == 0 else (2.25, 3.30, 3.30)
            followup_specs.append((fa, f_odds, f_changed, f_seen, f_sharp))
            followup_specs.append((fb, 2.10, changed, f_seen, (1.92, 3.50, 3.80)))
        windows.append((cut, _build_synthetic_window(cut, entry_specs)))
        f_cut = cut + timedelta(minutes=10)
        windows.append((f_cut, _build_synthetic_window(f_cut, followup_specs)))
    return windows, steam_fids


def test_reopen_gate_g1_option_a_decouples_gate_3_from_strict_deadlock(
    tmp_path,
) -> None:
    import json
    from unittest.mock import patch

    from goalx_backend import cli
    from goalx_backend.betting import saleable
    from goalx_backend.data import decision_window
    from goalx_backend.evaluation import reopen_gate

    settings = _seed_v2_reopen_settings(tmp_path)
    # 8 ISO weeks, 4*7 + 4*6 = 52 disjoint entry pairs (strict=0, challenger>=52)
    windows, steam_fids = _make_multiweek_windows(
        weeks=8, pairs_per_week=[7, 7, 7, 7, 6, 6, 6, 6], strict_fresh=False
    )

    def fake_evidence(cut, fid, face, ref_pages, prior_window):
        market = face.menu.market("had")
        assert market is not None
        seen_ms = int(face.page.seen.timestamp() * 1000)
        return saleable.DecisionEvidence(
            stop_ms=int(face.stop("had").timestamp() * 1000),
            reference_ms=seen_ms,
            adverse=False,
            ready_ms=int(cut.timestamp() * 1000),
            received_ms=seen_ms,
            confirmed_ms=seen_ms,
            synchronous_sharp_count=3 if fid in steam_fids else 0,
            sharp_velocity_pp_per_15m=2.8 if fid in steam_fids else 0.0,
            positive_steam_lag=fid in steam_fids,
        )

    fake_facts = {
        "official_cuts": len(windows),
        "srct_decision_observations": len(windows) * 2,
        "windows": windows,
    }
    with (
        patch.object(
            decision_window, "forward_grade_a_window_facts", return_value=fake_facts
        ),
        patch.object(decision_window, "read_window", return_value=None),
        patch.object(reopen_gate, "_build_had_evidence", side_effect=fake_evidence),
    ):
        report = reopen_gate.evaluate_reopen_gate(
            settings=settings, now=datetime(2026, 12, 31, 9, 30, tzinfo=UTC)
        )
        out_file = tmp_path / "reopen_g1.json"
        with patch.object(reopen_gate, "get_settings", return_value=settings):
            rc = cli.main(["quant-audit", "reopen-gate", "--out", str(out_file)])

    assert rc == 0
    cli_payload = json.loads(out_file.read_text(encoding="utf-8"))

    # Red lines strictly preserved
    assert report["g2_active_policy"] == "strict_change_5m"
    assert report["g3_holdout_status"] == "sealed_zero_touch"
    assert report["live_bankroll_cny"] == 0.0
    assert cli_payload["g2_active_policy"] == "strict_change_5m"

    gates = report["gates"]
    g2 = gates["gate_2_forward_grade_a_supply"]
    g3 = gates["gate_3_clock_policy_paired_evidence"]
    assert g2["passed"] is False
    assert g2["strict_supply"]["disjoint_tickets"] < 50
    assert g3["challenger"]["iso_week_count"] == 8
    assert g3["challenger"]["disjoint_tickets"] >= 52

    # G1 = Option A: NO deadlock on gate_2_not_passed or unevaluated placeholder
    assert "gate_2_not_passed" not in g3["blockers"]
    assert "paired_clv_adverse_selection_unevaluated" not in g3["blockers"]
    assert "human_g2_readjudication_pending" in g3["blockers"]
    assert g3["passed"] is False  # Human sign-off still mandatory!

    pe = g3["paired_evaluation"]
    assert pe["challenger_sample_ready"] is True
    assert pe["ready_for_human_g2_signoff"] is True
    assert pe["challenger_conditional_reprice_rate"] is not None
    assert 0.0 <= pe["challenger_conditional_reprice_rate"] <= 1.0
    assert pe["challenger_clv_mean"] is not None
    assert pe["strict_clv_mean"] is None
    assert pe["adverse_selection_rate_challenger"] is not None
    assert 0.0 <= pe["adverse_selection_rate_challenger"] <= 1.0
    assert pe["adverse_selection_rate_strict"] is None
    assert pe["adverse_selection_diff"] is None
    assert pe["positive_steam_lag_admitted"] > 0
    assert (
        cli_payload["gates"]["gate_3_clock_policy_paired_evidence"][
            "paired_evaluation"
        ]["ready_for_human_g2_signoff"]
        is True
    )


def test_reopen_gate_g1_option_a_below_threshold_stays_unready(tmp_path) -> None:
    from unittest.mock import patch

    from goalx_backend.betting import saleable
    from goalx_backend.data import decision_window
    from goalx_backend.evaluation import reopen_gate

    settings = _seed_v2_reopen_settings(tmp_path)

    def fake_evidence(cut, fid, face, ref_pages, prior_window):
        seen_ms = int(face.page.seen.timestamp() * 1000)
        return saleable.DecisionEvidence(
            stop_ms=int(face.stop("had").timestamp() * 1000),
            reference_ms=seen_ms,
            adverse=False,
            ready_ms=int(cut.timestamp() * 1000),
            received_ms=seen_ms,
            confirmed_ms=seen_ms,
        )

    for weeks, pairs_per_week, expected_blocker in (
        # 7 ISO weeks, 56 disjoint pairs -> short of 8 ISO weeks
        (7, [8, 8, 8, 8, 8, 8, 8], "challenger_iso_weeks=7<8"),
        # 8 ISO weeks, 49 disjoint pairs -> short of 50 disjoint tickets
        (8, [7, 6, 6, 6, 6, 6, 6, 6], "challenger_disjoint_tickets=49<50"),
    ):
        windows, _ = _make_multiweek_windows(
            weeks=weeks, pairs_per_week=pairs_per_week, strict_fresh=False
        )
        fake_facts = {
            "official_cuts": len(windows),
            "srct_decision_observations": len(windows) * 2,
            "windows": windows,
        }
        with (
            patch.object(
                decision_window,
                "forward_grade_a_window_facts",
                return_value=fake_facts,
            ),
            patch.object(decision_window, "read_window", return_value=None),
            patch.object(reopen_gate, "_build_had_evidence", side_effect=fake_evidence),
        ):
            report = reopen_gate.evaluate_reopen_gate(
                settings=settings, now=datetime(2026, 12, 31, 9, 30, tzinfo=UTC)
            )

        g3 = report["gates"]["gate_3_clock_policy_paired_evidence"]
        assert "gate_2_not_passed" not in g3["blockers"]
        assert "paired_clv_adverse_selection_unevaluated" in g3["blockers"]
        assert "human_g2_readjudication_pending" in g3["blockers"]
        assert g3["paired_evaluation"]["challenger_sample_ready"] is False
        assert g3["paired_evaluation"]["ready_for_human_g2_signoff"] is False
        assert any(expected_blocker in b for b in g3["blockers"])


def test_reopen_gate_g1_paired_diff_when_both_policies_admit() -> None:
    from unittest.mock import patch

    from goalx_backend.betting import saleable
    from goalx_backend.evaluation import reopen_gate
    from goalx_backend.odds_math import shin_implied

    cut = datetime(2026, 12, 31, 9, 30, tzinfo=UTC)
    f_cut = cut + timedelta(minutes=10)
    seen = cut - timedelta(minutes=2)
    f_seen = f_cut - timedelta(minutes=1)
    # Pair (10, 11) is fresh (both strict & challenger admit);
    # Pair (12, 13) is stale source (only challenger admits).
    stale_changed = cut - timedelta(hours=2)
    entry_sharp = (2.00, 3.40, 3.60)
    good_close = (1.90, 3.55, 3.85)  # sharp home prob rose -> CLV positive, not adverse
    bad_close = (2.25, 3.30, 3.30)  # sharp home prob fell -> adverse
    w_entry = _build_synthetic_window(
        cut,
        [
            (10, 2.10, seen, seen, entry_sharp),
            (11, 2.10, seen, seen, entry_sharp),
            (12, 2.10, stale_changed, seen, entry_sharp),
            (13, 2.10, stale_changed, seen, entry_sharp),
        ],
    )
    w_close = _build_synthetic_window(
        f_cut,
        [
            (10, 2.10, seen, f_seen, good_close),
            (11, 2.10, seen, f_seen, good_close),
            (12, 2.10, stale_changed, f_seen, bad_close),
            (13, 2.10, stale_changed, f_seen, bad_close),
        ],
    )
    windows = [(cut, w_entry), (f_cut, w_close)]
    prior = {cut: None, f_cut: w_entry}

    def fake_ev(c, fid, face, ref_pages, pw):
        s_ms = int(face.page.seen.timestamp() * 1000)
        return saleable.DecisionEvidence(
            stop_ms=int(face.stop("had").timestamp() * 1000),
            reference_ms=s_ms,
            adverse=False,
            ready_ms=int(c.timestamp() * 1000),
            received_ms=s_ms,
            confirmed_ms=s_ms,
        )

    with patch.object(reopen_gate, "_build_had_evidence", side_effect=fake_ev):
        strict_res = reopen_gate._evaluate_policy_supply(
            windows, saleable.STRICT, prior_windows=prior
        )
        challenger_res = reopen_gate._evaluate_policy_supply(
            windows, saleable.CHALLENGER, prior_windows=prior
        )
        pe = reopen_gate._compute_paired_evaluation(
            strict_res, challenger_res, challenger_sample_ready=False
        )

    p_good = shin_implied(good_close)[0]
    p_bad = shin_implied(bad_close)[0]
    expected_strict_clv = round(p_good * 2.10 - 1.0, 6)
    assert pe["strict_clv_mean"] == expected_strict_clv
    assert pe["adverse_selection_rate_strict"] == 0.0
    assert pe["adverse_selection_rate_challenger"] is not None
    assert pe["adverse_selection_rate_challenger"] > 0.0
    assert pe["adverse_selection_diff"] == round(
        pe["adverse_selection_rate_challenger"] - 0.0, 6
    )
    assert pe["challenger_clv_mean"] is not None
    assert pe["challenger_clv_mean"] < pe["strict_clv_mean"]
    assert p_bad < shin_implied(entry_sharp)[0]
