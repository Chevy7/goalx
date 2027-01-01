"""Tests for Ticket 05 read-only ``quant-audit reopen-gate`` evaluator."""

from __future__ import annotations

import json
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from goalx_backend import cli, db, storage_schemas
from goalx_backend.betting import saleable
from goalx_backend.config import Settings
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import decision_window, jc_calculator, jc_menu
from goalx_backend.evaluation import reopen_gate
from goalx_backend.storage_layout import StorageLayout


def _seed_v2_settings(tmp_path: Path) -> tuple[StorageLayout, Settings]:
    state_root = tmp_path / "state"
    corpus_root = tmp_path / "lake"
    layout = StorageLayout(state_root=state_root, lake_root=corpus_root)
    storage_schemas.init_storage_v2(layout)
    settings = Settings(
        state_root=state_root,
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=corpus_root,
    )
    return layout, settings


def test_reopen_gate_baseline_day_zero(tmp_path: Path) -> None:
    _layout, settings = _seed_v2_settings(tmp_path)
    report = reopen_gate.evaluate_reopen_gate(
        settings=settings,
        now=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
    )
    assert report["storage_mode"] == "v2"
    assert report["invariants_intact"] is True
    assert report["live_bankroll_cny"] == 0.0
    assert report["g2_active_policy"] == "strict_change_5m"
    assert report["g3_holdout_status"] == "sealed_zero_touch"
    assert report["reopen_ready"] is False
    gates = report["gates"]
    assert gates["gate_1_identity_closure"]["passed"] is False
    assert gates["gate_2_forward_grade_a_supply"]["passed"] is False
    assert gates["gate_3_clock_policy_paired_evidence"]["passed"] is False
    assert gates["gate_4_dev_challenge_and_g3_nomination"]["passed"] is False
    assert any("consecutive_green=0<7" in b for b in report["blockers"])
    assert any("iso_weeks=0<8" in b for b in report["blockers"])
    assert any("disjoint_tickets=0<50" in b for b in report["blockers"])
    assert any(
        "paired_clv_adverse_selection_unevaluated" in b for b in report["blockers"]
    )
    assert any(
        "dev_five_arm_challenge_and_tax_bootstrap_unattested" in b
        for b in report["blockers"]
    )


def test_reopen_gate_missing_governance_tables_fails_closed(tmp_path: Path) -> None:
    state_root = tmp_path / "empty_state"
    corpus_root = tmp_path / "empty_lake"
    legacy_db = state_root / "goalx.db"
    legacy_res = state_root / "goalx-research.db"
    state_root.mkdir(parents=True, exist_ok=True)
    db.connect(legacy_db).close()
    db.connect_research(legacy_res).close()
    settings = Settings(
        state_root=state_root,
        db_path=legacy_db,
        research_db_path=legacy_res,
        corpus_root=corpus_root,
    )
    report = reopen_gate.evaluate_reopen_gate(
        settings=settings, now=datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    )
    assert report["invariants_intact"] is False
    assert any(
        "missing_governance_table:bankroll_events" in b for b in report["blockers"]
    )
    assert any("missing_governance_table:bets" in b for b in report["blockers"])


def test_reopen_gate_detects_live_bankroll_breach(tmp_path: Path) -> None:
    layout, settings = _seed_v2_settings(tmp_path)
    conn = db.connect(layout.workstation_db_path)
    try:
        conn.execute(
            "INSERT INTO bankroll_events "
            "(occurred_at, kind, amount_cents, balance_after_cents) "
            "VALUES ('2026-12-29T00:00:00+00:00', 'deposit', 10000, 10000)"
        )
        conn.commit()
    finally:
        conn.close()

    report = reopen_gate.evaluate_reopen_gate(
        settings=settings,
        now=datetime(2026, 12, 29, 12, 0, tzinfo=UTC),
    )
    assert report["invariants_intact"] is False
    assert report["live_bankroll_cny"] == 100.0
    assert any("governance_seal_breach" in b for b in report["blockers"])


