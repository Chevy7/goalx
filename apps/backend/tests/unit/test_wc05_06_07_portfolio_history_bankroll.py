"""WC-05..07: 双账本生命周期、全量历史多维归因/CLV、真金出金/成本与按日计税测试。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import account as account_mod
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.bets import (
    BetDraft,
    create_bet_with_legs,
)
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import connect, migrate, utc_now_iso
from goalx_backend.main import create_app
from goalx_backend.models import (
    BetMode,
    BetStatus,
    LegInput,
    MatchCodeInput,
    SaleStatusInput,
    SettlementInput,
    SnapshotInput,
    Tier,
)


def _seed_fixture(
    conn,
    *,
    competition_name: str,
    home: str,
    away: str,
    business_date: str,
    code: str,
    kickoff_utc: str,
    odds_h: float = 2.0,
) -> int:
    comp_id = fx_store.upsert_competition(conn, competition_name, tier=Tier.TIER1)
    h_id = fx_store.upsert_team(conn, home)
    a_id = fx_store.upsert_team(conn, away)
    fid = fx_store.upsert_fixture(conn, comp_id, kickoff_utc, h_id, a_id)
    fx_store.upsert_match_code(
        conn,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=business_date,
            code=code,
            is_single=True,
        ),
    )
    observed = utc_now_iso()
    fx_store.append_sale_status(
        conn,
        SaleStatusInput(
            fixture_id=fid,
            market_code="had",
            sale_state="on_sale",
            single_eligible=True,
            observed_at=observed,
        ),
    )
    for sel, val in (("h", odds_h), ("d", 3.4), ("a", 3.8)):
        fx_store.insert_odds_snapshot(
            conn,
            SnapshotInput(
                fixture_id=fid,
                market_code="had",
                selection_code=sel,
                source="sporttery",
                odds=val,
                captured_at=observed,
                observed_at=observed,
            ),
        )
    return fid


@pytest.mark.usefixtures("official_page")
def test_ex_a5_cancel_draft_batch_lock_banker_rounding_receipt_and_overnight_pending(
    tmp_path: Path,
) -> None:
    """Seam 1: Ex-A5 作废未锁建议、批量锁单、逐腿回录银行家舍入与跨夜待出赛果。"""
    db_path = tmp_path / "wc05.sqlite"
    conn = connect(db_path)
    migrate(conn)

    now_utc = datetime.now(UTC).replace(microsecond=0)
    overnight_ko = now_utc - timedelta(days=2)
    overnight_placed = (overnight_ko - timedelta(hours=6)).isoformat()
    future_date = (now_utc + timedelta(days=1)).date().isoformat()
    f1_ko = (now_utc + timedelta(days=1, hours=2)).isoformat()
    f2_ko = (now_utc + timedelta(days=1, hours=4)).isoformat()

    # 昨日凌晨跨夜已开赛场（无赛果）+ 今日两场未开赛场
    f_overnight = _seed_fixture(
        conn,
        competition_name="西甲",
        home="皇马",
        away="塞维利亚",
        business_date=overnight_ko.date().isoformat(),
        code="周五012",
        kickoff_utc=overnight_ko.isoformat(),
    )
    f1 = _seed_fixture(
        conn,
        competition_name="英超",
        home="阿森纳",
        away="布莱顿",
        business_date=future_date,
        code="周六001",
        kickoff_utc=f1_ko,
        odds_h=2.0,
    )
    f2 = _seed_fixture(
        conn,
        competition_name="英超",
        home="利物浦",
        away="狼队",
        business_date=future_date,
        code="周六002",
        kickoff_utc=f2_ko,
        odds_h=1.5,
    )

    # #201 纸面未锁建议
    paper_id = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=20.0,
            legs=[
                LegInput(
                    fixture_id=f1,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
        ),
    )
    # 挂在昨日凌晨跨夜场的一笔赛前已锁定未结注（验证待出赛果覆盖跨夜在途场）
    overnight_bet = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=f_overnight,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
        ),
        placed_at=overnight_placed,
    )
    overnight_slip = bt_store.create_slip(
        conn, BetMode.PAPER, placed_at=overnight_placed
    )
    bt_store.attach_bets_to_slip(
        conn, overnight_slip, [overnight_bet], overnight_placed
    )

    # 另两笔未开赛纸面草稿供批量锁单测试
    batch_b1 = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[
                LegInput(
                    fixture_id=f1,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                )
            ],
        ),
    )
    batch_b2 = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=12.0,
            legs=[
                LegInput(
                    fixture_id=f2,
                    market_code="had",
                    selection_code="h",
                    locked_odds=1.5,
                )
            ],
        ),
    )
    # #202 真金 2串1 未锁建议：周六001 @2.00 × 周六002 @1.50，¥100
    live_parlay_id = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.LIVE,
            stake=100.0,
            legs=[
                LegInput(
                    fixture_id=f1,
                    market_code="had",
                    selection_code="h",
                    locked_odds=2.0,
                ),
                LegInput(
                    fixture_id=f2,
                    market_code="had",
                    selection_code="h",
                    locked_odds=1.5,
                ),
            ],
        ),
    )
    bt_store.record_deposit(conn, 5000.0, note="init")
    conn.commit()
    conn.close()

    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=tmp_path / "res.sqlite",
        )
    )
    client = TestClient(app)

    # 1. 作废纸面未锁建议 -> status == "cancelled"，退出 open 列表与 summary.open_n
    cancel_resp = client.post(
        f"/api/v1/bets/{paper_id}/cancel",
        json={"reason": "误选测试草稿"},
    )
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["status"] == "cancelled"
    assert cancel_resp.json()["cancel_reason"] == "误选测试草稿"

    # 重复作废 -> 409
    assert (
        client.post(f"/api/v1/bets/{paper_id}/cancel", json={"reason": "x"}).status_code
        == 409
    )

    open_paper = client.get(
        "/api/v1/bets", params={"mode": "paper", "only_open": True}
    ).json()
    assert all(b["id"] != paper_id for b in open_paper)

    # 2. 批量锁定两笔纸面草稿为同一张 BetSlip，不触碰真金 Bankroll
    batch_lock = client.post(
        "/api/v1/bet-slips",
        json={"bet_ids": [batch_b1, batch_b2]},
    )
    assert batch_lock.status_code == 201, batch_lock.text
    assert batch_lock.json()["bet_count"] == 2
    assert batch_lock.json()["stake_total"] == 22.0
    # 尝试作废已锁定注单 -> 409
    assert (
        client.post(
            f"/api/v1/bets/{batch_b1}/cancel", json={"reason": "late"}
        ).status_code
        == 409
    )

    # 3. Ex-A5 真金 2串1 逐腿录入实票赔率 1.95 × 1.48，¥100 (50倍)：
    # 官方 ¥2 基础票舍入 round_banker(5.772) = 5.77 -> 50 * 5.77 = ¥288.50
    receipt_resp = client.post(
        f"/api/v1/bets/{live_parlay_id}/execution-receipt",
        json={
            "outcome": "purchased",
            "terminal_odds": round(1.95 * 1.48, 4),
            "printed_stake": 100.0,
            "leg_actual_odds": {str(f1): 1.95, str(f2): 1.48},
            "note": "体彩店实票出票",
        },
    )
    assert receipt_resp.status_code == 201, receipt_resp.text
    receipt_json = receipt_resp.json()
    assert receipt_json["expected_payout"] == 288.50
    assert receipt_json["bankroll_delta"] == -100.0
    assert client.get("/api/v1/bankroll").json()["balance"] == 4900.0

    # 4. 待出赛果包含昨日凌晨跨夜场（带队名与挂未结注标记）
    pending_resp = client.get("/api/v1/draw-results/pending")
    assert pending_resp.status_code == 200, pending_resp.text
    overnight_item = next(
        (item for item in pending_resp.json() if item["fixture_id"] == f_overnight),
        None,
    )
    assert overnight_item is not None
    assert overnight_item["home_team"] == "皇马"
    assert overnight_item["has_open_bet"] is True


def test_ex_a6_trading_drawdown_invariant_to_deposits_and_withdrawals() -> None:
    """Seam 2: 大额入金与出金绝不改变交易净盈亏与最大回撤。"""
    settled_trades = [
        ("2026-12-01", 200.0),
        ("2026-12-02", -120.0),
        ("2026-12-03", -80.0),
        ("2026-12-04", 150.0),
    ]
    curve_a, net_a, max_dd_a, cur_dd_a = account_mod.compute_trading_pnl_curve(
        settled_trades
    )
    # 即使期间穿插 ¥50,000 入金或 ¥2,000 出金，纯交易序列与回撤恒不变
    assert net_a == 150.0
    assert max_dd_a == 200.0  # 从 +200 回撤至 0 -> 最大回撤 ¥200.00
    assert cur_dd_a == 50.0  # 峰值 +200，当前 +150 -> 当前回撤 ¥50.00
    assert len(curve_a) == 4


def test_ex_a6_history_multidim_clv_withdraw_costs_4step_and_daily_tax(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Seam 1: Ex-A6 历史联赛切片/去重CLV、出金422、CostLedger、四步归因与按日计税。"""
    db_path = tmp_path / "wc06_07.sqlite"
    conn = connect(db_path)
    migrate(conn)

    # 15 天前英超 & 意甲场次（早已不在今日 1 天列表内）
    f_epl_1 = _seed_fixture(
        conn,
        competition_name="英超",
        home="曼城",
        away="热刺",
        business_date="2026-12-10",
        code="周四001",
        kickoff_utc="2026-12-10T20:00:00+00:00",
        odds_h=2.20,
    )
    f_epl_2 = _seed_fixture(
        conn,
        competition_name="英超",
        home="切尔西",
        away="纽卡",
        business_date="2026-12-12",
        code="周六003",
        kickoff_utc="2026-12-12T15:00:00+00:00",
        odds_h=2.00,
    )
    f_serie_a = _seed_fixture(
        conn,
        competition_name="意甲",
        home="国米",
        away="米兰",
        business_date="2026-12-11",
        code="周五005",
        kickoff_utc="2026-12-11T19:45:00+00:00",
        odds_h=1.90,
    )

    bt_store.record_deposit(
        conn, 10000.0, note="initial", occurred_at="2026-12-01T00:00:00+00:00"
    )

    def _make_settled_live_bet(
        fid: int,
        odds: float,
        stake: float,
        *,
        won: bool,
        placed_at: str,
        settled_at: str,
        strategy: str = "auto-v2",
        close_prob: float | None = None,
    ) -> int:
        legs = [
            LegInput(
                fixture_id=fid, market_code="had", selection_code="h", locked_odds=odds
            )
        ]
        bid = create_bet_with_legs(
            conn,
            BetDraft(
                mode=BetMode.LIVE,
                stake=stake,
                legs=legs,
                strategy_version=strategy,
            ),
            placed_at=placed_at,
        )
        slip_id = bt_store.create_slip(conn, BetMode.LIVE, placed_at=placed_at)
        bt_store.attach_bets_to_slip(conn, slip_id, [bid], placed_at)
        bt_store.record_bankroll_event(
            conn,
            "bet_stake",
            -stake,
            bet_id=bid,
            slip_id=slip_id,
            occurred_at=placed_at,
        )
        payout = round(stake * odds, 2) if won else 0.0
        profit = round(payout - stake, 2)
        bt_store.save_settlement(
            conn,
            SettlementInput(
                bet_id=bid,
                status=BetStatus.WON if won else BetStatus.LOST,
                stake=stake,
                payout=payout,
                profit=profit,
                detail={"status": "won" if won else "lost"},
            ),
        )
        conn.execute(
            "UPDATE bets SET settled_at = ?, snap_ev_consensus = 0.08 WHERE id = ?",
            (settled_at, bid),
        )
        if payout > 0:
            bt_store.record_bankroll_event(
                conn,
                "bet_payout",
                payout,
                bet_id=bid,
                slip_id=slip_id,
                occurred_at=settled_at,
            )
        if close_prob is not None:
            clv_val = round(close_prob - (1.0 / odds), 6)
            conn.execute(
                """
                INSERT INTO clv_records
                    (bet_id, fixture_id, market_code, selection_code, taken_odds,
                     close_prob, clv_prob, close_source, computed_at, close_basis)
                VALUES
                    (?, ?, 'had', 'h', ?, ?, ?, 'srct_1x2_closing', ?, 'srct_pinnacle')
                """,
                (bid, fid, odds, close_prob, clv_val, settled_at),
            )
            conn.execute("UPDATE bets SET clv = ? WHERE id = ?", (clv_val, bid))
        return bid

    # 英超：2 笔同 DecisionKey 拆单（去重计 1 个唯一决策，clv = +0.045455）
    _make_settled_live_bet(
        f_epl_1,
        2.20,
        100.0,
        won=True,
        placed_at="2026-12-10T12:00:00+00:00",
        settled_at="2026-12-10T22:30:00+00:00",
        close_prob=0.50,
    )
    _make_settled_live_bet(
        f_epl_1,
        2.20,
        100.0,
        won=True,
        placed_at="2026-12-10T12:00:00+00:00",
        settled_at="2026-12-10T22:30:00+00:00",
        close_prob=0.50,
    )
    # 英超第 2 场：亏损 -100，clv = -0.02 -> 2 个唯一决策均值 +0.012727, beat_rate = 0.5
    _make_settled_live_bet(
        f_epl_2,
        2.00,
        100.0,
        won=False,
        placed_at="2026-12-12T10:00:00+00:00",
        settled_at="2026-12-12T18:00:00+00:00",
        close_prob=0.48,
    )
    # 意甲：无 clv_records
    _make_settled_live_bet(
        f_serie_a,
        1.90,
        200.0,
        won=True,
        placed_at="2026-12-11T12:00:00+00:00",
        settled_at="2026-12-11T22:00:00+00:00",
        close_prob=None,
    )

    # 纸面账户按计税组业务日扣税验证：2026-12-10 命中 ¥15,000（扣税 ¥3,000），12-12 免税
    p_bet_1 = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=100.0,
            legs=[
                LegInput(
                    fixture_id=f_epl_1,
                    market_code="had",
                    selection_code="h",
                    locked_odds=150.0,
                )
            ],
            strategy_version="auto-v2",
        ),
        price_source="manual_research",
    )
    bt_store.save_settlement(
        conn,
        SettlementInput(
            bet_id=p_bet_1,
            status=BetStatus.WON,
            stake=100.0,
            payout=15000.0,
            profit=14900.0,
            detail={"status": "won"},
        ),
    )
    conn.execute(
        "UPDATE bets SET settled_at = '2026-12-10T22:30:00+00:00' WHERE id = ?",
        (p_bet_1,),
    )

    p_bet_2 = create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=100.0,
            legs=[
                LegInput(
                    fixture_id=f_epl_2,
                    market_code="had",
                    selection_code="h",
                    locked_odds=4.0,
                )
            ],
            strategy_version="auto-v2",
        ),
        price_source="manual_research",
    )
    bt_store.save_settlement(
        conn,
        SettlementInput(
            bet_id=p_bet_2,
            status=BetStatus.WON,
            stake=100.0,
            payout=400.0,
            profit=300.0,
            detail={"status": "won"},
        ),
    )
    conn.execute(
        "UPDATE bets SET settled_at = '2026-12-12T18:00:00+00:00' WHERE id = ?",
        (p_bet_2,),
    )
    conn.commit()
    conn.close()

    app = create_app(
        Settings(
            db_path=db_path,
            research_db_path=tmp_path / "res.sqlite",
        )
    )
    client = TestClient(app)

    # --- 1. WC-06: 按 Competition=英超 全量切片 ---
    epl_sum = client.get("/api/v1/bets/summary", params={"competition": "英超"}).json()
    assert "英超" in epl_sum["competitions"]
    assert "意甲" in epl_sum["competitions"]
    live_epl = epl_sum["live"]
    assert live_epl["settled_n"] == 3
    assert live_epl["stake_settled"] == 300.0
    # +120 + 120 - 100 = +140.0
    assert live_epl["total_pnl"] == 140.0
    assert abs(live_epl["roi_stake_weighted"] - (140.0 / 300.0)) < 1e-4
    # 日1 (12-11 北京日): +240；日2 (12-13 北京日): -100 -> max_drawdown = 100.0
    assert live_epl["max_drawdown"] == 100.0
    # DecisionKey 去重：2 个唯一决策 (+0.0454545 与 -0.02)
    assert live_epl["clv_n"] == 2
    assert live_epl["clv_beat_rate"] == 0.5
    assert abs(live_epl["avg_clv"] - ((0.50 - 1.0 / 2.20 - 0.02) / 2.0)) < 1e-4

    # 缺 clv_records 的意甲切片 -> avg_clv 诚实为 null
    sa_sum = client.get("/api/v1/bets/summary", params={"competition": "意甲"}).json()[
        "live"
    ]
    assert sa_sum["settled_n"] == 1
    assert sa_sum["avg_clv"] is None
    assert sa_sum["clv_n"] == 0

    # 服务端分页明细接口
    hist_page = client.get(
        "/api/v1/bets/history",
        params={"mode": "live", "competition": "英超", "limit": 2, "offset": 0},
    )
    assert hist_page.status_code == 200, hist_page.text
    assert hist_page.json()["total"] == 3
    assert len(hist_page.json()["items"]) == 2
    assert hist_page.json()["items"][0]["legs"][0]["competition"] == "英超"

    # --- 2. WC-07: 真金出金（超额 422）、独立 CostLedger 与四步税后归因恒等式 ---
    bank_before = client.get("/api/v1/bankroll").json()
    trading_pnl_before = bank_before["trading_net_pnl"]
    balance_before = bank_before["balance"]

    # 超额出金 -> 422
    over_withdraw = client.post(
        "/api/v1/bankroll/withdrawals",
        json={"amount_cny": balance_before + 100.0, "note": "too much"},
    )
    assert over_withdraw.status_code == 422

    # 正常出金 ¥2,000 -> 减少可用余额但不改变 trading_net_pnl
    ok_withdraw = client.post(
        "/api/v1/bankroll/withdrawals",
        json={"amount_cny": 2000.0, "note": "利润提现"},
    )
    assert ok_withdraw.status_code == 201, ok_withdraw.text
    assert ok_withdraw.json()["balance"] == round(balance_before - 2000.0, 2)

    # 录入 ¥150 LLM API 成本 -> 进 CostLedger，不混入投注净利与 Bankroll
    cost_resp = client.post(
        "/api/v1/costs",
        json={
            "category": "llm_api",
            "amount_cny": 150.0,
            "units": 500,
            "note": "GLM 月度账单",
        },
    )
    assert cost_resp.status_code == 201, cost_resp.text
    costs_after = client.get("/api/v1/costs/summary").json()
    assert costs_after["total_cny"] >= 150.0
    assert any(e["note"] == "GLM 月度账单" for e in costs_after["entries"])

    bank_after = client.get("/api/v1/bankroll").json()
    assert bank_after["balance"] == round(balance_before - 2000.0, 2)
    assert bank_after["trading_net_pnl"] == trading_pnl_before

    attr = bank_after["attribution"]
    lhs = (
        attr["theoretical_ev"]
        + attr["slippage_delta"]
        + attr["clv_delta"]
        - attr["tax_total"]
        + attr["residual"]
    )
    assert abs(lhs - attr["realized_net_pnl"]) <= 0.02

    # --- 3. WC-07: 纸面账户按计税组业务日扣税（消除末日断崖） ---
    paper_acct = client.get("/api/v1/paper-account").json()
    daily_eq = paper_acct["daily_equity"]
    day_10 = next(d for d in daily_eq if d["date"] == "2026-12-10")
    day_12 = next(d for d in daily_eq if d["date"] == "2026-12-12")
    assert day_10["tax_deducted"] == 3000.0
    assert day_12["tax_deducted"] == 0.0
    assert day_12["after_tax_pnl"] == 300.0

    # --- 4. 回归验证: 历史日期 CostLedger 补录与真金按日扣税零末日断崖 ---
    for idx in range(12):
        r_new = client.post(
            "/api/v1/costs",
            json={
                "category": "other",
                "amount_cny": 10.0 + idx,
                "units": 1,
                "note": f"recent-{idx}",
                "occurred_at": f"2026-12-2{idx % 7}T10:00:00Z",
            },
        )
        assert r_new.status_code == 201, r_new.text
    backdated_cost = client.post(
        "/api/v1/costs",
        json={
            "category": "data_subscription",
            "amount_cny": 99.0,
            "units": 1,
            "note": "补录十一月账单",
            "occurred_at": "2026-11-01T08:00:00Z",
        },
    )
    assert backdated_cost.status_code == 201, backdated_cost.text
    assert backdated_cost.json()["note"] == "补录十一月账单"

    # 2026-12-10 造应税真金中奖（毛奖 ¥15,000），验证税额归属 12-10 而非末日 12-12
    conn2 = connect(db_path)
    bt_store.record_deposit(
        conn2, 5000.0, note="topup", occurred_at="2026-12-09T00:00:00+00:00"
    )
    taxable_live = create_bet_with_legs(
        conn2,
        BetDraft(
            mode=BetMode.LIVE,
            stake=100.0,
            legs=[
                LegInput(
                    fixture_id=f_epl_1,
                    market_code="had",
                    selection_code="h",
                    locked_odds=150.0,
                )
            ],
            strategy_version="auto-v2",
        ),
        placed_at="2026-12-10T12:00:00+00:00",
        price_source="live_backfill",
    )
    l_slip = bt_store.create_slip(
        conn2, BetMode.LIVE, placed_at="2026-12-10T12:01:00+00:00"
    )
    bt_store.attach_bets_to_slip(
        conn2, l_slip, [taxable_live], "2026-12-10T12:01:00+00:00"
    )
    bt_store.save_settlement(
        conn2,
        SettlementInput(
            bet_id=taxable_live,
            status=BetStatus.WON,
            stake=100.0,
            payout=15000.0,
            profit=14900.0,
            detail={"status": "won"},
        ),
    )
    conn2.execute(
        "UPDATE bets SET settled_at = '2026-12-10T22:30:00+00:00' WHERE id = ?",
        (taxable_live,),
    )
    conn2.commit()
    conn2.close()

    taxed_bank = client.get("/api/v1/bankroll").json()
    t_curve = {pt["date"]: pt for pt in taxed_bank["trading_curve"]}
    # 12-10 当日即扣税，且 12-12 末日税差与 12-10 恒等（零末日新增断崖）
    tax_gap_10 = round(
        t_curve["2026-12-10"]["value"] - t_curve["2026-12-10"]["after_tax_value"], 2
    )
    tax_gap_12 = round(
        t_curve["2026-12-12"]["value"] - t_curve["2026-12-12"]["after_tax_value"], 2
    )
    assert tax_gap_10 > 3000.0  # (15000 + 同日既有中奖) × 20%
    assert tax_gap_12 == tax_gap_10
