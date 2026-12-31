"""Ticket 05 (Ex-E5): Cross-pool dominance, global 2x1 matching & tax-shift/hedge."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend import db as db_mod
from goalx_backend.betting.parlay_optimizer import (
    ParlayLegNode,
    check_cross_pool_dominance,
    match_global_two_leg_parlays,
)
from goalx_backend.config import Settings
from goalx_backend.db import migrate
from goalx_backend.main import create_app


def _utc(hour: int, minute: int = 0, *, day: int = 26) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


class TestCrossPoolDominance:
    """Ex-E5: Exact ¥2 base-ticket rounding cross-pool dominance comparisons."""

    def test_ex_e5_direct_had_beats_hhad_minus1_synthetic_split(self) -> None:
        result = check_cross_pool_dominance(
            fixture_id=101,
            goal_line=-1,
            direct_side="h",
            had_odds={"h": 1.72},
            hhad_odds={"h": 3.30, "d": 3.45},
            budget_yuan=100,
        )

        assert result.recommended_route == "direct"
        assert result.has_dominant_synthetic is False
        assert result.direct_net_payout == pytest.approx(172.00)
        assert result.synthetic_worst_branch_net_payout == pytest.approx(165.60)
        assert result.synthetic_best_branch_net_payout == pytest.approx(171.60)
        assert result.advantage_yuan == pytest.approx(-6.40)
        assert sum(leg.stake_yuan for leg in result.synthetic_splits) == 100
        assert all(
            leg.stake_yuan % 2 == 0 and leg.stake_yuan >= 2
            for leg in result.synthetic_splits
        )

    def test_ex_e5_hhad_minus1_synthetic_split_dominates_direct_had(self) -> None:
        result = check_cross_pool_dominance(
            fixture_id=102,
            goal_line=-1,
            direct_side="h",
            had_odds={"h": 1.72},
            hhad_odds={"h": 3.75, "d": 3.60},
            budget_yuan=100,
        )

        assert result.recommended_route == "dominant_synthetic_route"
        assert result.has_dominant_synthetic is True
        assert result.direct_net_payout == pytest.approx(172.00)
        assert result.synthetic_worst_branch_net_payout == pytest.approx(180.00)
        assert result.synthetic_best_branch_net_payout == pytest.approx(187.50)
        assert result.advantage_yuan == pytest.approx(8.00)
        split_stakes = {
            leg.selection_code: leg.stake_yuan for leg in result.synthetic_splits
        }
        assert split_stakes == {"h": 50, "d": 50}

    def test_hhad_plus1_home_direct_vs_had_home_draw_split(self) -> None:
        # HHAD(+1) h wins iff H-A >= 0 == HAD(h) U HAD(d).
        result = check_cross_pool_dominance(
            fixture_id=103,
            goal_line=1,
            direct_side="h",
            had_odds={"h": 3.60, "d": 3.50},
            hhad_odds={"h": 1.68},
            budget_yuan=100,
        )
        assert result.direct_market == "hhad"
        assert result.direct_selection == "h"
        assert result.direct_net_payout == pytest.approx(168.00)
        assert result.synthetic_worst_branch_net_payout == pytest.approx(175.00)
        assert result.recommended_route == "dominant_synthetic_route"
        assert result.has_dominant_synthetic is True

    def test_hhad_minus1_away_direct_vs_had_away_draw_split(self) -> None:
        # HHAD(-1) a wins iff H-A <= 0 == HAD(a) U HAD(d).
        result = check_cross_pool_dominance(
            fixture_id=104,
            goal_line=-1,
            direct_side="a",
            had_odds={"a": 3.10, "d": 3.20},
            hhad_odds={"a": 1.65},
            budget_yuan=100,
        )
        assert result.direct_market == "hhad"
        assert result.direct_selection == "a"
        assert result.recommended_route == "direct"
        assert result.has_dominant_synthetic is False
        assert result.direct_net_payout == pytest.approx(165.00)
        assert result.synthetic_worst_branch_net_payout < 165.00

    def test_hhad_plus1_away_vs_synthetic_hhad_away_draw_split(self) -> None:
        # HAD(a) wins iff A-H >= 1 == HHAD(+1, a) U HHAD(+1, d).
        result = check_cross_pool_dominance(
            fixture_id=105,
            goal_line=1,
            direct_side="a",
            had_odds={"a": 1.70},
            hhad_odds={"a": 3.60, "d": 3.60},
            budget_yuan=100,
        )
        assert result.direct_market == "had"
        assert result.direct_selection == "a"
        assert result.recommended_route == "dominant_synthetic_route"
        assert result.synthetic_worst_branch_net_payout == pytest.approx(180.00)

    def test_tax_cliff_penalty_uses_after_tax_payout_per_mutually_exclusive_branch(
        self,
    ) -> None:
        # Existing ¥9,200 in same tax group: B=400 stays under ¥10,000 tax-free cap.
        r_taxfree = check_cross_pool_dominance(
            fixture_id=106,
            goal_line=-1,
            direct_side="h",
            had_odds={"h": 1.72},
            hhad_odds={"h": 3.60, "d": 3.60},
            budget_yuan=400,
            same_group_existing_prize=9200.0,
        )
        # Direct: 688 (combined 9888 <= 10000); synthetic 200/200: 720 (combined 9920).
        assert r_taxfree.direct_net_payout == pytest.approx(688.00)
        assert r_taxfree.synthetic_worst_branch_net_payout == pytest.approx(720.00)
        assert r_taxfree.recommended_route == "dominant_synthetic_route"

    def test_rejects_odd_or_small_budget(self) -> None:
        with pytest.raises(ValueError, match="偶数"):
            check_cross_pool_dominance(
                fixture_id=1,
                goal_line=-1,
                direct_side="h",
                had_odds={"h": 1.72},
                hhad_odds={"h": 3.30, "d": 3.45},
                budget_yuan=99,
            )
        with pytest.raises(ValueError, match=">= 4"):
            check_cross_pool_dominance(
                fixture_id=1,
                goal_line=-1,
                direct_side="h",
                had_odds={"h": 1.72},
                hhad_odds={"h": 3.30, "d": 3.45},
                budget_yuan=2,
            )

    def test_exact_tie_prefers_direct_route(self) -> None:
        # B=100: HAD h @1.80 -> 180.00; HHAD(-1) h @3.60 / d @3.60 -> 50/50 -> 180.00
        result = check_cross_pool_dominance(
            fixture_id=107,
            goal_line=-1,
            direct_side="h",
            had_odds={"h": 1.80},
            hhad_odds={"h": 3.60, "d": 3.60},
            budget_yuan=100,
        )
        assert result.recommended_route == "direct"
        assert result.has_dominant_synthetic is False
        assert result.advantage_yuan == pytest.approx(0.0)


class TestGlobalTwoLegParlayMatching:
    """Ex-E5: Global max-weight disjoint 2x1 matching, tax-shift & hedge."""

    def test_ex_e5_tax_shift_and_sequential_hedgeable_prefers_sunday_leg(self) -> None:
        # Saturday 17:00 CST anchor -> 09:00 UTC
        leg_a = ParlayLegNode(
            leg_ref="sat_a",
            fixture_id=1,
            business_date="2026-12-26",
            home_team="Alpha",
            away_team="Beta",
            kickoff_utc=_utc(10, 0),  # 18:00 CST
            menu_batch_id="batch-1",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_hat=0.54,
            sigma_p=0.005,
            sharp_velocity_pp_per_15m=3.0,
        )
        leg_b = ParlayLegNode(
            leg_ref="sat_b",
            fixture_id=2,
            business_date="2026-12-26",
            home_team="Gamma",
            away_team="Delta",
            kickoff_utc=_utc(11, 30),  # 19:30 CST (90m after A -> NOT hedgeable)
            menu_batch_id="batch-1",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_hat=0.525,
            sigma_p=0.005,
        )
        leg_c = ParlayLegNode(
            leg_ref="sun_c",
            fixture_id=3,
            business_date="2026-12-27",
            home_team="Epsilon",
            away_team="Zeta",
            kickoff_utc=_utc(19, 0),  # 03:00 CST Sun (9h after A -> hedgeable)
            menu_batch_id="batch-1",
            market_code="had",
            selection_code="h",
            odds=2.00,
            p_hat=0.522,
            sigma_p=0.005,
        )

        # Stake ¥300, joint odds 4.0 -> gross ¥1,200.
        # Saturday exposure ¥9,200 + ¥1,200 = ¥10,400 -> dead zone (HARD BLOCKED).
        # Sunday exposure ¥0 + ¥1,200 = ¥1,200 -> tax_free!
        matches = match_global_two_leg_parlays(
            [leg_a, leg_b, leg_c],
            stake_yuan=300,
            bankroll_yuan=10_000.0,
            existing_prize_by_tax_group={"2026-12-26": 9200.0, "2026-12-27": 0.0},
        )

        assert len(matches) == 1
        m = matches[0]
        assert {m.leg_a_ref, m.leg_b_ref} == {"sat_a", "sun_c"}
        assert m.joint_tax_group == "2026-12-27"
        assert m.shifts_tax_group is True
        assert m.sequential_hedgeable is True
        assert m.leg2_lock_profit_max_no_price == pytest.approx(
            1.0 - 1.0 / 4.0, abs=1e-6
        )
        assert 60 <= m.signal_ttl_seconds < 1800
        assert m.walk_away_joint_odds_floor is not None
        assert m.walk_away_joint_odds_floor > 1.0
        assert m.expected_after_tax_log_utility_gain > 0.0

    def test_global_matching_beats_greedy_on_four_node_path_graph(self) -> None:
        # 4-node path graph A-B-C-D induced by Saturday tax-cliff exposure:
        # - (A, D) shares Saturday (9200 + 1200 = 10400 dead zone -> blocked).
        # - (B, C) is the highest single edge (0.535^2 > 0.53*0.535), stranding A & D.
        # - Global exact matching picks (A, B) + (C, D), shifting both to Sunday.
        base_ko = _utc(12, 0)
        leg_a = ParlayLegNode(
            leg_ref="A",
            fixture_id=1,
            business_date="2026-12-26",
            home_team="T1",
            away_team="T2",
            kickoff_utc=base_ko,
            menu_batch_id="m1",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.53,
            sigma_p=0.002,
        )
        leg_b = ParlayLegNode(
            leg_ref="B",
            fixture_id=2,
            business_date="2026-12-27",
            home_team="T3",
            away_team="T4",
            kickoff_utc=base_ko + timedelta(hours=4),
            menu_batch_id="m1",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.535,
            sigma_p=0.002,
        )
        leg_c = ParlayLegNode(
            leg_ref="C",
            fixture_id=3,
            business_date="2026-12-27",
            home_team="T5",
            away_team="T6",
            kickoff_utc=base_ko + timedelta(hours=5),
            menu_batch_id="m1",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.535,
            sigma_p=0.002,
        )
        leg_d = ParlayLegNode(
            leg_ref="D",
            fixture_id=4,
            business_date="2026-12-26",
            home_team="T7",
            away_team="T8",
            kickoff_utc=base_ko + timedelta(hours=1),
            menu_batch_id="m1",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.53,
            sigma_p=0.002,
        )

        # Edge (B, C) is the highest single edge; (A, D) is dead-zone blocked.
        # Greedy picks (B, C) and strands A/D; global matching picks (A, B) + (C, D).
        matches = match_global_two_leg_parlays(
            [leg_a, leg_b, leg_c, leg_d],
            stake_yuan=300,
            bankroll_yuan=20_000.0,
            existing_prize_by_tax_group={"2026-12-26": 9200.0, "2026-12-27": 0.0},
        )

        assert len(matches) == 2
        pairs = {frozenset((m.leg_a_ref, m.leg_b_ref)) for m in matches}
        assert pairs == {frozenset(("A", "B")), frozenset(("C", "D"))}
        assert all(m.shifts_tax_group is True for m in matches)
        assert all(m.joint_tax_group == "2026-12-27" for m in matches)

    def test_enforces_menu_batch_team_correlation_and_fixture_disjointness(
        self,
    ) -> None:
        ko = _utc(12, 0)
        leg_1 = ParlayLegNode(
            leg_ref="L1",
            fixture_id=10,
            business_date="2026-12-26",
            home_team="Arsenal",
            away_team="Chelsea",
            kickoff_utc=ko,
            menu_batch_id="batch-A",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
            correlation_group="north_london",
        )
        # Same team ("Arsenal") -> forbidden
        leg_same_team = ParlayLegNode(
            leg_ref="L_team",
            fixture_id=11,
            business_date="2026-12-26",
            home_team="arsenal",
            away_team="Spurs",
            kickoff_utc=ko + timedelta(hours=3),
            menu_batch_id="batch-A",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
        )
        # Different menu batch -> forbidden
        leg_diff_batch = ParlayLegNode(
            leg_ref="L_batch",
            fixture_id=12,
            business_date="2026-12-26",
            home_team="Liverpool",
            away_team="Everton",
            kickoff_utc=ko + timedelta(hours=3),
            menu_batch_id="batch-B",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
        )
        # Same correlation_group -> forbidden
        leg_same_corr = ParlayLegNode(
            leg_ref="L_corr",
            fixture_id=13,
            business_date="2026-12-26",
            home_team="Fulham",
            away_team="Brentford",
            kickoff_utc=ko + timedelta(hours=3),
            menu_batch_id="batch-A",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
            correlation_group="north_london",
        )
        # Duplicate fixture_id (different market) -> forbidden to pair with L1
        leg_same_fixture = ParlayLegNode(
            leg_ref="L_fix",
            fixture_id=10,
            business_date="2026-12-26",
            home_team="Arsenal",
            away_team="Chelsea",
            kickoff_utc=ko,
            menu_batch_id="batch-A",
            market_code="hhad",
            selection_code="h",
            goal_line=-1.0,
            odds=3.2,
            p_hat=0.40,
            sigma_p=0.002,
            correlation_group="north_london",
        )

        # Pairwise forbidden checks
        assert (
            match_global_two_leg_parlays(
                [leg_1, leg_same_team], stake_yuan=100, bankroll_yuan=10_000.0
            )
            == []
        )
        assert (
            match_global_two_leg_parlays(
                [leg_1, leg_diff_batch], stake_yuan=100, bankroll_yuan=10_000.0
            )
            == []
        )
        assert (
            match_global_two_leg_parlays(
                [leg_1, leg_same_corr], stake_yuan=100, bankroll_yuan=10_000.0
            )
            == []
        )
        assert (
            match_global_two_leg_parlays(
                [leg_1, leg_same_fixture], stake_yuan=100, bankroll_yuan=10_000.0
            )
            == []
        )
        # Combined check: leg_1 cannot pair with ANY other leg in this pool.
        combined = match_global_two_leg_parlays(
            [leg_1, leg_same_team, leg_diff_batch, leg_same_corr, leg_same_fixture],
            stake_yuan=100,
            bankroll_yuan=10_000.0,
        )
        assert all("L1" not in (m.leg_a_ref, m.leg_b_ref) for m in combined)
        assert all({m.leg_a_ref, m.leg_b_ref} != {"L_fix", "L_corr"} for m in combined)

    def test_matching_never_selects_two_parlays_sharing_a_team_or_fixture(self) -> None:
        ko = _utc(12, 0)
        # Fixture 1 (Shared vs B) can pair with Fixture 2 (C vs D) -> valid
        # Fixture 3 (Shared vs E) can pair with Fixture 4 (F vs G) -> valid
        # Both parlays contain team "Shared", so solver must pick at most ONE!
        nodes = [
            ParlayLegNode(
                leg_ref="f1",
                fixture_id=1,
                business_date="2026-12-26",
                home_team="Shared",
                away_team="B",
                kickoff_utc=ko,
                menu_batch_id="m",
                market_code="had",
                selection_code="h",
                odds=2.0,
                p_hat=0.56,
                sigma_p=0.002,
            ),
            ParlayLegNode(
                leg_ref="f2",
                fixture_id=2,
                business_date="2026-12-26",
                home_team="C",
                away_team="D",
                kickoff_utc=ko + timedelta(hours=3),
                menu_batch_id="m",
                market_code="had",
                selection_code="h",
                odds=2.0,
                p_hat=0.56,
                sigma_p=0.002,
            ),
            ParlayLegNode(
                leg_ref="f3",
                fixture_id=3,
                business_date="2026-12-26",
                home_team="Shared",
                away_team="E",
                kickoff_utc=ko,
                menu_batch_id="m",
                market_code="had",
                selection_code="h",
                odds=2.0,
                p_hat=0.57,
                sigma_p=0.002,
            ),
            ParlayLegNode(
                leg_ref="f4",
                fixture_id=4,
                business_date="2026-12-26",
                home_team="F",
                away_team="G",
                kickoff_utc=ko + timedelta(hours=3),
                menu_batch_id="m",
                market_code="had",
                selection_code="h",
                odds=2.0,
                p_hat=0.57,
                sigma_p=0.002,
            ),
        ]
        matches = match_global_two_leg_parlays(
            nodes, stake_yuan=100, bankroll_yuan=10_000.0
        )
        # Fixture pairs using team "Shared" conflict; optimal selects 1 edge.
        assert len(matches) == 1
        by_ref = {n.leg_ref: n for n in nodes}
        seen_fixtures: set[int] = set()
        seen_teams: set[str] = set()
        for m in matches:
            for ref in (m.leg_a_ref, m.leg_b_ref):
                node = by_ref[ref]
                assert node.fixture_id not in seen_fixtures
                seen_fixtures.add(node.fixture_id)
                for team in (node.home_team.lower(), node.away_team.lower()):
                    assert team not in seen_teams
                    seen_teams.add(team)

    def test_sequential_hedge_boundary_and_signal_ttl_scaling(self) -> None:
        ko = _utc(12, 0)
        base = ParlayLegNode(
            leg_ref="early",
            fixture_id=20,
            business_date="2026-12-26",
            home_team="H1",
            away_team="A1",
            kickoff_utc=ko,
            menu_batch_id="m",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
            sharp_velocity_pp_per_15m=0.0,
        )
        just_under = ParlayLegNode(
            leg_ref="under135",
            fixture_id=21,
            business_date="2026-12-26",
            home_team="H2",
            away_team="A2",
            kickoff_utc=ko + timedelta(minutes=134),
            menu_batch_id="m",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
            sharp_velocity_pp_per_15m=0.0,
        )
        exact_135 = ParlayLegNode(
            leg_ref="exact135",
            fixture_id=22,
            business_date="2026-12-26",
            home_team="H3",
            away_team="A3",
            kickoff_utc=ko + timedelta(minutes=135),
            menu_batch_id="m",
            market_code="had",
            selection_code="h",
            odds=2.5,
            p_hat=0.45,
            sigma_p=0.002,
            sharp_velocity_pp_per_15m=5.0,
        )
        res_under = match_global_two_leg_parlays(
            [base, just_under], stake_yuan=100, bankroll_yuan=10_000.0
        )
        assert len(res_under) == 1
        assert res_under[0].sequential_hedgeable is False
        assert res_under[0].leg2_lock_profit_max_no_price is None
        assert res_under[0].signal_ttl_seconds == 1800

        res_exact = match_global_two_leg_parlays(
            [base, exact_135], stake_yuan=100, bankroll_yuan=10_000.0
        )
        assert len(res_exact) == 1
        assert res_exact[0].sequential_hedgeable is True
        assert res_exact[0].leg2_lock_profit_max_no_price == pytest.approx(
            0.8, abs=1e-6
        )
        assert res_exact[0].signal_ttl_seconds < res_under[0].signal_ttl_seconds
        assert 60 <= res_exact[0].signal_ttl_seconds <= 1800

        # Extreme velocity hits lower clamp 60s
        extreme = ParlayLegNode(
            leg_ref="fast",
            fixture_id=23,
            business_date="2026-12-26",
            home_team="H4",
            away_team="A4",
            kickoff_utc=ko + timedelta(minutes=180),
            menu_batch_id="m",
            market_code="had",
            selection_code="h",
            odds=2.0,
            p_hat=0.56,
            sigma_p=0.002,
            sharp_velocity_pp_per_15m=100.0,
        )
        res_fast = match_global_two_leg_parlays(
            [base, extreme], stake_yuan=100, bankroll_yuan=10_000.0
        )
        assert res_fast[0].signal_ttl_seconds == 60


class TestParlayOptimizeApi:
    """Seam 2: Read-only POST /api/v1/bets/parlay-optimize contract tests."""

    def test_parlay_optimize_endpoint_returns_cross_pool_and_matched_parlays(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "peve05.sqlite"
        corpus_root = tmp_path / "corpus"
        corpus_root.mkdir(parents=True, exist_ok=True)
        conn = db_mod.connect(db_path)
        try:
            migrate(conn)
            conn.commit()
        finally:
            conn.close()
        app = create_app(
            settings=Settings(
                db_path=db_path,
                corpus_root=corpus_root,
                enable_embedded_scheduler=False,
                alert_macos_enabled=False,
                alert_smtp_host="",
                alert_smtp_to="",
            )
        )
        client = TestClient(app)

        resp = client.post(
            "/api/v1/bets/parlay-optimize",
            json={
                "mode": "paper",
                "stake_yuan": 300,
                "bankroll_yuan": 10000.0,
                "existing_prize_by_tax_group": {
                    "2026-12-26": 9200.0,
                    "2026-12-27": 0.0,
                },
                "legs": [
                    {
                        "leg_ref": "sat_a",
                        "fixture_id": 1,
                        "business_date": "2026-12-26",
                        "home_team": "Alpha",
                        "away_team": "Beta",
                        "kickoff_utc": "2026-12-26T10:00:00Z",
                        "menu_batch_id": "batch-1",
                        "market_code": "had",
                        "selection_code": "h",
                        "odds": 2.0,
                        "p_hat": 0.54,
                        "sigma_p": 0.005,
                        "sharp_velocity_pp_per_15m": 3.0,
                    },
                    {
                        "leg_ref": "sat_b",
                        "fixture_id": 2,
                        "business_date": "2026-12-26",
                        "home_team": "Gamma",
                        "away_team": "Delta",
                        "kickoff_utc": "2026-12-26T11:30:00Z",
                        "menu_batch_id": "batch-1",
                        "market_code": "had",
                        "selection_code": "h",
                        "odds": 2.0,
                        "p_hat": 0.525,
                        "sigma_p": 0.005,
                    },
                    {
                        "leg_ref": "sun_c",
                        "fixture_id": 3,
                        "business_date": "2026-12-27",
                        "home_team": "Epsilon",
                        "away_team": "Zeta",
                        "kickoff_utc": "2026-12-26T19:00:00Z",
                        "menu_batch_id": "batch-1",
                        "market_code": "had",
                        "selection_code": "h",
                        "odds": 2.0,
                        "p_hat": 0.522,
                        "sigma_p": 0.005,
                    },
                ],
                "cross_pool_inputs": [
                    {
                        "fixture_id": 101,
                        "goal_line": -1,
                        "direct_side": "h",
                        "had_odds": {"h": 1.72},
                        "hhad_odds": {"h": 3.30, "d": 3.45},
                        "budget_yuan": 100,
                    },
                    {
                        "fixture_id": 102,
                        "goal_line": -1,
                        "direct_side": "h",
                        "had_odds": {"h": 1.72},
                        "hhad_odds": {"h": 3.75, "d": 3.60},
                        "budget_yuan": 100,
                    },
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["cross_pool_checks"]) == 2
        assert body["cross_pool_checks"][0]["recommended_route"] == "direct"
        assert (
            body["cross_pool_checks"][1]["recommended_route"]
            == "dominant_synthetic_route"
        )
        assert body["cross_pool_checks"][1]["advantage_yuan"] == pytest.approx(8.0)
        assert len(body["matched_parlays"]) == 1
        m = body["matched_parlays"][0]
        assert m["shifts_tax_group"] is True
        assert m["joint_tax_group"] == "2026-12-27"
        assert m["sequential_hedgeable"] is True
        assert m["leg2_lock_profit_max_no_price"] == pytest.approx(0.75)

        # Rejects odd stake
        bad = client.post(
            "/api/v1/bets/parlay-optimize",
            json={"mode": "paper", "stake_yuan": 101},
        )
        assert bad.status_code == 422
