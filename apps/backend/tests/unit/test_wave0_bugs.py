"""W0-3 五项源码审计高危缺陷回归测试套件（Ticket 03 / spec.md §Wave 0）。"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from goalx_backend import odds_math as om
from goalx_backend.betting import bets, ledger_audit, settle, staking
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.bets import BetDraft, BetEligibilityError
from goalx_backend.config import Settings
from goalx_backend.data import results as rs_store
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct_asof
from goalx_backend.db import connect, migrate
from goalx_backend.evaluation import backtest as bt_mod
from goalx_backend.llm import collect as collect_mod
from goalx_backend.llm import scout as scout_mod
from goalx_backend.markets import (
    MARKET_MAX_PARLAY_LEGS,
    max_parlay_legs_for_markets,
    single_ticket_payout_cap,
)
from goalx_backend.modelling.dc_model import DCArtifact, TrainingRun
from goalx_backend.modelling.forecast import build_forecast_payload
from goalx_backend.modelling.score_matrix import ScoreMatrix
from goalx_backend.modelling.team_align import ordered_english_aliases_for_team
from goalx_backend.modelling.xg_dc import XGRow, fit_xg_dc
from goalx_backend.models import (
    PRICE_SOURCE_SYSTEM_PAPER,
    BetMode,
    DecisionStage,
    DrawResultInput,
    LegInput,
)
from goalx_backend.settlement import (
    LegSpec,
    ResultFacts,
    settle_fixed_bet,
    settle_pool_slip,
)


def _seed_fixture(
    conn: sqlite3.Connection, kickoff_utc: str = "2099-01-01T12:00:00+00:00"
) -> int:
    conn.execute(
        "INSERT OR IGNORE INTO competitions (name, tier, created_at) "
        "VALUES ('英超', 'tier1', '2026-01-01T00:00:00+00:00')"
    )
    comp_id = int(
        conn.execute("SELECT id FROM competitions WHERE name='英超'").fetchone()[0]
    )
    conn.execute(
        "INSERT OR IGNORE INTO teams (canonical_name, created_at) "
        "VALUES ('主队A', '2026-01-01T00:00:00+00:00')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO teams (canonical_name, created_at) "
        "VALUES ('客队B', '2026-01-01T00:00:00+00:00')"
    )
    home_id = int(
        conn.execute("SELECT id FROM teams WHERE canonical_name='主队A'").fetchone()[0]
    )
    away_id = int(
        conn.execute("SELECT id FROM teams WHERE canonical_name='客队B'").fetchone()[0]
    )
    cur = conn.execute(
        "INSERT INTO fixtures "
        "(competition_id, kickoff_utc, home_team_id, away_team_id) "
        "VALUES (?, ?, ?, ?)",
        (comp_id, kickoff_utc, home_id, away_id),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


# ---- Bug 1: xg_dc away intercept & log-intensity matrix fusion ----


def test_fit_xg_dc_recovers_away_intercept_without_bias() -> None:
    """合成数据客队基准进球率 != 1 时，DCArtifact.lambdas() 须保留完整 gamma。"""
    true_gamma = math.log(1.35)
    true_eta = 0.25
    teams = ["T0", "T1", "T2", "T3"]
    rows: list[XGRow] = []
    for i, home in enumerate(teams):
        for j, away in enumerate(teams):
            if i == j:
                continue
            rows.append(
                XGRow(
                    match_date=f"2026-09-{(i * 4 + j) % 28 + 1:02d}",
                    home_team=home,
                    away_team=away,
                    xg_home=math.exp(true_gamma + true_eta),
                    xg_away=math.exp(true_gamma),
                )
            )
    art = fit_xg_dc(
        rows, competition="E0", as_of=date(2026, 10, 1), half_life_days=3650.0
    )
    lam_h, lam_a = art.lambdas("T0", "T1")
    assert lam_a == pytest.approx(1.35, rel=0.02)
    assert lam_h == pytest.approx(1.35 * math.exp(true_eta), rel=0.02)
    assert art.home_advantage == pytest.approx(true_eta, abs=0.02)


def test_forecast_xg_blend_uses_single_log_intensity_matrix() -> None:
    """xG 融合在对数强度空间完成，产物是单一自洽 ScoreMatrix。"""
    base = DCArtifact(
        competition="E0",
        train_window_start="2026-01-01",
        train_window_end="2026-09-01",
        as_of="2026-09-01",
        n_matches=100,
        half_life_days=180.0,
        teams={
            "A": {"attack": 0.2, "defence": -0.1},
            "B": {"attack": -0.1, "defence": 0.2},
        },
        home_advantage=0.3,
        rho=-0.06,
        data_fingerprint="base-fp",
        loglikelihood=-100.0,
    )
    xg = DCArtifact(
        competition="E0",
        train_window_start="2026-01-01",
        train_window_end="2026-09-01",
        as_of="2026-09-01",
        n_matches=100,
        half_life_days=180.0,
        teams={
            "A": {"attack": 0.4, "defence": 0.0},
            "B": {"attack": 0.0, "defence": 0.1},
        },
        home_advantage=0.2,
        rho=0.0,
        data_fingerprint="xg-fp",
        loglikelihood=-90.0,
    )
    run = TrainingRun(base=base, bootstrap=[base, base])
    from goalx_backend.modelling.forecast import XGSide

    payload = build_forecast_payload(
        run,
        fd_competition="E0",
        home_model_team="A",
        away_model_team="B",
        xg_side=XGSide(artifact=xg, home_title="A", away_title="B"),
    )
    b_h, b_a = base.lambdas("A", "B")
    x_h, x_a = xg.lambdas("A", "B")
    expected_h = math.exp(0.5 * math.log(b_h) + 0.5 * math.log(x_h))
    expected_a = math.exp(0.5 * math.log(b_a) + 0.5 * math.log(x_a))
    expected_rho = 0.5 * base.rho + 0.5 * xg.rho
    assert payload["lambda_home"] == pytest.approx(expected_h)
    assert payload["lambda_away"] == pytest.approx(expected_a)
    assert payload["rho"] == pytest.approx(expected_rho)
    assert payload["xg_blend"]["ci_method"] == "log_intensity_fused_dc"
    expected_mat = ScoreMatrix.from_lambdas(
        expected_h, expected_a, rho=expected_rho, size=len(payload["matrix"])
    )
    assert payload["matrix"][1][0] == pytest.approx(expected_mat.grid[1][0])


# ---- Bug 2: bets.decision_stage & zero Bankroll impact ----


def test_v80_backfill_and_locked_paper_enters_denominator_without_bankroll(
    tmp_path: Path,
) -> None:
    """auto-v2 自动锁单纸面注进 CLV/验证分母且零 Bankroll 影响。"""
    conn = connect(tmp_path / "b2.db")
    assert migrate(conn) == 80
    fid = _seed_fixture(conn)
    leg = LegInput(
        fixture_id=fid,
        market_code="had",
        selection_code="h",
        locked_odds=2.10,
    )
    bet_id = bets.create_bet_with_legs(
        conn,
        BetDraft(
            mode=BetMode.PAPER,
            stake=10.0,
            legs=[leg],
            strategy_version="auto-v2",
        ),
        price_source=PRICE_SOURCE_SYSTEM_PAPER,
        decision_stage=DecisionStage.LOCKED_PAPER,
        placed_at="2026-12-25T10:00:00+00:00",
    )
    row = bt_store.get_bet(conn, bet_id)
    assert row is not None
    assert row["decision_stage"] == "locked_paper"
    assert row["purchased"] == 0
    # 已锁纸面注不计入「待手工回录」
    assert bt_store.count_unpurchased_open(conn) == 0
    # 结算后进 settled_purchased_bets，且零 bankroll_events
    rs_store.upsert_draw_result(
        conn,
        DrawResultInput(fixture_id=fid, home_goals=2, away_goals=0),
    )
    conn.commit()
    stats = settle.run_settlement(conn)
    assert stats["settled"] == 1
    assert stats["won"] == 1
    assert [b.bet_id for b in bt_store.settled_purchased_bets(conn)] == [bet_id]
    assert bt_store.bankroll_events_for_bet(conn, bet_id) == []
    # ledger_audit 不误报 purchase_without_slip，也不报事件异常
    audit = ledger_audit.audit_ledger(conn)
    assert audit["manual_review"] == []
    conn.close()


# ---- Bug 3: busy_timeout, query_only, Bronze scan outside DuckDB lock ----


def test_sqlite_busy_timeout_and_readonly_query_only(tmp_path: Path) -> None:
    """SQLite 连接恒设 busy_timeout=15000；readonly 拒绝任何写入。"""
    db_path = tmp_path / "ro test.db"  # 含空格测试 URI 转义
    rw = connect(db_path)
    assert rw.execute("PRAGMA busy_timeout").fetchone()[0] == 15_000
    assert migrate(rw) == 80
    rw.close()

    ro = connect(db_path, readonly=True)
    assert ro.execute("PRAGMA busy_timeout").fetchone()[0] == 15_000
    assert ro.execute("PRAGMA query_only").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("CREATE TABLE should_fail (x INTEGER)")
    ro.close()


def test_unlocked_batch_asof_resolver_scans_outside_duckdb_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bronze 磁盘扫期间不得持有 DuckDB reader 锁。"""
    import contextlib

    active_readers = 0
    scan_reader_count: list[int] = []

    @contextlib.contextmanager
    def fake_reader() -> Any:
        nonlocal active_readers
        active_readers += 1
        try:
            yield object()
        finally:
            active_readers -= 1

    monkeypatch.setattr(
        srct_asof,
        "_silver_max_probe_batch",
        lambda _dc, sids, **_kw: {
            sid: (
                datetime.fromisoformat("2026-12-25T12:00:00+00:00"),
                datetime.fromisoformat("2026-12-26T12:00:00+00:00"),
            )
            for sid in sids
        },
    )

    def fake_scan(
        _store: CorpusStore, _pending: Any
    ) -> tuple[dict[Any, Any], set[str]]:
        scan_reader_count.append(active_readers)
        return {}, set()

    monkeypatch.setattr(srct_asof, "_scan_visible_envelopes", fake_scan)
    resolver = srct_asof.unlocked_batch_asof_resolver(
        CorpusStore(tmp_path / "corpus"), fake_reader
    )
    out = resolver([("sid-1", "2026-12-25T10:00:00+00:00")])
    assert out == [None]
    assert scan_reader_count == [0]
    assert active_readers == 0


