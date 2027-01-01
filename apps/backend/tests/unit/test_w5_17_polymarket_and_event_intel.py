from __future__ import annotations

import ast
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from goalx_backend import tasks
from goalx_backend.config import Settings
from goalx_backend.data import corpus_duckdb
from goalx_backend.data import pool as pool_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import polymarket as pm
from goalx_backend.data.ingest import srct_shift
from goalx_backend.db import migrate
from goalx_backend.evaluation import polymarket_replay as pmr
from goalx_backend.evaluation.pricing_confirmation import evaluate_pool_regime
from goalx_backend.llm.event_trigger import (
    EventTriggerContext,
    IntelObservationRef,
    build_grounded_evidence_summary,
    should_trigger_event_intel,
)
from goalx_backend.main import create_app


@pytest.fixture(autouse=True)
def _pin_polymarket_disk_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pm, "_default_disk_free_bytes", lambda _p: 1 << 40)


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        db_path=tmp_path / "goalx.db",
        corpus_root=tmp_path / "corpus",
        environment="testing",
    )


def _init_db(settings: Settings) -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    return conn


def test_polymarket_module_has_zero_write_or_wallet_imports() -> None:
    """R6 红线：polymarket.py 零钱包 SDK、零私钥、零签名、零网络写方法。"""
    source_path = Path(pm.__file__)
    text = source_path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    forbidden_modules = {"web3", "eth_account", "py_clob_client", "eth_keys", "wallet"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                assert root not in forbidden_modules
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            assert root not in forbidden_modules
    lowered = text.lower()
    for forbidden_call in (".post(", ".put(", ".delete(", "sign_order", "private_key"):
        assert forbidden_call not in lowered


def test_polymarket_semantics_vwap_exact_and_pit_shadow_replay() -> None:
    """R6 主实例：90m_3way/to_advance 隔离 + 500 USDC VWAP 0.5288 + PIT 截断。"""
    t0 = datetime(2026, 12, 25, 18, 0, 0, tzinfo=UTC)
    m_90m = pm.build_market_record(
        market_id="cond-90m",
        title="Arsenal vs Bayern",
        rules_text=(
            "Resolves based on regular time 90 minutes plus stoppage time; "
            "extra time and penalties do not count. "
            "If postponed more than 48 hours, resolves 50-50."
        ),
        observed_at=t0,
    )
    assert m_90m.contract_semantics == "90m_3way"
    assert m_90m.comparable_to_90m_had is True
    assert m_90m.postponement_clause is not None
    assert "48 hours" in m_90m.postponement_clause
    assert len(m_90m.rules_hash) == 64

    m_adv = pm.build_market_record(
        market_id="cond-adv",
        title="Arsenal to advance vs Bayern",
        rules_text=(
            "Resolves YES if Arsenal qualify for the next round including extra time."
        ),
        observed_at=t0,
    )
    assert m_adv.contract_semantics == "to_advance"
    assert m_adv.comparable_to_90m_had is False

    assert pm.classify_contract_semantics("Unknown market", "") == "unmapped_rule"
    assert (
        pm.classify_contract_semantics(
            "Champions League Winner", "Team to lift the trophy as champion."
        )
        == "outright"
    )
    assert (
        pm.classify_contract_semantics(
            "Arsenal -1.5", "Asian handicap spread in 90 minutes regular time."
        )
        == "ah_90m"
    )
    assert (
        pm.classify_contract_semantics(
            "Total goals O/U 2.5", "Over/under total goals in regular time."
        )
        == "ou_90m"
    )

    # Exact 500 USDC VWAP: 120@0.52 + 350@0.53 + 30@0.55 = 264.4 / 500 = 0.5288
    asks = (
        pm.OrderbookLevel(price=0.55, size_usdc=800.0),
        pm.OrderbookLevel(price=0.52, size_usdc=120.0),
        pm.OrderbookLevel(price=0.53, size_usdc=350.0),
    )
    fill_500 = pmr.simulate_vwap_fill(asks, 500.0)
    assert fill_500.fully_filled is True
    assert fill_500.levels_consumed == 3
    assert fill_500.vwap_price == pytest.approx(0.5288, abs=1e-6)
    assert fill_500.slippage_vs_top == pytest.approx(0.0088, abs=1e-6)

    # Semantic mismatch hard-blocked in shadow replay
    sig_adv = pmr.SharpMoveSignal(
        fixture_key="ars-bay",
        market_id="cond-adv",
        triggered_at=t0,
        fair_prob_90m=0.55,
        contract_semantics="to_advance",
    )
    frame_ok = pm.OrderbookSnapshot(
        market_id="cond-90m",
        observed_at=t0 + timedelta(seconds=5),
        bids=(pm.OrderbookLevel(price=0.51, size_usdc=200.0),),
        asks=asks,
    )
    blocked = pmr.replay_lead_lag_shadow(sig_adv, [frame_ok])
    assert blocked.status == "blocked_semantic_mismatch"
    assert blocked.net_edge is None

    # PIT decision_cutoff invariance: future frame after cutoff must be ignored
    sig_90m = pmr.SharpMoveSignal(
        fixture_key="ars-bay",
        market_id="cond-90m",
        triggered_at=t0,
        fair_prob_90m=0.55,
        contract_semantics="90m_3way",
    )
    future_frame = pm.OrderbookSnapshot(
        market_id="cond-90m",
        observed_at=t0 + timedelta(seconds=60),
        bids=(pm.OrderbookLevel(price=0.40, size_usdc=500.0),),
        asks=(pm.OrderbookLevel(price=0.41, size_usdc=500.0),),
    )
    res_cut = pmr.replay_lead_lag_shadow(
        sig_90m,
        [frame_ok, future_frame],
        reaction_delay_seconds=3.0,
        notional_usdc=500.0,
        decision_cutoff=t0 + timedelta(seconds=10),
    )
    assert res_cut.status == "simulated"
    assert res_cut.vwap_price == pytest.approx(0.5288, abs=1e-6)
    assert res_cut.net_edge == pytest.approx(0.55 - 0.5288, abs=1e-6)

    # Frame strictly after cutoff yields no_eligible_frame
    res_none = pmr.replay_lead_lag_shadow(
        sig_90m,
        [future_frame],
        reaction_delay_seconds=3.0,
        decision_cutoff=t0 + timedelta(seconds=10),
    )
    assert res_none.status == "no_eligible_frame"

    assert pm.listed_polymarket_sids(
        [("1001", "90m_3way"), ("1002", "unmapped_rule"), ("", "90m_3way")]
    ) == frozenset({"1001"})


def test_polymarket_parsers_silver_roundtrip_and_shadow_api(tmp_path: Path) -> None:
    """Bronze/Silver round-trip into isolated CorpusStore + lock-free shadow API."""
    settings = _make_settings(tmp_path)
    _init_db(settings).close()
    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 25, 18, 0, 0, tzinfo=UTC)
    market = pm.parse_gamma_market_payload(
        {
            "conditionId": "pm-90m-1",
            "question": "Arsenal vs Bayern 90m",
            "description": "Regular time 90 minutes. Postponed >48 hours => 50-50.",
            "orderPriceMinTickSize": 0.01,
            "takerBaseFee": 0.0,
        },
        observed_at=t0,
    )
    adv_market = pm.parse_gamma_market_payload(
        {
            "conditionId": "pm-adv-2",
            "question": "Arsenal to advance",
            "description": "To advance including extra time and penalty shootout.",
        },
        observed_at=t0,
    )
    book_1 = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-90m-1",
            "timestamp": "2026-12-25T18:00:00Z",
            "bids": [{"price": "0.51", "size": "200"}],
            "asks": [
                {"price": "0.52", "size": "120"},
                {"price": "0.53", "size": "350"},
                {"price": "0.55", "size": "800"},
            ],
        },
        observed_at=t0,
    )
    book_2 = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-adv-2",
            "bids": [["0.60", "300"]],
            "asks": [["0.62", "500"]],
        },
        observed_at=t0,
    )
    trade = pm.parse_clob_trade_payload(
        {
            "market": "pm-90m-1",
            "id": "tr-1",
            "side": "buy",
            "price": "0.52",
            "size": "100",
            "timestamp": "2026-12-25T18:00:01Z",
        },
        market_id="pm-90m-1",
        observed_at=t0,
    )
    counts = pm.record_polymarket_snapshots(
        store,
        markets=[market, adv_market],
        orderbooks=[book_1, book_2],
        trades=[trade],
        fixture_ids={"pm-90m-1": 101, "pm-adv-2": 101},
        observed_at=t0,
    )
    # Second incremental snapshot must accumulate rather than overwrite prior tape
    t1 = t0 + timedelta(minutes=5)
    book_1_later = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-90m-1",
            "timestamp": "2026-12-25T18:05:00Z",
            "bids": [{"price": "0.52", "size": "250"}],
            "asks": [{"price": "0.54", "size": "500"}],
        },
        observed_at=t1,
    )
    pm.record_polymarket_snapshots(store, orderbooks=[book_1_later], observed_at=t1)
    store.close()
    assert counts == {"markets": 2, "orderbooks": 2, "trades": 1}

    with (
        patch.object(corpus_duckdb, "get_settings", return_value=settings),
        TestClient(create_app(settings)) as client,
    ):
        # PIT as_of=18:01Z sees t0 book (VWAP 0.5288), not t1 book (0.54)
        resp = client.get(
            "/api/v1/polymarket/shadow",
            params={"fixture_id": 101, "as_of": "2026-12-25T18:01:00Z"},
        )
        assert resp.status_code == 200
        items = resp.json()
        assert len(items) == 2
        by_id = {it["market_id"]: it for it in items}
        assert by_id["pm-90m-1"]["comparable_to_90m_had"] is True
        vwap_500 = next(
            q for q in by_id["pm-90m-1"]["vwap_ladder"] if q["notional_usdc"] == 500.0
        )
        assert vwap_500["vwap_price"] == pytest.approx(0.5288, abs=1e-6)
        # Non-90m_3way must have comparable=False and net_edge=None
        assert by_id["pm-adv-2"]["comparable_to_90m_had"] is False
        assert by_id["pm-adv-2"]["net_edge"] is None
        # Later as_of sees updated book (0.54), proving both snapshots persisted
        resp_later = client.get(
            "/api/v1/polymarket/shadow",
            params={"fixture_id": 101, "as_of": "2026-12-25T19:00:00Z"},
        )
        by_id_later = {it["market_id"]: it for it in resp_later.json()}
        vwap_later = next(
            q
            for q in by_id_later["pm-90m-1"]["vwap_ladder"]
            if q["notional_usdc"] == 500.0
        )
        assert vwap_later["vwap_price"] == pytest.approx(0.54, abs=1e-6)


