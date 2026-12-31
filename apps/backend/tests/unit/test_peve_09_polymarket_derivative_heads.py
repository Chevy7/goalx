from __future__ import annotations

import ast
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from goalx_backend.api.polymarket import build_shadow_market_views
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.db import migrate
from goalx_backend.main import create_app
from goalx_backend.modelling import polymarket_derivatives as pmd
from goalx_backend.modelling import strength
from goalx_backend.modelling.score_matrix import ScoreMatrix


@pytest.fixture(autouse=True)
def _pin_polymarket_disk_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pm, "_default_disk_free_bytes", lambda _p: 1 << 40)


def test_derivative_module_has_zero_sql_network_or_wallet_imports() -> None:
    """R6 / safety invariant: pure modelling module with zero I/O or wallet imports."""
    source_path = Path(pmd.__file__)
    text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    forbidden_modules = {
        "sqlite3",
        "duckdb",
        "httpx",
        "requests",
        "urllib",
        "aiohttp",
        "websockets",
        "web3",
        "eth_account",
        "py_clob_client",
        "eth_keys",
        "wallet",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in forbidden_modules
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in forbidden_modules
    lowered = text.lower()
    for forbidden_token in ("select ", "insert ", ".post(", ".put(", "private_key"):
        assert forbidden_token not in lowered


def test_ou_90m_half_line_prices_directly_from_score_matrix() -> None:
    """Ex-E9 M1: Over 2.5 aligns directly with ScoreMatrix total-goals cells."""
    matrix = ScoreMatrix.from_lambdas(1.55, 1.25)
    expected_over = sum(
        matrix.grid[h][a]
        for h in range(len(matrix.grid))
        for a in range(len(matrix.grid))
        if h + a > 2
    )
    rules = (
        "Resolves based on 90 minutes regular time plus stoppage time; "
        "extra time and penalties do not count. Over 2.5 goals."
    )
    spec_over = pmd.parse_derivative_contract_spec(
        "Total Goals Over 2.5",
        rules,
    )
    assert spec_over.semantics == "ou_90m"
    assert spec_over.ou_side == "over"
    assert spec_over.line == pytest.approx(2.5)
    assert spec_over.push_rule == "none"
    assert len(spec_over.rules_hash) == 64

    res_over = pmd.price_polymarket_derivative(
        spec_over,
        score_matrix=matrix,
        vwap_price=0.50,
        fee_rate=0.01,
    )
    assert res_over.comparable_to_90m_had is False
    assert res_over.scoring_eligible is True
    assert res_over.p_push == pytest.approx(0.0, abs=1e-12)
    assert res_over.p_win == pytest.approx(expected_over, abs=1e-9)
    assert res_over.fair_contract_prob == pytest.approx(expected_over, abs=1e-9)
    assert res_over.net_edge == pytest.approx(expected_over - 0.51, abs=1e-6)

    spec_under = pmd.parse_derivative_contract_spec(
        "Total Goals Under 2.5",
        rules.replace("Over 2.5", "Under 2.5"),
    )
    res_under = pmd.price_polymarket_derivative(
        spec_under,
        score_matrix=matrix,
        vwap_price=0.45,
        fee_rate=0.0,
    )
    assert res_under.fair_contract_prob is not None
    assert res_over.fair_contract_prob is not None
    assert res_over.fair_contract_prob + res_under.fair_contract_prob == pytest.approx(
        1.0, abs=1e-9
    )
    assert res_under.comparable_to_90m_had is False


def test_ou_90m_integer_line_push_rules_and_ambiguity_fail_closed() -> None:
    """Ex-E9 boundary: integer Over 2.0 requires explicit refund vs 50-50 push rule."""
    matrix = ScoreMatrix.from_lambdas(1.40, 1.10)
    p_win = sum(
        matrix.grid[h][a]
        for h in range(len(matrix.grid))
        for a in range(len(matrix.grid))
        if h + a > 2
    )
    p_push = sum(
        matrix.grid[h][a]
        for h in range(len(matrix.grid))
        for a in range(len(matrix.grid))
        if h + a == 2
    )

    # Ambiguous integer line (postponement 50-50 MUST NOT satisfy push rule!)
    ambig_spec = pmd.parse_derivative_contract_spec(
        "Over 2.0 goals",
        (
            "Resolves based on 90 minutes regular time plus stoppage time. "
            "If postponed more than 48 hours, resolves 50-50."
        ),
    )
    assert ambig_spec.semantics == "unmapped_rule"
    ambig_res = pmd.price_polymarket_derivative(
        ambig_spec, score_matrix=matrix, vwap_price=0.50, fee_rate=0.0
    )
    assert ambig_res.semantics == "unmapped_rule"
    assert ambig_res.net_edge is None
    assert ambig_res.scoring_eligible is False
    assert ambig_res.comparable_to_90m_had is False

    # Explicit refund push rule
    refund_spec = pmd.parse_derivative_contract_spec(
        "Over 2.0 goals",
        (
            "90 minutes regular time plus stoppage time. "
            "If total goals equal 2, stake is refunded (void)."
        ),
    )
    assert refund_spec.semantics == "ou_90m"
    assert refund_spec.push_rule == "refund"
    refund_res = pmd.price_polymarket_derivative(
        refund_spec, score_matrix=matrix, vwap_price=0.55, fee_rate=0.01
    )
    expected_refund_prob = p_win / (1.0 - p_push)
    expected_refund_edge = (1.0 - p_push) * (expected_refund_prob - 0.55) - 0.01
    assert refund_res.p_push == pytest.approx(p_push, abs=1e-9)
    assert refund_res.fair_contract_prob == pytest.approx(
        expected_refund_prob, abs=1e-9
    )
    assert refund_res.net_edge == pytest.approx(expected_refund_edge, abs=1e-6)
    assert refund_res.scoring_eligible is True

    # Explicit 50-50 push rule
    half_spec = pmd.parse_derivative_contract_spec(
        "Over 2.0 goals",
        (
            "90 minutes regular time plus stoppage time. "
            "If total goals equal 2, market resolves 50-50."
        ),
    )
    assert half_spec.semantics == "ou_90m"
    assert half_spec.push_rule == "50_50"
    half_res = pmd.price_polymarket_derivative(
        half_spec, score_matrix=matrix, vwap_price=0.55, fee_rate=0.01
    )
    expected_half_prob = p_win + 0.5 * p_push
    assert half_res.fair_contract_prob == pytest.approx(expected_half_prob, abs=1e-9)
    assert half_res.net_edge == pytest.approx(expected_half_prob - 0.56, abs=1e-6)


def test_ah_90m_lines_push_rules_and_quarter_line_fail_closed() -> None:
    matrix = ScoreMatrix.from_lambdas(1.65, 0.95)
    spec_half = pmd.parse_derivative_contract_spec(
        "Arsenal -1.5",
        "Asian handicap spread based on 90 minutes regular time.",
        home_team="Arsenal",
        away_team="Chelsea",
    )
    assert spec_half.semantics == "ah_90m"
    assert spec_half.team_side == "h"
    assert spec_half.line == pytest.approx(-1.5)
    assert spec_half.push_rule == "none"

    res_half = pmd.price_polymarket_derivative(
        spec_half, score_matrix=matrix, vwap_price=0.35, fee_rate=0.0
    )
    expected_cover = matrix.cover_prob(-1.5)
    assert res_half.fair_contract_prob == pytest.approx(expected_cover, abs=1e-9)
    assert res_half.net_edge == pytest.approx(expected_cover - 0.35, abs=1e-6)
    assert res_half.comparable_to_90m_had is False

    # Away integer line with refund
    spec_away_int = pmd.parse_derivative_contract_spec(
        "Chelsea +1.0",
        ("Asian handicap in 90 minutes regular time. Push on tie results in refund."),
        home_team="Arsenal",
        away_team="Chelsea",
    )
    assert spec_away_int.semantics == "ah_90m"
    assert spec_away_int.team_side == "a"
    assert spec_away_int.line == pytest.approx(1.0)
    assert spec_away_int.push_rule == "refund"
    res_away_int = pmd.price_polymarket_derivative(
        spec_away_int, score_matrix=matrix, vwap_price=0.60, fee_rate=0.0
    )
    p_win_a = sum(
        matrix.grid[h][a]
        for h in range(len(matrix.grid))
        for a in range(len(matrix.grid))
        if (a - h) + 1.0 > 0
    )
    p_push_a = sum(
        matrix.grid[h][a]
        for h in range(len(matrix.grid))
        for a in range(len(matrix.grid))
        if (a - h) + 1.0 == 0
    )
    assert res_away_int.fair_contract_prob == pytest.approx(
        p_win_a / (1.0 - p_push_a), abs=1e-9
    )

    # Quarter line without split rules MUST fail closed
    spec_quarter = pmd.parse_derivative_contract_spec(
        "Arsenal -0.25",
        "Asian handicap in 90 minutes regular time.",
        home_team="Arsenal",
        away_team="Chelsea",
    )
    assert spec_quarter.semantics == "unmapped_rule"

    # Integer AH without push rule MUST fail closed
    spec_ah_ambig = pmd.parse_derivative_contract_spec(
        "Arsenal -1.0",
        "Asian handicap in 90 minutes regular time.",
        home_team="Arsenal",
        away_team="Chelsea",
    )
    assert spec_ah_ambig.semantics == "unmapped_rule"


def test_to_advance_single_leg_ex_e9_and_symmetry() -> None:
    """Ex-E9 M2: 90m 45%/27%/28% routed through 30m ET + penalties > 45% (~58.5%)."""
    # Calibrated lambdas producing roughly h=45%, d=27%, a=28%
    matrix = ScoreMatrix.from_lambdas(1.36, 1.00)
    had = matrix.had()
    assert 0.43 <= had["h"] <= 0.47
    assert 0.25 <= had["d"] <= 0.29
    assert 0.26 <= had["a"] <= 0.30

    spec = pmd.parse_derivative_contract_spec(
        "Which team will advance to the semi-finals?",
        (
            "Which team will advance to the semi-finals "
            "(including extra time and penalty shootout)?"
        ),
    )
    assert spec.semantics == "to_advance"
    assert spec.tie_format == "single_leg"
    assert spec.has_extra_time is True
    assert spec.has_penalties is True
    assert spec.team_side == "h"

    res = pmd.price_polymarket_derivative(
        spec, score_matrix=matrix, vwap_price=0.52, fee_rate=0.01
    )
    assert res.comparable_to_90m_had is False
    assert res.scoring_eligible is True
    assert res.fair_contract_prob is not None
    # Strictly above 90m home win (~45%) and close to ~58.5%
    assert res.fair_contract_prob > had["h"] + 0.10
    assert 0.56 <= res.fair_contract_prob <= 0.62
    assert res.fair_prob_ci is not None
    ci_lo, ci_hi = res.fair_prob_ci
    assert ci_lo <= res.fair_contract_prob <= ci_hi
    assert res.net_edge == pytest.approx(res.fair_contract_prob - 0.53, abs=1e-9)

    # Symmetry check on equal-strength teams
    sym_matrix = ScoreMatrix.from_lambdas(1.20, 1.20)
    spec_h = pmd.parse_derivative_contract_spec(
        "Arsenal to advance vs Bayern",
        "Resolves YES if Arsenal advance including extra time and penalty shootout.",
        home_team="Arsenal",
        away_team="Bayern",
    )
    spec_a = pmd.parse_derivative_contract_spec(
        "Bayern to advance vs Arsenal",
        "Resolves YES if Bayern advance including extra time and penalty shootout.",
        home_team="Arsenal",
        away_team="Bayern",
    )
    assert spec_h.team_side == "h"
    assert spec_a.team_side == "a"
    res_h = pmd.price_polymarket_derivative(spec_h, score_matrix=sym_matrix)
    res_a = pmd.price_polymarket_derivative(spec_a, score_matrix=sym_matrix)
    assert res_h.fair_contract_prob == pytest.approx(0.50, abs=1e-9)
    assert res_a.fair_contract_prob == pytest.approx(0.50, abs=1e-9)

    # Penalty shootout strength shifts monotonically within ±0.02 * p_pen_entry
    res_pen_pos = pmd.price_polymarket_derivative(
        spec_h, score_matrix=sym_matrix, penalty_strength_s=2.0
    )
    res_pen_neg = pmd.price_polymarket_derivative(
        spec_h, score_matrix=sym_matrix, penalty_strength_s=-2.0
    )
    assert res_pen_pos.fair_contract_prob is not None
    assert res_pen_neg.fair_contract_prob is not None
    assert res_pen_pos.fair_contract_prob > 0.50 > res_pen_neg.fair_contract_prob
    assert res_pen_pos.fair_contract_prob - 0.50 < 0.02


def test_to_advance_two_leg_requires_first_leg_score_and_clauses() -> None:
    """Ex-E9 boundary: two-leg knockout without first-leg score fails closed."""
    matrix = ScoreMatrix.from_lambdas(1.50, 1.00)

    # Missing first-leg score -> unmapped_rule
    missing_leg1 = pmd.parse_derivative_contract_spec(
        "Arsenal to advance (second leg)",
        (
            "Champions League quarter-final 2nd leg aggregate tie. "
            "Resolves YES if Arsenal advance including extra time and penalty shootout."
        ),
        home_team="Arsenal",
        away_team="Bayern",
    )
    assert missing_leg1.semantics == "unmapped_rule"
    res_missing = pmd.price_polymarket_derivative(
        missing_leg1, score_matrix=matrix, vwap_price=0.50
    )
    assert res_missing.net_edge is None
    assert res_missing.scoring_eligible is False

    # Missing penalty shootout clause -> unmapped_rule
    missing_pen = pmd.parse_derivative_contract_spec(
        "Arsenal to advance",
        "Resolves YES if Arsenal win including extra time.",
        home_team="Arsenal",
        away_team="Bayern",
    )
    assert missing_pen.semantics == "unmapped_rule"

    # Explicit first-leg score via kwarg: home trails 0-1 from leg 1
    with_leg1_deficit = pmd.parse_derivative_contract_spec(
        "Arsenal to advance (second leg)",
        (
            "Champions League second leg aggregate tie. "
            "Including extra time and penalty shootout."
        ),
        first_leg_score=(0, 1),
        home_team="Arsenal",
        away_team="Bayern",
    )
    assert with_leg1_deficit.semantics == "to_advance"
    assert with_leg1_deficit.tie_format == "two_leg"
    assert (
        with_leg1_deficit.leg1_home_scored,
        with_leg1_deficit.leg1_away_scored,
    ) == (0, 1)

    res_deficit = pmd.price_polymarket_derivative(
        with_leg1_deficit, score_matrix=matrix
    )
    single_leg_spec = pmd.parse_derivative_contract_spec(
        "Arsenal to advance",
        "Including extra time and penalty shootout.",
        home_team="Arsenal",
        away_team="Bayern",
    )
    res_even = pmd.price_polymarket_derivative(single_leg_spec, score_matrix=matrix)
    assert res_deficit.fair_contract_prob is not None
    assert res_even.fair_contract_prob is not None
    # Trailing 0-1 after leg 1 must yield strictly lower advance prob than level 0-0
    assert res_deficit.fair_contract_prob < res_even.fair_contract_prob
    assert res_deficit.comparable_to_90m_had is False

    # First-leg score extracted deterministically from rules text
    from_text = pmd.parse_derivative_contract_spec(
        "Arsenal to advance vs Bayern (2nd leg)",
        ("Aggregate tie; first leg: 2-1. Including extra time and penalty shootout."),
        home_team="Arsenal",
        away_team="Bayern",
    )
    assert from_text.semantics == "to_advance"
    assert (from_text.leg1_home_scored, from_text.leg1_away_scored) == (2, 1)
    res_lead = pmd.price_polymarket_derivative(from_text, score_matrix=matrix)
    assert res_lead.fair_contract_prob is not None
    assert res_lead.fair_contract_prob > res_even.fair_contract_prob


def test_outright_parser_extracts_target_team_and_competition() -> None:
    spec_champ = pmd.parse_derivative_contract_spec(
        "Will Arsenal win the Premier League champion title?",
        "Resolves YES if Arsenal finish as Premier League champion outright.",
    )
    assert spec_champ.semantics == "outright"
    assert spec_champ.outright_target == "champion"
    assert spec_champ.team_name == "Arsenal"
    assert spec_champ.competition is not None
    assert "premier league" in spec_champ.competition.lower()

    spec_top4 = pmd.parse_derivative_contract_spec(
        "Arsenal to finish in the top 4 of the Premier League",
        "Resolves YES if Arsenal finish in the top 4 outright.",
    )
    assert spec_top4.semantics == "outright"
    assert spec_top4.outright_target == "top_4"
    assert spec_top4.team_name == "Arsenal"

    spec_rel = pmd.parse_derivative_contract_spec(
        "Southampton to be relegated from the Premier League",
        "Resolves YES if Southampton suffer relegation this season.",
    )
    assert spec_rel.semantics == "outright"
    assert spec_rel.outright_target == "relegation"
    assert spec_rel.team_name == "Southampton"


def _build_synthetic_league() -> tuple[
    strength.Model, list[strength.Fixture], list[str], dict[str, int]
]:
    cut = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    env = {"EPL": strength.Environment(tempo=1.35, drift=0.01)}
    teams = ["Arsenal", "Liverpool", "ManCity", "Chelsea", "Aston", "Southampton"]
    clubs = {t: strength.Club(team=t, division="EPL") for t in teams}
    completed: list[strength.Completed] = []
    remaining: list[strength.Fixture] = []
    idx = 0
    for i, h_name in enumerate(teams):
        for j, a_name in enumerate(teams):
            if i == j:
                continue
            ko_past = cut - timedelta(days=60 - idx)
            g_h = 3 if i < j and i <= 1 else (2 if i < j else 0)
            g_a = 1 if j < i and j <= 1 else (0 if i < j else 1)
            completed.append(
                strength.Completed(
                    game=strength.Fixture(
                        sid=f"hist-{idx}",
                        home=clubs[h_name],
                        away=clubs[a_name],
                        kickoff=ko_past,
                        league="EPL",
                        season="2026-27",
                    ),
                    goals=(g_h, g_a),
                    released=ko_past + timedelta(hours=3),
                )
            )
            remaining.append(
                strength.Fixture(
                    sid=f"rem-{idx}",
                    home=clubs[h_name],
                    away=clubs[a_name],
                    kickoff=cut + timedelta(days=1 + idx),
                    league="EPL",
                    season="2026-27",
                )
            )
            idx += 1
    current_pts = {
        "Arsenal": 38,
        "Liverpool": 35,
        "ManCity": 32,
        "Chelsea": 26,
        "Aston": 22,
        "Southampton": 10,
    }
    return strength.fit(completed, env, cut), remaining, teams, current_pts


def test_outright_m2_monte_carlo_g2_option_a_lock() -> None:
    """G2 = Option A: outright MC runs 20k seeded paths, stays diagnostic-only."""
    spec_champ = pmd.parse_derivative_contract_spec(
        "Will Arsenal win the Premier League champion title?",
        "Resolves YES if Arsenal finish as Premier League champion outright.",
    )
    model, remaining, teams, current_pts = _build_synthetic_league()
    sim1 = pmd.simulate_outright_probabilities(
        model,
        remaining,
        target_team="Arsenal",
        target="champion",
        current_points=current_pts,
        relegation_spots=2,
    )
    sim2 = pmd.simulate_outright_probabilities(
        model,
        remaining,
        target_team="Arsenal",
        target="champion",
        current_points=current_pts,
        relegation_spots=2,
    )
    assert sim1.runs == 20_000
    assert sim1.seed == 20261231
    assert sim1 == sim2
    assert sim1.ci_low <= sim1.prob_point <= sim1.ci_high
    assert sim1.prob_point > 0.30
    assert sim1.comparable_to_90m_had is False
    assert sim1.net_edge is None
    assert sim1.scoring_eligible is False

    for target, expected_sum in (
        ("champion", 1.0),
        ("top_4", 4.0),
        ("relegation", 2.0),
    ):
        total_p = sum(
            pmd.simulate_outright_probabilities(
                model,
                remaining,
                target_team=t,
                target=target,  # type: ignore[arg-type]
                current_points=current_pts,
                relegation_spots=2,
            ).prob_point
            for t in teams
        )
        assert total_p == pytest.approx(expected_sum, abs=1e-6)

    priced = pmd.price_polymarket_derivative(
        spec_champ, vwap_price=0.20, outright_result=sim1
    )
    assert priced.semantics == "outright"
    assert priced.comparable_to_90m_had is False
    assert priced.net_edge is None
    assert priced.scoring_eligible is False
    assert priced.fair_contract_prob == pytest.approx(sim1.prob_point, abs=1e-9)
    assert priced.fair_prob_ci == (sim1.ci_low, sim1.ci_high)


def _seed_shadow_derivative_corpus(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        environment="testing",
    )
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    conn.close()

    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
    markets = [
        pm.build_market_record(
            market_id="pm-3way-h",
            title="Arsenal vs Bayern 90m Home",
            rules_text="Regular time 90 minutes plus stoppage time.",
            observed_at=t0,
            outcome="h",
        ),
        pm.build_market_record(
            market_id="pm-ou-25",
            title="Arsenal vs Bayern Over 2.5 goals",
            rules_text=(
                "Regular time 90 minutes plus stoppage time; "
                "extra time and penalties do not count. Over 2.5 goals."
            ),
            observed_at=t0,
            fee_bps=100.0,
        ),
        pm.build_market_record(
            market_id="pm-ou-20-ambig",
            title="Arsenal vs Bayern Over 2.0 goals",
            rules_text=(
                "Regular time 90 minutes plus stoppage time. "
                "If postponed more than 48 hours, resolves 50-50."
            ),
            observed_at=t0,
        ),
        pm.build_market_record(
            market_id="pm-adv-1",
            title="Arsenal to advance vs Bayern",
            rules_text=(
                "Which team will advance to the semi-finals "
                "(including extra time and penalty shootout)?"
            ),
            observed_at=t0,
        ),
        pm.build_market_record(
            market_id="pm-out-1",
            title="Will Arsenal win the Premier League champion title?",
            rules_text="Resolves YES if Arsenal finish as Premier League champion.",
            observed_at=t0,
        ),
    ]
    books = [
        pm.OrderbookSnapshot(
            market_id=m.market_id,
            observed_at=t0,
            bids=(pm.OrderbookLevel(price=0.49, size_usdc=600.0),),
            asks=(pm.OrderbookLevel(price=0.50, size_usdc=600.0),),
        )
        for m in markets
    ]
    pm.record_polymarket_snapshots(
        store,
        markets=markets,
        orderbooks=books,
        fixture_ids={m.market_id: 777 for m in markets},
        observed_at=t0,
    )
    store.close()
    return settings


def test_shadow_api_exposes_derivative_fields_and_g2_isolation(
    tmp_path: Path,
) -> None:
    """Seam 2: /api/v1/polymarket/shadow extends backward-compatibly under R6 & G2."""
    settings = _seed_shadow_derivative_corpus(tmp_path)
    matrix = ScoreMatrix.from_lambdas(1.36, 1.00)
    out_ref = pmd.OutrightSimulationResult(
        target="champion",
        team="Arsenal",
        prob_point=0.42,
        ci_low=0.413,
        ci_high=0.427,
        runs=20_000,
        seed=20261231,
    )
    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as con:
            views = build_shadow_market_views(
                con,
                fixture_id=777,
                as_of="2026-12-31T12:05:00Z",
                fair_probs_90m=matrix.had(),
                score_matrix=matrix,
                outright_references={"pm-out-1": out_ref},
            )
        by_id = {v.market_id: v for v in views}
        assert by_id["pm-3way-h"].comparable_to_90m_had is True
        assert by_id["pm-3way-h"].fair_prob_90m is not None
        assert by_id["pm-3way-h"].scoring_eligible is True

        v_ou = by_id["pm-ou-25"]
        assert (v_ou.contract_semantics, v_ou.comparable_to_90m_had) == (
            "ou_90m",
            False,
        )
        assert v_ou.fair_prob_90m is None
        assert v_ou.derivative_line == pytest.approx(2.5)
        assert v_ou.push_rule == "none"
        assert v_ou.fair_contract_prob is not None
        assert v_ou.scoring_eligible is True
        assert v_ou.net_edge == pytest.approx(v_ou.fair_contract_prob - 0.51, abs=1e-5)

        v_ambig = by_id["pm-ou-20-ambig"]
        assert v_ambig.contract_semantics == "unmapped_rule"
        assert (v_ambig.net_edge, v_ambig.scoring_eligible) == (None, False)

        v_adv = by_id["pm-adv-1"]
        assert v_adv.contract_semantics == "to_advance"
        assert v_adv.fair_contract_prob is not None
        assert v_adv.fair_contract_prob > matrix.had()["h"] + 0.10
        assert v_adv.fair_prob_ci is not None
        assert v_adv.scoring_eligible is True

        v_out = by_id["pm-out-1"]
        assert v_out.contract_semantics == "outright"
        assert (v_out.fair_contract_prob, v_out.net_edge, v_out.scoring_eligible) == (
            None,
            None,
            False,
        )
        assert v_out.diagnostic_reference is not None
        assert v_out.diagnostic_reference.prob_point == pytest.approx(0.42)
        assert all(q.net_edge is None for q in v_out.vwap_ladder)

        with TestClient(create_app(settings)) as client:
            resp = client.get(
                "/api/v1/polymarket/shadow",
                params={"fixture_id": 777, "as_of": "2026-12-31T12:05:00Z"},
            )
            assert resp.status_code == 200
            payload = {it["market_id"]: it for it in resp.json()}
            assert payload["pm-ou-20-ambig"]["contract_semantics"] == "unmapped_rule"
            assert payload["pm-out-1"]["diagnostic_reference"] is not None
            assert payload["pm-3way-h"]["comparable_to_90m_had"] is True
            assert all(
                payload[mid]["comparable_to_90m_had"] is False
                for mid in ("pm-ou-25", "pm-ou-20-ambig", "pm-adv-1", "pm-out-1")
            )