# ---- Bug 4: Jensen, even stakes, parlay/payout caps, pool DP, SaleStop ----


def test_consensus_probs_per_book_shin_fixes_jensen_and_drops_incomplete() -> None:
    """逐书 Shin 去水后再均值：剔除残缺书且异抽水长赔不产生均值赔率 Jensen 偏差。"""
    by_sel = {
        "h": {"b1": 1.15, "b2": 1.25, "partial": 1.50},
        "d": {"b1": 6.50, "b2": 5.50},
        "a": {"b1": 22.00, "b2": 11.00, "partial": 9.00},
    }
    res = om.consensus_probs(by_sel, ("h", "d", "a"))
    assert res is not None
    n_books, probs = res
    assert n_books == 2  # partial 残缺书被过滤
    p1 = om.shin_implied((1.15, 6.50, 22.00))
    p2 = om.shin_implied((1.25, 5.50, 11.00))
    expected = [(a + b) / 2.0 for a, b in zip(p1, p2, strict=True)]
    s = sum(expected)
    expected = [x / s for x in expected]
    for got, exp in zip(probs, expected, strict=True):
        assert got == pytest.approx(exp, abs=1e-12)
    # 与旧「先均值赔率再 Shin」显著不同（Jensen 偏差被修复）
    old = om.shin_implied((1.20, 6.00, 16.50))
    assert abs(probs[2] - old[2]) > 0.002