def test_event_trigger_gate_and_mandatory_citations() -> None:
    """D-2：常规联赛拒收；三类高杠杆事件触发；零引用拒收；提示限幅。"""
    t0 = datetime(2026, 12, 25, 16, 0, 0, tzinfo=UTC)
    routine = EventTriggerContext(fixture_id="fix-1")
    assert should_trigger_event_intel(routine).triggered is False

    cite = IntelObservationRef.from_snippet(
        source="official_xi",
        observed_at=t0,
        snippet="Starting CB ruled out 75m before kickoff.",
    )
    assert len(cite.content_hash) == 64

    with pytest.raises(ValueError, match="未命中"):
        build_grounded_evidence_summary(routine, [cite], summary_text="routine note")

    triggered = EventTriggerContext(
        fixture_id="fix-2",
        is_knockout_or_final_round=True,
        lineup_value_drop_pct=16.5,
        cross_source_divergence=0.08,
    )
    dec = should_trigger_event_intel(triggered)
    assert dec.triggered is True
    assert set(dec.reasons) == {
        "knockout_or_final_round_incentive",
        "lineup_value_drop_ge_15pct",
        "cross_source_divergence",
    }
    with pytest.raises(ValueError, match="缺少强制引用"):
        build_grounded_evidence_summary(triggered, [], summary_text="no citation")

    summary = build_grounded_evidence_summary(
        triggered,
        [cite],
        summary_text="Key CB missing; defensive downgrade hint.",
        suggested_delta_s=0.9,
        suggested_delta_tau=-0.9,
    )
    assert summary.live_track_applied is False
    assert summary.suggested_delta_s == 0.25
    assert summary.suggested_delta_tau == -0.30


