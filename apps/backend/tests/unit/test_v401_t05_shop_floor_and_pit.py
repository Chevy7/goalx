"""GoalX v4.0.1 Ticket 05 (Ex-H5): All-market floor, PIT receipt & tax group."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend import db as db_mod
from goalx_backend import storage_schemas as schemas
from goalx_backend.betting import decision
from goalx_backend.betting import store as bt_store
from goalx_backend.config import Settings
from goalx_backend.data import decision_supply as supply
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.pit import EvidenceGrade
from goalx_backend.data.selection import CanonicalSelectionValuation, Market
from goalx_backend.main import create_app
from goalx_backend.modelling import calibrated
from goalx_backend.models import (
    BetMode,
    LegInput,
    MarketKind,
    MatchCodeInput,
    SaleStatusInput,
    Tier,
)
from goalx_backend.storage_layout import StorageLayout


def _init_v2_env(
    tmp_path: Path,
    *,
    calibration_artifact_path: Path | None = None,
) -> tuple[StorageLayout, Settings]:
    v2_root = tmp_path / "v2root"
    layout = StorageLayout(state_root=v2_root, lake_root=v2_root / "lake")
    versions = schemas.init_storage_v2(layout)
    assert versions == {"catalog": 2, "reference": 2, "workstation": 2}
    settings = Settings(
        db_path=layout.workstation_db_path,
        research_db_path=layout.catalog_db_path,
        corpus_root=layout.lake_dir,
        calibration_artifact_path=calibration_artifact_path,
        enable_embedded_scheduler=False,
        alert_macos_enabled=False,
        alert_smtp_host="",
        alert_smtp_to="",
    )
    return layout, settings


def _make_valuation_receipt(
    *,
    fixture_id: int,
    market_code: Market,
    selection_code: str,
    quoted_odds: float,
    p_hat: float,
    sigma_p: float,
    p_lower: float,
    goal_line: float | None = None,
    cutoff_utc: str = "2027-01-02T12:00:00+00:00",
) -> str:
    cut = datetime.fromisoformat(cutoff_utc)
    val = CanonicalSelectionValuation(
        status="priced",
        fixture_id=fixture_id,
        market_code=market_code,
        selection_code=selection_code,
        goal_line=goal_line,
        valuation_id=f"val-{fixture_id}-{market_code}-{selection_code}",
        quote_version=f"qv-{fixture_id}-{market_code}",
        calibration_version="cal-v401-t05",
        policy_version="identifiability-v1",
        evidence_grade=EvidenceGrade.STRICT,
        model_version=calibrated.MODEL,
        data_version="dv-t05",
        decision_cutoff_utc=cut,
        quote_published_at_utc=cut - timedelta(minutes=5),
        local_received_at_utc=cut - timedelta(seconds=10),
        quote_confirmed_at_utc=cut - timedelta(seconds=10),
        reference_anchor_at_utc=cut - timedelta(seconds=15),
        effective_salestop_utc=cut + timedelta(hours=2),
        reasons=(),
        quoted_odds=quoted_odds,
        p_hat=p_hat,
        sigma_p=sigma_p,
        p_feasible_min=0.0,
        p_lower=p_lower,
        ev_point=round(p_hat * quoted_odds - 1.0, 6),
        ev_lower=round(p_lower * quoted_odds - 1.0, 6),
        ev_upper=round(min(1.0, p_hat + sigma_p) * quoted_odds - 1.0, 6),
        single_eligible=True,
        parlay_eligible=True,
    )
    return val.model_dump_json()


def test_ex_h5_1_bet_view_exposes_all_5_markets_floor_parlay_uncertainty_and_tax_group(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Ex-H5.1 (Seam 1): all 5 fixed-odds markets single/parlay floor & tax_group."""
    layout, settings = _init_v2_env(tmp_path)
    conn = db_mod.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        teams = [
            fx_store.upsert_team(conn, name)
            for name in ("阿森纳", "切尔西", "利物浦", "热刺", "曼城", "纽卡")
        ]
        f_prev = fx_store.upsert_fixture(
            conn, comp, "2027-01-02T12:30:00+00:00", teams[0], teams[1]
        )
        f_target = fx_store.upsert_fixture(
            conn, comp, "2027-01-03T13:00:00+00:00", teams[2], teams[3]
        )
        f_comp = fx_store.upsert_fixture(
            conn, comp, "2027-01-02T15:00:00+00:00", teams[4], teams[5]
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_prev,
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
                business_date="2027-01-03",
                code="周日008",
            ),
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_comp,
                kind="jingcai",
                business_date="2027-01-02",
                code="周六009",
            ),
        )

        # Unrelated large open live bet on 2027-01-02 (gross payout ¥9,600):
        unrelated_id = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 4800.0)
        bt_store.add_leg(
            conn,
            unrelated_id,
            LegInput(
                fixture_id=f_prev,
                market_code="had",
                selection_code="h",
                locked_odds=2.00,
            ),
        )

        # Single live bets across all 5 fixed-odds markets (p_lower=0.40 -> floor 2.50):
        market_cases: list[tuple[Market, str, float | None]] = [
            ("had", "h", None),
            ("hhad", "h", -1.0),
            ("ttg", "3", None),
            ("crs", "2:1", None),
            ("hafu", "hh", None),
        ]
        single_ids: dict[str, int] = {}
        for mkt, sel, gl in market_cases:
            bid = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 200.0)
            bt_store.add_leg(
                conn,
                bid,
                LegInput(
                    fixture_id=f_target,
                    market_code=mkt,
                    selection_code=sel,
                    locked_odds=2.65,
                    goal_line=gl,
                    valuation_receipt=_make_valuation_receipt(
                        fixture_id=f_target,
                        market_code=mkt,
                        selection_code=sel,
                        quoted_odds=2.65,
                        p_hat=0.43,
                        sigma_p=0.0234,
                        p_lower=0.40,
                        goal_line=gl,
                    ),
                ),
            )
            single_ids[mkt] = bid

        # Same-competition, same-business-date 2-leg non-HAD parlay
        # (both 英超 on 2027-01-03 -> eff_rho_stress = 0.08):
        # Worked arithmetic (independent of joint_parlay_uncertainty):
        #   p_joint = 0.50 * 0.40 = 0.20
        #   s_1 = 0.40 * 0.04 = 0.016, s_2 = 0.50 * 0.05 = 0.025
        #   var(rho=0.08) = 0.016^2 + 0.025^2 + 2 * 0.08 * 0.016 * 0.025 = 0.000945
        #   p_lower(rho=0.08) = 0.20 - 1.5 * sqrt(0.000945) = 0.153889 (floor = 6.50)
        #   vs rho=0.00 -> 0.20 - 1.5 * sqrt(0.000881) = 0.155478 (floor = 6.44)
        f_same_day = fx_store.upsert_fixture(
            conn, comp, "2027-01-03T15:30:00+00:00", teams[4], teams[5]
        )
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=f_same_day,
                kind="jingcai",
                business_date="2027-01-03",
                code="周日009",
            ),
        )
        parlay_id = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 100.0)
        bt_store.add_leg(
            conn,
            parlay_id,
            LegInput(
                fixture_id=f_target,
                market_code="hhad",
                selection_code="h",
                locked_odds=2.40,
                goal_line=-1.0,
                valuation_receipt=_make_valuation_receipt(
                    fixture_id=f_target,
                    market_code="hhad",
                    selection_code="h",
                    quoted_odds=2.40,
                    p_hat=0.50,
                    sigma_p=0.04,
                    p_lower=0.44,
                    goal_line=-1.0,
                ),
            ),
        )
        bt_store.add_leg(
            conn,
            parlay_id,
            LegInput(
                fixture_id=f_same_day,
                market_code="crs",
                selection_code="1:0",
                locked_odds=3.20,
                valuation_receipt=_make_valuation_receipt(
                    fixture_id=f_same_day,
                    market_code="crs",
                    selection_code="1:0",
                    quoted_odds=3.20,
                    p_hat=0.40,
                    sigma_p=0.05,
                    p_lower=0.325,
                ),
            ),
        )

        # Live same-tax_group dead-zone shift bet on 2027-01-02 (f_comp):
        # In-flight unrelated_id on 2027-01-02 already occupies ¥9,600 gross payout.
        # Adding ¥400 @ 2.65 -> ¥1,060 gross -> combined ¥10,660 in (¥10,000, ¥12,500]
        # dead_zone! With p_lower = 0.40, after-tax 1.25x floor shifts 2.50 -> 3.13!
        dead_zone_bet_id = bt_store.create_bet(
            conn, BetMode.LIVE, MarketKind.FIXED, 400.0
        )
        bt_store.add_leg(
            conn,
            dead_zone_bet_id,
            LegInput(
                fixture_id=f_comp,
                market_code="hhad",
                selection_code="h",
                locked_odds=2.65,
                goal_line=-1.0,
                valuation_receipt=_make_valuation_receipt(
                    fixture_id=f_comp,
                    market_code="hhad",
                    selection_code="h",
                    quoted_odds=2.65,
                    p_hat=0.43,
                    sigma_p=0.02,
                    p_lower=0.40,
                    goal_line=-1.0,
                ),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(create_app(settings=settings)) as client:
        resp = client.get("/api/v1/bets", params={"mode": "live", "only_open": True})
        assert resp.status_code == 200, resp.text
        by_id = {row["id"]: row for row in resp.json()}

        assert by_id[unrelated_id]["tax_group"] == "2027-01-02"

        for mkt, bid in single_ids.items():
            view = by_id[bid]
            assert view["conservative_prob"] == pytest.approx(0.40, abs=1e-6), mkt
            assert view["walk_away_floor"] == 2.50, mkt
            assert view["tax_group"] == "2027-01-03", mkt
            assert view["legs"][0]["business_date"] == "2027-01-03", mkt
            assert view["legs"][0]["kickoff_utc"] == "2027-01-03T13:00:00+00:00", mkt

        parlay_view = by_id[parlay_id]
        assert parlay_view["conservative_prob"] == pytest.approx(0.153889, abs=1e-6)
        assert parlay_view["walk_away_floor"] == 6.50
        assert parlay_view["tax_group"] == "2027-01-03"

        # Live same-tax_group dead-zone bet reflects 1.25x after-tax floor shift (3.13):
        dz_view = by_id[dead_zone_bet_id]
        assert dz_view["tax_group"] == "2027-01-02"
        assert dz_view["conservative_prob"] == pytest.approx(0.40, abs=1e-6)
        assert dz_view["walk_away_floor"] == 3.13

        # F-1 regression: purchase and settle non-HAD bets (hhad & crs) and assert
        # GET /api/v1/bets/history preserves conservative_prob & walk_away_floor.
        bankroll_dep = client.post(
            "/api/v1/bankroll/deposits",
            json={"amount_cny": 5000.0, "note": "seed live bankroll"},
        )
        assert bankroll_dep.status_code == 201, bankroll_dep.text
        for settled_mkt in ("hhad", "crs"):
            bid = single_ids[settled_mkt]
            rec_resp = client.post(
                f"/api/v1/bets/{bid}/execution-receipt",
                json={
                    "outcome": "purchased",
                    "terminal_odds": 2.65,
                    "walk_away_floor": 2.50,
                    "printed_stake": 200.0,
                },
            )
            assert rec_resp.status_code == 201, rec_resp.text

        draw_resp = client.post(
            "/api/v1/draw-results",
            json={
                "source": "official",
                "results": [
                    {
                        "fixture_id": f_target,
                        "home_goals": 2,
                        "away_goals": 1,
                        "half_home_goals": 1,
                        "half_away_goals": 0,
                    }
                ],
            },
        )
        assert draw_resp.status_code == 201, draw_resp.text
        settle_resp = client.post("/api/v1/settlements/run")
        assert settle_resp.status_code == 200, settle_resp.text

        all_bets = {row["id"]: row for row in client.get("/api/v1/bets").json()}
        hist_resp = client.get("/api/v1/bets/history", params={"mode": "live"})
        assert hist_resp.status_code == 200, hist_resp.text
        hist_by_id = {row["id"]: row for row in hist_resp.json()["items"]}
        for settled_mkt in ("hhad", "crs"):
            bid = single_ids[settled_mkt]
            assert bid in hist_by_id, settled_mkt
            assert hist_by_id[bid]["conservative_prob"] == 0.40
            assert hist_by_id[bid]["walk_away_floor"] == 2.50
            assert (
                hist_by_id[bid]["conservative_prob"]
                == all_bets[bid]["conservative_prob"]
            )
            assert (
                hist_by_id[bid]["walk_away_floor"] == all_bets[bid]["walk_away_floor"]
            )


def test_honest_missingness_never_fakes_floor_from_ev_snapshot_or_partial_parlay(
    tmp_path: Path,
) -> None:
    """Ex-H5 boundary: legacy bets without p_lower keep conservative_prob/floor None."""
    layout, settings = _init_v2_env(tmp_path)
    conn = db_mod.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp = fx_store.upsert_competition(conn, "西甲", tier=Tier.TIER1)
        t1 = fx_store.upsert_team(conn, "皇马")
        t2 = fx_store.upsert_team(conn, "巴萨")
        t3 = fx_store.upsert_team(conn, "马竞")
        t4 = fx_store.upsert_team(conn, "黄潜")
        f1 = fx_store.upsert_fixture(conn, comp, "2027-01-03T19:30:00+00:00", t1, t2)
        f2 = fx_store.upsert_fixture(conn, comp, "2027-01-03T21:00:00+00:00", t3, t4)

        # 1. Legacy HAD bet with un-shrunk ev_snapshot point probabilities ONLY:
        legacy_id = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 200.0)
        bt_store.add_leg(
            conn,
            legacy_id,
            LegInput(
                fixture_id=f1,
                market_code="had",
                selection_code="h",
                locked_odds=2.40,
            ),
        )
        conn.execute(
            """
            UPDATE bets
            SET snap_prob_model = 0.45,
                snap_prob_consensus = 0.44,
                snap_ev_model = 0.08,
                snap_ev_consensus = 0.056
            WHERE id = ?
            """,
            (legacy_id,),
        )

        # 2. Partial parlay where leg 1 has valuation_receipt and leg 2 does NOT:
        partial_id = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 100.0)
        bt_store.add_leg(
            conn,
            partial_id,
            LegInput(
                fixture_id=f1,
                market_code="hhad",
                selection_code="h",
                locked_odds=2.20,
                goal_line=-1.0,
                valuation_receipt=_make_valuation_receipt(
                    fixture_id=f1,
                    market_code="hhad",
                    selection_code="h",
                    quoted_odds=2.20,
                    p_hat=0.48,
                    sigma_p=0.02,
                    p_lower=0.4544,
                    goal_line=-1.0,
                ),
            ),
        )
        bt_store.add_leg(
            conn,
            partial_id,
            LegInput(
                fixture_id=f2,
                market_code="crs",
                selection_code="2:0",
                locked_odds=6.50,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(create_app(settings=settings)) as client:
        resp = client.get("/api/v1/bets")
        assert resp.status_code == 200
        by_id = {row["id"]: row for row in resp.json()}

        legacy_view = by_id[legacy_id]
        assert legacy_view["ev_snapshot"]["prob_model"] == 0.45
        assert legacy_view["ev_snapshot"]["prob_consensus"] == 0.44
        assert legacy_view["conservative_prob"] is None
        assert legacy_view["walk_away_floor"] is None
        # Fallback tax_group from Beijing kickoff day (19:30 UTC -> 2027-01-04 CST):
        assert legacy_view["tax_group"] == "2027-01-04"

        partial_view = by_id[partial_id]
        assert partial_view["conservative_prob"] is None
        assert partial_view["walk_away_floor"] is None


def _write_hhad_calibration_artifact(tmp_path: Path, now_anchor: datetime) -> Path:
    from goalx_backend.modelling import identification

    artifact_path = tmp_path / "cal_t05.json"
    global_bucket = calibrated.Bucket(
        market="hhad",
        price_band=calibrated.WILDCARD_BAND,
        tier=calibrated.WILDCARD_TIER,
        horizon=calibrated.WILDCARD_HORIZON,
        dimensions=calibrated.WILDCARD_DIMENSIONS,
    )
    cell = calibrated.Cell(
        version="cal-t05-v1",
        model=calibrated.MODEL,
        policy=identification.PROFILE,
        bucket=global_bucket,
        available=now_anchor - timedelta(hours=2),
        expires=now_anchor + timedelta(days=14),
        floor=0.018,
        shocks=((0.01, -0.01, 0.0, 0.0),),
        validated=True,
        support_matches=120,
        support_weeks=12,
        baseline_micro_sigma=0.014,
    )
    artifact = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version=identification.PROFILE,
        train_window_bounds=(
            (now_anchor - timedelta(days=180)).date().isoformat(),
            (now_anchor - timedelta(days=1)).date().isoformat(),
        ),
        touch_registration_id="t05-dev-manifest",
        available=now_anchor - timedelta(hours=2),
        expires=now_anchor + timedelta(days=14),
        cells={global_bucket: cell},
    )
    calibrated.write_calibration_artifact(artifact_path, artifact)
    return artifact_path


def _build_hhad_reference_pages(
    fid: int,
    cut: datetime,
    kickoff: datetime,
    quote_state: dict[str, float],
) -> dict[str, supply.Page]:
    target = supply.Target(
        fid=fid,
        sid=f"9900{fid}",
        confirmed_at=cut - timedelta(hours=3),
        kickoff=kickoff,
        cutoff=cut,
        teams=("阿森纳", "切尔西", "英超"),
    )
    common = {
        "requested": cut - timedelta(seconds=15),
        "received": cut - timedelta(seconds=10),
        "published": cut - timedelta(seconds=15),
        "digest": "e" * 64,
        "ref": f"raw://t05-{fid}",
    }
    h_odds = quote_state["home_1x2"]
    d_odds = quote_state["draw_1x2"]
    a_odds = quote_state["away_1x2"]
    return {
        "1x2": supply.Page(
            target=target,
            market="1x2",
            prices=(
                supply.Price(
                    bookmaker="srct:1x2:177",
                    values=(h_odds, d_odds, a_odds),
                    moved=cut - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:1x2:545",
                    values=(h_odds + 0.01, d_odds - 0.02, a_odds),
                    moved=cut - timedelta(minutes=2),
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
                    values=(0.75, 0.88, 1.02),
                    moved=cut - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ah:3",
                    values=(0.75, 0.89, 1.01),
                    moved=cut - timedelta(minutes=2),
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
                    values=(2.75, 0.92, 0.98),
                    moved=cut - timedelta(minutes=2),
                ),
                supply.Price(
                    bookmaker="srct:ou:3",
                    values=(2.75, 0.93, 0.97),
                    moved=cut - timedelta(minutes=2),
                ),
            ),
            **common,
        ),
    }


def _seed_hhad_fixture_on_sale(
    layout: StorageLayout,
    kickoff: datetime,
    now_anchor: datetime,
) -> int:
    conn = db_mod.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        t_home = fx_store.upsert_team(conn, "阿森纳")
        t_away = fx_store.upsert_team(conn, "切尔西")
        fid = fx_store.upsert_fixture(conn, comp, kickoff.isoformat(), t_home, t_away)
        fx_store.upsert_match_code(
            conn,
            MatchCodeInput(
                fixture_id=fid,
                kind="jingcai",
                business_date="2027-01-03",
                code="周日005",
            ),
        )
        fx_store.append_sale_status(
            conn,
            SaleStatusInput(
                fixture_id=fid,
                market_code="hhad",
                sale_state="on_sale",
                single_eligible=True,
                observed_at=(now_anchor - timedelta(minutes=5)).isoformat(),
            ),
        )
        conn.commit()
        return fid
    finally:
        conn.close()


@pytest.mark.usefixtures("official_page")
def test_create_bet_persists_pit_receipt_outside_write_tx_and_resists_lookahead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seam 1 PIT & lock safety: POST /api/v1/bets computes receipt before DML tx."""
    from apps.backend.tests.fixtures import decision_pages

    now_anchor = datetime.now(UTC)
    kickoff = (now_anchor + timedelta(days=1)).replace(microsecond=0)
    artifact_path = _write_hhad_calibration_artifact(tmp_path, now_anchor)

    layout, settings = _init_v2_env(tmp_path, calibration_artifact_path=artifact_path)
    fid = _seed_hhad_fixture_on_sale(layout, kickoff, now_anchor)

    quote_state = {"home_1x2": 1.62, "draw_1x2": 4.10, "away_1x2": 5.20}

    monkeypatch.setattr(supply, "menu_receipt", decision_pages.receipt)
    monkeypatch.setattr(decision, "official_face", decision_pages.face)
    monkeypatch.setattr(
        supply,
        "latest",
        lambda _c, cuts_by_fid: {
            k_fid: _build_hhad_reference_pages(fid, cut, kickoff, quote_state)
            for k_fid, cut in cuts_by_fid.items()
            if k_fid == fid
        },
    )

    real_read_book = decision.read_book
    in_tx_flags: list[bool] = []

    def _spy_read_book(db_conn, *args, **kwargs):
        in_tx_flags.append(bool(db_conn.in_transaction))
        return real_read_book(db_conn, *args, **kwargs)

    monkeypatch.setattr(decision, "read_book", _spy_read_book)

    with TestClient(create_app(settings=settings)) as client:
        # Create live HHAD(-1) bet WITHOUT valuation_id on payload:
        create_resp = client.post(
            "/api/v1/bets",
            json={
                "mode": "live",
                "stake": 200.0,
                "legs": [
                    {
                        "fixture_id": fid,
                        "market_code": "hhad",
                        "selection_code": "h",
                        "locked_odds": 2.65,
                        "goal_line": -1.0,
                    }
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert in_tx_flags, "expected decision.read_book to run for PIT receipt"
        assert all(flag is False for flag in in_tx_flags), (
            "pricing inference must never run inside an open SQLite write transaction"
        )
        assert created["conservative_prob"] is not None
        assert created["conservative_prob"] > 0.0
        assert created["walk_away_floor"] is not None
        assert created["walk_away_floor"] == (
            math.ceil((1.0 / created["conservative_prob"]) * 100.0 - 1e-12) / 100.0
        )
        assert created["tax_group"] == "2027-01-03"

        locked_prob = created["conservative_prob"]
        locked_floor = created["walk_away_floor"]

        # Verify persisted in bet_legs.meta:
        check_conn = db_mod.connect(layout.workstation_db_path, readonly=True)
        try:
            meta_raw = check_conn.execute(
                "SELECT meta FROM bet_legs WHERE bet_id = ?",
                (created["id"],),
            ).fetchone()["meta"]
            assert meta_raw is not None
            meta_obj = json.loads(meta_raw)
            assert "valuation_receipt" in meta_obj
        finally:
            check_conn.close()

        # Future-sentinel post-lock drift must NOT change the locked bet's floor:
        quote_state["home_1x2"] = 3.80
        quote_state["draw_1x2"] = 3.50
        quote_state["away_1x2"] = 1.95
        listed = client.get("/api/v1/bets").json()
        reloaded = next(item for item in listed if item["id"] == created["id"])
        assert reloaded["conservative_prob"] == pytest.approx(locked_prob, abs=1e-9)
        assert reloaded["walk_away_floor"] == locked_floor


@pytest.mark.usefixtures("official_page")
def test_parlay_bet_view_matches_ticket_valuation_rho_stress_and_live_tax(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-2 & Spec (c).2: same-comp same-date parlay BetView == ticket-valuation."""
    from apps.backend.tests.fixtures import decision_pages

    from goalx_backend.betting.pricing_gate import (
        DEFAULT_RHO_STRESS_SAME_COMP_DATE,
        ParlayLegCorrelationMeta,
        resolve_max_pairwise_rho_stress,
    )
    from goalx_backend.modelling import identification

    now_anchor = datetime.now(UTC)
    bdate = now_anchor.date().isoformat()
    kickoff_a = (now_anchor + timedelta(days=1)).replace(microsecond=0)
    kickoff_b = kickoff_a + timedelta(hours=2)

    artifact_path = tmp_path / "cal_parlay_t05.json"
    cells = {}
    for mkt, ver_suffix in (("hhad", "hhad-c1"), ("ttg", "ttg-c1")):
        bkt = calibrated.Bucket(
            market=mkt,
            price_band=calibrated.WILDCARD_BAND,
            tier=calibrated.WILDCARD_TIER,
            horizon=calibrated.WILDCARD_HORIZON,
            dimensions=calibrated.WILDCARD_DIMENSIONS,
        )
        cells[bkt] = calibrated.Cell(
            version=f"cal-t05-{ver_suffix}",
            model=calibrated.MODEL,
            policy=identification.PROFILE,
            bucket=bkt,
            available=now_anchor - timedelta(hours=2),
            expires=now_anchor + timedelta(days=14),
            floor=0.025,
            shocks=((0.02, -0.01, 0.0, 0.0),),
            validated=True,
            support_matches=120,
            support_weeks=12,
            baseline_micro_sigma=0.014,
        )
    artifact = calibrated.CalibrationArtifact.build(
        model_version=calibrated.MODEL,
        policy_version=identification.PROFILE,
        train_window_bounds=(
            (now_anchor - timedelta(days=180)).date().isoformat(),
            (now_anchor - timedelta(days=1)).date().isoformat(),
        ),
        touch_registration_id="t05-parlay-parity",
        available=now_anchor - timedelta(hours=2),
        expires=now_anchor + timedelta(days=14),
        cells=cells,
    )
    calibrated.write_calibration_artifact(artifact_path, artifact)

    layout, settings = _init_v2_env(tmp_path, calibration_artifact_path=artifact_path)
    conn = db_mod.connect(layout.workstation_db_path, writable_peers=True)
    try:
        comp = fx_store.upsert_competition(conn, "英超", tier=Tier.TIER1)
        t1 = fx_store.upsert_team(conn, "阿森纳")
        t2 = fx_store.upsert_team(conn, "切尔西")
        t3 = fx_store.upsert_team(conn, "利物浦")
        t4 = fx_store.upsert_team(conn, "热刺")
        t5 = fx_store.upsert_team(conn, "曼城")
        t6 = fx_store.upsert_team(conn, "维拉")
        fid_a = fx_store.upsert_fixture(conn, comp, kickoff_a.isoformat(), t1, t2)
        fid_b = fx_store.upsert_fixture(conn, comp, kickoff_b.isoformat(), t3, t4)
        fid_in_flight = fx_store.upsert_fixture(
            conn, comp, kickoff_a.isoformat(), t5, t6
        )
        for fid_i, code_i in (
            (fid_a, "周六001"),
            (fid_b, "周六002"),
            (fid_in_flight, "周六003"),
        ):
            fx_store.upsert_match_code(
                conn,
                MatchCodeInput(
                    fixture_id=fid_i,
                    kind="jingcai",
                    business_date=bdate,
                    code=code_i,
                ),
            )
        fx_store.append_sale_status(
            conn,
            SaleStatusInput(
                fixture_id=fid_a,
                market_code="hhad",
                sale_state="on_sale",
                single_eligible=True,
                observed_at=(now_anchor - timedelta(minutes=5)).isoformat(),
            ),
        )
        fx_store.append_sale_status(
            conn,
            SaleStatusInput(
                fixture_id=fid_b,
                market_code="ttg",
                sale_state="on_sale",
                single_eligible=True,
                observed_at=(now_anchor - timedelta(minutes=5)).isoformat(),
            ),
        )
        # Seed existing live bet in same tax_group (bdate) occupying ¥9,200 gross:
        in_flight_id = bt_store.create_bet(conn, BetMode.LIVE, MarketKind.FIXED, 4600.0)
        bt_store.add_leg(
            conn,
            in_flight_id,
            LegInput(
                fixture_id=fid_in_flight,
                market_code="had",
                selection_code="h",
                locked_odds=2.00,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    quote_state = {"home_1x2": 1.62, "draw_1x2": 4.10, "away_1x2": 5.20}
    monkeypatch.setattr(
        supply, "menu_receipt", lambda c, _at: decision_pages.receipt(c, now_anchor)
    )
    monkeypatch.setattr(
        decision,
        "official_face",
        lambda c, p, f, _at: decision_pages.face(c, p, f, now_anchor),
    )
    monkeypatch.setattr(
        supply,
        "latest",
        lambda _c, cuts_by_fid: {
            k_fid: _build_hhad_reference_pages(
                k_fid,
                now_anchor,
                kickoff_a if k_fid == fid_a else kickoff_b,
                quote_state,
            )
            for k_fid in cuts_by_fid
            if k_fid in (fid_a, fid_b)
        },
    )

    eff_rho = resolve_max_pairwise_rho_stress(
        [
            ParlayLegCorrelationMeta(
                fixture_id=fid_a, competition="英超", business_date=bdate
            ),
            ParlayLegCorrelationMeta(
                fixture_id=fid_b, competition="英超", business_date=bdate
            ),
        ]
    )
    assert eff_rho >= DEFAULT_RHO_STRESS_SAME_COMP_DATE  # >= 0.08

    with TestClient(create_app(settings=settings)) as client:
        # 1. Read server-priced valuation_ids via research endpoint or read_book:
        ro_conn = db_mod.connect(layout.workstation_db_path, readonly=True)
        try:
            loaded_cal = calibrated.load_calibration_artifact(
                artifact_path, expected_model=calibrated.MODEL
            )
            book = decision.read_book(
                ro_conn, now_anchor, [fid_a, fid_b], loaded_calibration=loaded_cal
            )
            val_a = book[(fid_a, "hhad", "h")].value
            val_b = book[(fid_b, "ttg", "2")].value
            assert isinstance(val_a, CanonicalSelectionValuation)
            assert isinstance(val_b, CanonicalSelectionValuation)
        finally:
            ro_conn.close()

        # Stake ¥120 * (1.90 * 4.50 = 8.55) = ¥1,026 gross; plus ¥9,200 in-flight =
        # ¥10,226 combined gross -> dead_zone!
        tv_resp = client.post(
            "/api/v1/bets/ticket-valuation",
            json={
                "ticket_id": "parlay-parity-1",
                "mode": "live",
                "stake": 120.0,
                "legs": [
                    {
                        "fixture_id": fid_a,
                        "market_code": "hhad",
                        "selection_code": "h",
                        "goal_line": -1.0,
                        "quoted_odds": val_a.quoted_odds,
                        "valuation_id": val_a.valuation_id,
                    },
                    {
                        "fixture_id": fid_b,
                        "market_code": "ttg",
                        "selection_code": "2",
                        "goal_line": None,
                        "quoted_odds": val_b.quoted_odds,
                        "valuation_id": val_b.valuation_id,
                    },
                ],
            },
        )
        assert tv_resp.status_code == 200, tv_resp.text
        tv_joint = tv_resp.json()
        assert tv_joint["cliff"]["zone"] == "dead_zone"

        # Create the same 2-leg live parlay (without valuation_id so manual back-record
        # creation isn't blocked by dead_zone, while PIT receipts attach cleanly):
        create_resp = client.post(
            "/api/v1/bets",
            json={
                "mode": "live",
                "stake": 120.0,
                "legs": [
                    {
                        "fixture_id": fid_a,
                        "market_code": "hhad",
                        "selection_code": "h",
                        "goal_line": -1.0,
                        "locked_odds": val_a.quoted_odds,
                    },
                    {
                        "fixture_id": fid_b,
                        "market_code": "ttg",
                        "selection_code": "2",
                        "locked_odds": val_b.quoted_odds,
                    },
                ],
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert created["conservative_prob"] == pytest.approx(
            round(tv_joint["p_lower"], 6), abs=1e-6
        )
        assert created["walk_away_floor"] == tv_joint["cliff"]["walk_away_odds_floor"]