@pytest.mark.parametrize("bad_stake", [1, 3, 2.5, 0, -2])
def test_bet_draft_rejects_non_even_stakes(bad_stake: float) -> None:
    with pytest.raises(ValidationError):
        BetDraft(
            mode=BetMode.PAPER,
            stake=bad_stake,
            legs=[
                LegInput(
                    fixture_id=1, market_code="had", selection_code="h", locked_odds=2.0
                )
            ],
        )


def test_staking_and_tax_cap_snap_to_even_yuan() -> None:
    assert staking.tax_free_stake_cap(2.0001) == 4998.0
    assert staking.tax_free_stake_cap(3.0) == 3332.0
    s = staking.suggest_stake(BetMode.PAPER, 1005.0, 0.05, 2.0)
    assert s.stake % 2 == 0
    assert s.stake == 20.0
    k = staking.suggest_stake(BetMode.LIVE, 1050.0, 0.15, 2.0)
    assert k.stake % 2 == 0


def test_parlay_leg_caps_enforced(tmp_path: Path) -> None:
    assert MARKET_MAX_PARLAY_LEGS["crs"] == 4
    assert MARKET_MAX_PARLAY_LEGS["ttg"] == 6
    assert MARKET_MAX_PARLAY_LEGS["hafu"] == 6
    assert MARKET_MAX_PARLAY_LEGS["had"] == 8
    assert max_parlay_legs_for_markets(["had", "crs"]) == 4
    assert max_parlay_legs_for_markets(["had", "ttg"]) == 6
    assert single_ticket_payout_cap(1) is None
    assert single_ticket_payout_cap(2) == 200_000
    assert single_ticket_payout_cap(4) == 500_000
    assert single_ticket_payout_cap(6) == 1_000_000

    conn = connect(tmp_path / "cap.db")
    migrate(conn)
    legs = [
        LegInput(
            fixture_id=i + 1, market_code="crs", selection_code="1:0", locked_odds=5.0
        )
        for i in range(5)
    ]
    with pytest.raises(BetEligibilityError, match="上限 4"):
        bets.create_bet_with_legs(
            conn, BetDraft(mode=BetMode.PAPER, stake=2.0, legs=legs)
        )
    conn.close()