def test_pool_regime_and_public_share_drift_pit(tmp_path: Path) -> None:
    """单源 dormant/active 判定 + 赛前多时点 PublicShare 漂移 PIT 截断。"""
    assert evaluate_pool_regime(None, None) == ("dormant", None)
    assert evaluate_pool_regime(10_000_000.0, 0.0) == ("dormant", 0.65)
    regime, ratio = evaluate_pool_regime(
        20_000_000.0, 18_000_000.0, bonus_yuan=6_000_000.0
    )
    assert regime == "active"
    assert ratio is not None
    assert ratio > 1.0

    settings = _make_settings(tmp_path)
    conn = _init_db(settings)
    pid = pool_store.upsert_pool_period(conn, "ttt14", "26181", "2026-12-26T12:00:00Z")
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.40, "1": 0.30, "0": 0.30}
            )
        ],
        origin="estimated",
        source="test",
        captured_at="2026-12-26T09:00:00Z",
    )
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.48, "1": 0.28, "0": 0.24}
            )
        ],
        origin="estimated",
        source="test",
        captured_at="2026-12-26T11:30:00Z",
    )
    # Post-cutoff sentinel must not leak into PIT drift
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.80, "1": 0.10, "0": 0.10}
            )
        ],
        origin="estimated",
        source="test",
        captured_at="2026-12-26T13:00:00Z",
    )
    pool_store.upsert_pool_state(
        conn,
        pid,
        sales_amount=20_000_000.0,
        rollover_in=18_000_000.0,
        prize_tiers=None,
        published_at="2026-12-26T08:00:00Z",
        source="agent",
    )
    conn.commit()

    assert (
        pool_store.public_share_snapshot_count(
            conn, pid, cutoff_utc="2026-12-26T12:00:00Z"
        )
        == 2
    )
    drift = pool_store.public_share_drift_by_match(
        conn, pid, cutoff_utc="2026-12-26T12:00:00Z"
    )
    assert drift[1] == {"h": 0.08, "d": -0.02, "a": -0.06}
    conn.close()

    with TestClient(create_app(settings)) as client:
        periods = client.get("/api/v1/pool/periods").json()
        assert periods[0]["pool_regime"] == "active"
        assert periods[0]["effective_return_ratio"] == pytest.approx(1.55, abs=1e-4)
        detail = client.get("/api/v1/pool/periods/26181").json()
        assert detail["pool_regime"] == "active"
        # Post-deadline sentinel at 13:00:00Z must NOT leak into pre-deadline PIT API
        assert detail["share_snapshot_count"] == 2
        assert detail["share_drift"]["1"] == {"h": 0.08, "d": -0.02, "a": -0.06}