def test_reopen_gate_supply_counts_policy_difference(tmp_path: Path) -> None:
    layout, settings = _seed_v2_settings(tmp_path)
    base_cut = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)
    conn = db.connect(layout.workstation_db_path, writable_peers=True)
    try:
        conn.execute(
            "INSERT INTO competitions (id, name, tier, created_at) "
            "VALUES (1, '英超', 'tier1', '2026-12-25T00:00:00+00:00')"
        )
        for tid, name in ((1, "A"), (2, "B"), (3, "C"), (4, "D")):
            conn.execute(
                "INSERT INTO teams (id, canonical_name, created_at) "
                "VALUES (?, ?, '2026-12-25T00:00:00+00:00')",
                (tid, name),
            )
        conn.execute(
            "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
            "away_team_id) VALUES (10, 1, '2026-12-29T18:00:00+00:00', 1, 2)"
        )
        conn.execute(
            "INSERT INTO fixtures (id, competition_id, kickoff_utc, home_team_id, "
            "away_team_id) VALUES (11, 1, '2026-12-29T18:00:00+00:00', 3, 4)"
        )
        conn.commit()
    finally:
        conn.close()

    # Empty forward window with explicit since_utc still returns structured output.
    with closing(db.connect(layout.workstation_db_path, readonly=True)) as ro_conn:
        cuts, srct_n = supply.forward_decision_cuts(
            ro_conn,
            since_utc=(base_cut - timedelta(days=1)).isoformat(),
        )
    assert cuts == []
    assert srct_n == 0

    # Policy difference: published 10m before cut, seen/confirmed 1m before cut.
    seen = base_cut - timedelta(minutes=1)
    changed = base_cut - timedelta(minutes=10)
    kickoff = base_cut + timedelta(hours=3)
    cut_ms = int(base_cut.timestamp() * 1000)
    seen_ms = int(seen.timestamp() * 1000)
    changed_ms = int(changed.timestamp() * 1000)
    prices = {"h": 2.0, "d": 3.4, "a": 3.6}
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
    faces: dict[int, decision_window.OfficialFace] = {}
    pages: dict[int, dict[supply.Market, supply.Page]] = {}
    for fid, mid, code, home, away in (
        (10, "m10", "周二001", "A", "B"),
        (11, "m11", "周二002", "C", "D"),
    ):
        listing = supply.Listing(
            kickoff=kickoff,
            business_date="2026-12-29",
            code=code,
            on_sale=True,
            home=home,
            away=away,
            plays={"had": play},
        )
        official = supply.Official(
            oid=fid,
            seen=seen,
            ready=base_cut,
            digest="a" * 64,
            listings={mid: listing},
        )
        menu = jc_menu.AnchorMenu(
            fixture_id=fid,
            match_id=mid,
            business_date="2026-12-29",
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
            prices=(supply.Price(bookmaker="177", values=(2.1, 3.3, 3.5)),),
        )
        pages[fid] = {"1x2": ref_page}
    synthetic_window = decision_window.DecisionWindow(pages=pages, faces=faces)
    with (
        closing(db.connect(layout.workstation_db_path, readonly=True)) as ro_conn,
        patch.object(
            reopen_gate,
            "_build_had_evidence",
            return_value=saleable.DecisionEvidence(
                stop_ms=int(kickoff.timestamp() * 1000),
                reference_ms=seen_ms,
                adverse=False,
                ready_ms=cut_ms,
                received_ms=seen_ms,
                confirmed_ms=seen_ms,
            ),
        ),
    ):
        assert ro_conn is not None
        strict_res = reopen_gate._evaluate_policy_supply(
            [(base_cut, synthetic_window)],
            saleable.STRICT,
            prior_windows={base_cut: synthetic_window},
        )
        challenger_res = reopen_gate._evaluate_policy_supply(
            [(base_cut, synthetic_window)],
            saleable.CHALLENGER,
            prior_windows={base_cut: synthetic_window},
        )
    assert strict_res["disjoint_tickets"] == 0
    assert strict_res["stale_source_change_rejections"] == 1
    assert challenger_res["disjoint_tickets"] == 1

    out_file = tmp_path / "reopen.json"
    with patch.object(reopen_gate, "get_settings", return_value=settings):
        rc = cli.main(["quant-audit", "reopen-gate", "--out", str(out_file)])
    assert rc == 0
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["storage_mode"] == "v2"
    assert payload["reopen_ready"] is False


def test_reopen_gate_rejects_naive_and_normalizes_since_utc(tmp_path: Path) -> None:
    _layout, settings = _seed_v2_settings(tmp_path)
    with pytest.raises(ValueError, match="timezone-aware"):
        reopen_gate.evaluate_reopen_gate(
            settings=settings, since_utc="2026-12-29T10:00:00"
        )
    assert (
        supply.normalize_since_utc("2026-12-29T18:00:00+08:00")
        == "2026-12-29T10:00:00+00:00"
    )
    assert (
        supply.normalize_since_utc("2026-12-29T10:00:00Z")
        == "2026-12-29T10:00:00+00:00"
    )