def test_settle_fixed_bet_base_ticket_rounding_floor_and_caps() -> None:
    # 单注 ¥2 先 ROUND_HALF_EVEN 舍入再乘倍数
    legs = [
        LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=1.55),
        LegSpec(fixture_id=2, market_code="had", selection_code="h", locked_odds=1.65),
    ]
    res = {
        1: ResultFacts(home_goals=1, away_goals=0),
        2: ResultFacts(home_goals=2, away_goals=0),
    }
    # 2 * 1.55 * 1.65 = 5.115 -> ROUND_HALF_EVEN = 5.12 -> * 5 倍 = 25.60
    out = settle_fixed_bet(10.0, legs, res)
    assert out.status == "won"
    assert out.payout == 25.60

    # 2-3 场串关单注封顶 200,000 × 倍数
    huge_legs = [
        LegSpec(
            fixture_id=1, market_code="crs", selection_code="5:2", locked_odds=500.0
        ),
        LegSpec(
            fixture_id=2, market_code="crs", selection_code="5:2", locked_odds=500.0
        ),
    ]
    huge_res = {
        1: ResultFacts(home_goals=5, away_goals=2),
        2: ResultFacts(home_goals=5, away_goals=2),
    }
    capped = settle_fixed_bet(6.0, huge_legs, huge_res)  # 3 倍
    assert capped.payout == 600_000.0
    assert "single_ticket_cap:200000" in capped.notes

    # 兼容历史非偶数浮点存量行
    legacy = settle_fixed_bet(
        10.005,
        [LegSpec(fixture_id=1, market_code="had", selection_code="h", locked_odds=1.0)],
        {1: ResultFacts(home_goals=1, away_goals=0)},
    )
    assert legacy.payout == 10.01


def test_settle_pool_slip_dp_multi_tier_void_tax_and_unpublished() -> None:
    by_slot = {i: (["3", "1"] if i == 1 else ["3"]) for i in range(1, 15)}
    results = {
        i: ResultFacts(home_goals=2, away_goals=0, void=(i == 14)) for i in range(1, 15)
    }
    # 未发布 prize_tiers -> 严格保持 open（绝不按 0 结算）
    pending = settle_pool_slip("ttt14", by_slot, results, None)
    assert pending.status == "open"
    assert "awaiting_prize_tiers" in pending.notes

    # 发布奖级：一等奖单注 20,000（>1万 扣 20% -> 16,000）；二等奖 500（免税）
    # slot 1 双选 3/1 且赛果 3 -> 1 命中 14、1 命中 13；slot 14 void 作通配符 *
    tiers = {
        "sfc": {
            "tiers": [
                {"level": "一等奖", "stake_amount": 20000},
                {"level": "二等奖", "stake_amount": 500},
            ]
        }
    }
    won = settle_pool_slip(
        "ttt14", by_slot, results, tiers, stake_per_combination=4.0
    )  # 2 倍
    assert won.status == "won"
    assert won.combination_count == 2
    assert won.tier_hits == {1: 1, 2: 1}
    assert won.gross_payout == (20000 + 500) * 2
    assert won.tax_withheld == 4000 * 2
    assert won.payout == (16000 + 500) * 2
    assert "void_wildcard_slots:1" in won.notes
    assert "tier_1_tax_20pct" in won.notes