def test_tasks_srct_shift_run_forwards_pool_and_polymarket_sids(tmp_path: Path) -> None:
    """tasks.srct_shift_run 透传 listed_pool_sids / listed_polymarket_sids。"""
    settings = _make_settings(tmp_path)
    _init_db(settings).close()
    captured: dict[str, object] = {}

    def fake_run_shift(store: object, resolved: object, client: object, **kw: object):
        captured.update(kw)
        return srct_shift.ShiftStats(run_at="2026-12-25T18:00:00+00:00")

    with (
        patch.object(srct_shift, "run_shift", side_effect=fake_run_shift),
        patch.object(tasks, "mapping_sync", return_value={}),
        patch.object(tasks, "srct_remat_run", return_value={}),
    ):
        tasks.srct_shift_run(
            settings=settings,
            listed_pool_sids=frozenset({"9001"}),
            listed_polymarket_sids=frozenset({"9002"}),
        )
    assert captured["listed_pool_sids"] == frozenset({"9001"})
    assert captured["listed_polymarket_sids"] == frozenset({"9002"})


def test_review_regressions_semantics_offsets_outcomes_and_bonus(
    tmp_path: Path,
) -> None:
    """三轴审查回归：衍生玩法隔离、+08:00/亚秒 PIT、多结果匹配与 bonus_yuan 唤醒。"""
    # 1) BTTS/DNB/corners 等非三项玩法不得误归为 90m_3way
    for title in (
        "Arsenal vs Bayern — Both Teams to Score",
        "Arsenal Draw No Bet",
        "Arsenal vs Bayern Total Corners",
        "Exact Score 2-1",
    ):
        assert (
            pm.classify_contract_semantics(
                title,
                "90 minutes regular time; extra time and penalties do not count.",
            )
            == "unmapped_rule"
        )
    # 规则脚注含 "do not count" 不得掩盖标题中的 "to advance"
    assert (
        pm.classify_contract_semantics(
            "Arsenal to advance vs Bayern",
            "Note: regular time markets say extra time and penalties do not count.",
        )
        == "to_advance"
    )
    # 规则中 "under 48 hours" 不得将合法 90m_3way 误判为 ou_90m
    assert (
        pm.classify_contract_semantics(
            "Arsenal vs Bayern",
            "Resolves on 90 minutes regular time. If postponed under 48 hours, waits.",
        )
        == "90m_3way"
    )

    # 2) 多结果 h/d/a 精确配对 + fee_bps 扣费 + +08:00 偏移 & 亚秒 PIT 截断
    settings = _make_settings(tmp_path)
    conn = _init_db(settings)
    store = CorpusStore(settings.corpus_root)
    t0 = datetime(2026, 12, 25, 18, 0, 0, tzinfo=UTC)
    m_home = pm.parse_gamma_market_payload(
        {
            "conditionId": "pm-h",
            "question": "Arsenal win 90m",
            "description": "90 minutes regular time.",
            "outcome": "home",
            "takerBaseFee": 200,
        },
        observed_at=t0,
    )
    m_draw = pm.parse_gamma_market_payload(
        {
            "conditionId": "pm-d",
            "question": "Arsenal vs Bayern draw 90m",
            "description": "90 minutes regular time.",
            "outcome": "draw",
        },
        observed_at=t0,
    )
    book_h = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-h",
            "bids": [{"price": "0.51", "size": "200"}],
            "asks": [{"price": "0.52", "size": "500"}],
        },
        observed_at=t0,
    )
    book_d = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-d",
            "bids": [{"price": "0.24", "size": "200"}],
            "asks": [{"price": "0.25", "size": "500"}],
        },
        observed_at=t0,
    )
    pm.record_polymarket_snapshots(
        store,
        markets=[m_home, m_draw],
        orderbooks=[book_h, book_d],
        fixture_ids={"pm-h": 77, "pm-d": 77},
        observed_at=t0,
    )
    # 同刻重录未传 fixture_ids/outcome 不得清空既有绑定
    m_home_bare = pm.build_market_record(
        market_id="pm-h",
        title="Arsenal win 90m",
        rules_text="90 minutes regular time.",
        observed_at=t0,
        fee_bps=200.0,
        outcome=None,
    )
    pm.record_polymarket_snapshots(store, markets=[m_home_bare], observed_at=t0)
    # 未来帧 18:05Z 不得被 2026-12-26T02:00:00+08:00 (==18:00Z) 泄漏
    book_h_future = pm.parse_clob_orderbook_payload(
        {
            "market": "pm-h",
            "bids": [{"price": "0.30", "size": "200"}],
            "asks": [{"price": "0.31", "size": "500"}],
        },
        observed_at=t0 + timedelta(minutes=5),
    )
    pm.record_polymarket_snapshots(store, orderbooks=[book_h_future], observed_at=t0)
    store.close()

    with patch.object(corpus_duckdb, "get_settings", return_value=settings):
        with corpus_duckdb.reader() as duck_con:
            from goalx_backend.api.polymarket import build_shadow_market_views

            views = build_shadow_market_views(
                duck_con,
                fixture_id=77,
                as_of="2026-12-26T02:00:00+08:00",
                fair_probs_90m={"h": 0.55, "d": 0.27, "a": 0.18},
            )
        by_id = {v.market_id: v for v in views}
        assert by_id["pm-h"].outcome == "h"
        assert by_id["pm-h"].fee_bps == 200.0
        # 0.55 - (0.52 + 0.02) = 0.01 (not future 0.31 and not gross 0.03)
        assert by_id["pm-h"].net_edge == pytest.approx(0.01, abs=1e-6)
        assert by_id["pm-d"].outcome == "d"
        assert by_id["pm-d"].fair_prob_90m == pytest.approx(0.27, abs=1e-6)
        assert by_id["pm-d"].net_edge == pytest.approx(0.02, abs=1e-6)

        with TestClient(create_app(settings)) as client:
            bad = client.get(
                "/api/v1/polymarket/shadow",
                params={"as_of": "2026-12-25T18:00:00"},
            )
            assert bad.status_code == 422

    # 3) 负 lineup_value_drop_pct（阵容变强）不得误触发 drop 事件
    strengthened = EventTriggerContext(fixture_id="f-up", lineup_value_drop_pct=-16.5)
    assert should_trigger_event_intel(strengthened).triggered is False

    # 4) SQLite +08:00 截止与 prize_tiers.bonus_yuan 唤醒 API
    pid = pool_store.upsert_pool_period(
        conn, "ttt14", "26182", "2026-12-26T20:00:00+08:00"
    )
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.40, "1": 0.30, "0": 0.30}
            )
        ],
        origin="estimated",
        source="test",
        captured_at="2026-12-26T11:00:00Z",
    )
    pool_store.insert_public_shares(
        conn,
        pid,
        [
            pool_store.PoolShareInput(
                match_seq=1, shares={"3": 0.90, "1": 0.05, "0": 0.05}
            )
        ],
        origin="estimated",
        source="test",
        captured_at="2026-12-26T13:00:00+00:00",
    )
    pool_store.upsert_pool_state(
        conn,
        pid,
        sales_amount=10_000_000.0,
        rollover_in=0.0,
        prize_tiers={"bonus_yuan": 6_000_000.0},
        published_at="2026-12-26T08:00:00Z",
        source="agent",
    )
    conn.commit()
    conn.close()

    with TestClient(create_app(settings)) as client:
        detail = client.get("/api/v1/pool/periods/26182").json()
        assert detail["pool_regime"] == "active"
        assert detail["bonus_yuan"] == 6_000_000.0
        assert detail["effective_return_ratio"] == pytest.approx(1.25, abs=1e-4)
        # 13:00Z > 20:00+08:00 (12:00Z) must be excluded
        assert detail["share_snapshot_count"] == 1