def test_backtest_overnight_salestop_prevents_lookahead() -> None:
    """凌晨 03:00 CST 场修改 22:00 后收盘价，决策时点基准严格不变。"""
    m1 = bt_mod.GoldMatch(
        sid="ov-1",
        competition="E0",
        match_date="2026-12-26",
        season="2026-27",
        home="A",
        away="B",
        fthg=2,
        ftag=1,
        era="trajectory",
        ref=0,
        psc_odds=(None, None, None),
        avgc_odds=(None, None, None),
        anchor_odds=(1.80, 3.60, 4.50),
        cons_probs=(0.52, 0.26, 0.22),
        salestop_anchor_odds=(2.00, 3.40, 3.80),
        salestop_cons_probs=(0.48, 0.28, 0.24),
        kickoff_iso="2026-12-26T03:00:00",
    )
    m2 = replace(
        m1,
        anchor_odds=(1.10, 8.00, 18.00),
        cons_probs=(0.88, 0.08, 0.04),
    )
    f1 = bt_mod.decision_fair_probs_from_gold(m1)
    f2 = bt_mod.decision_fair_probs_from_gold(m2)
    assert f1 == f2
    assert f1 is not None
    assert f1[1] == "salestop_anchor"
    # era1 凌晨场缺 PSH 不泄漏 PSC
    e1 = replace(
        m1,
        era="psc_proxy",
        psc_odds=(1.50, 4.00, 6.00),
        psh_odds=(None, None, None),
        salestop_anchor_odds=(None, None, None),
        salestop_cons_probs=(None, None, None),
    )
    assert bt_mod.decision_fair_probs_from_gold(e1) is None


# ---- Bug 5: scout no_intel & collect srct_en/manual aliases ----


def test_scout_no_intel_makes_zero_llm_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = connect(tmp_path / "s.db")
    migrate(conn)
    fid = _seed_fixture(conn)
    called = False

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("零情报场次严禁外呼 LLM")

    monkeypatch.setattr(scout_mod, "glm_chat", boom)
    status, row_id = scout_mod.scout_fixture(
        conn, Settings(db_path=tmp_path / "s.db"), fid, purpose=scout_mod.Purpose.SCOUT
    )
    assert status == scout_mod.NO_INTEL
    assert row_id is None
    assert called is False
    conn.close()


def test_collect_prefers_manual_and_srct_en_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = connect(tmp_path / "a.db")
    migrate(conn)
    conn.execute(
        "INSERT INTO teams (canonical_name, created_at) "
        "VALUES ('阿森纳', '2026-01-01T00:00:00+00:00')"
    )
    tid = int(
        conn.execute("SELECT id FROM teams WHERE canonical_name='阿森纳'").fetchone()[0]
    )
    conn.executemany(
        "INSERT INTO team_aliases (team_id, source, alias) VALUES (?, ?, ?)",
        [
            (tid, "odds_api", "Arsenal FC"),
            (tid, "srct_en", "Arsenal"),
            (tid, "manual", "Arsenal Manual"),
        ],
    )
    conn.commit()
    ordered = ordered_english_aliases_for_team(conn, tid)
    assert ordered == ["Arsenal Manual", "Arsenal", "Arsenal FC"]
    # 验证 collect._hist_name_for 使用新别名优先级
    monkeypatch.setattr(
        collect_mod.fdhist, "hist_team_names", lambda _c, _comp: ["Arsenal"]
    )
    assert collect_mod._hist_name_for(conn, tid, "阿森纳", "E0") == "Arsenal"
    conn.close()


def test_review_fixes_inf_odds_pool_edge_and_scout_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """三向审查补强：inf 过滤、0 注头奖、未物化/live fail-closed、scout_sweep。"""
    from goalx_backend.betting import account as account_mod
    from goalx_backend.data import pool as pool_store
    from goalx_backend.models import BetStatus, SettlementInput

    # W8: inf 赔率书商被过滤，不污染共识均值
    by_sel = {
        "h": {"b1": 2.0, "bad": float("inf")},
        "d": {"b1": 3.4, "bad": 3.4},
        "a": {"b1": 3.8, "bad": 3.8},
    }
    res = om.consensus_probs(by_sel, ("h", "d", "a"))
    assert res is not None
    assert res[0] == 1

    # W8: 14 场无人中头奖（stake_count=0, stake_amount=None）仍可结算二等奖
    by_slot = {i: (["3", "1"] if i == 1 else ["3"]) for i in range(1, 15)}
    results = {i: ResultFacts(home_goals=2, away_goals=0) for i in range(1, 15)}
    zero_t1_tiers = {
        "sfc": {
            "tiers": [
                {"level": "一等奖", "stake_count": 0, "stake_amount": None},
                {"level": "二等奖", "stake_count": 10, "stake_amount": 1200},
            ]
        }
    }
    out = settle_pool_slip("ttt14", by_slot, results, zero_t1_tiers)
    assert out.status == "won"
    assert out.tier_hits == {1: 1, 2: 1}
    assert out.payout == 1200.0
    # W8: 非偶数注额直接拒收（keep open）
    bad_stake = settle_pool_slip(
        "ttt14", by_slot, results, zero_t1_tiers, stake_per_combination=3.0
    )
    assert bad_stake.status == "open"
    assert "invalid_pool_stake" in bad_stake.notes

    # B2 & W4: 缺样本组合不猜 ttt14/pick9；已结池票浮仓归零且不伪造 hit
    assert settle._resolve_pool_market_code("ttt14", None) is None
    assert settle._resolve_pool_market_code("ttt14", '[{"match_seq":1}]') is None
    conn = connect(tmp_path / "pool_acct.db")
    migrate(conn)
    pid = pool_store.upsert_pool_period(conn, "ttt14", "26001", None)
    slip = bt_store.create_slip(conn, BetMode.PAPER, pool_period_id=pid)
    bt_store.add_pool_pick(conn, slip, 1, "3")
    conn.commit()
    bt_store.materialize_combinations(
        conn, slip, stake_per_combination=2.0, market_code="ttt14"
    )
    conn.commit()
    assert account_mod._floating(conn)[1] == 2.0
    bt_store.save_settlement(
        conn,
        SettlementInput(
            slip_id=slip,
            status=BetStatus.LOST,
            stake=2.0,
            payout=0.0,
            profit=-2.0,
            detail={},
        ),
        reason="pool_settlement",
    )
    conn.commit()
    assert account_mod._floating(conn)[1] == 0.0
    combo_row = conn.execute(
        "SELECT hit FROM combinations WHERE slip_id = ?", (slip,)
    ).fetchone()
    assert combo_row["hit"] is None  # 不伪造逐组合命中

    # live 池票严格保持 open
    live_slip = bt_store.create_slip(conn, BetMode.LIVE, pool_period_id=pid)
    live_slip_row = conn.execute(
        "SELECT id, mode FROM bet_slips WHERE id = ?", (live_slip,)
    ).fetchone()
    assert live_slip_row is not None
    assert settle._settle_one_pool_slip(conn, live_slip_row) == "open"

    # scout_sweep 计数 skipped_no_intel
    fid = _seed_fixture(conn)
    monkeypatch.setattr(scout_mod, "scout_targets", lambda _c, **_k: {fid: "scout"})
    monkeypatch.setattr(
        scout_mod, "scout_fixture", lambda *_a, **_k: (scout_mod.NO_INTEL, None)
    )
    stats = scout_mod.scout_sweep(conn, Settings(db_path=tmp_path / "pool_acct.db"))
    assert stats.skipped_no_intel == 1
    conn.close()
