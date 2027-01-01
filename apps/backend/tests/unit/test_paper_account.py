"""auto-paper 票 04：纸面账户 P&L 面。

钉住五件事：曲线按结算日累计含初始、最大回撤、待结算浮仓单列（open
注+彩池未开奖组合绝不进已实现）、auto-v1 与人工分列不混数、税后与
样本不足旗标。edge-audit 票 13 反例钉口径：税后=同人+同期+同游戏
归集计税；sample_sufficient 分母=独立暴露（已结算、非 void、按场
去重）；ROI 双栏=等注口径与按场口径并列。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from goalx_backend.betting import store as bt_store
from goalx_backend.betting.account import (
    paper_account_face,
    probe_clv_reading,
    sign_test_p,
)
from goalx_backend.betting.bets import (
    BetDraft,
    create_bet_with_legs,
    intent_fingerprint,
)
from goalx_backend.config import Settings
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import connect, migrate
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
from goalx_backend.morning_check import check_paper_account

KICKOFF = "2026-11-08T15:00:00+00:00"


def _fixture(
    db: sqlite3.Connection, tag: str, fid: int, *, business_date: str = "2026-11-08"
) -> int:
    """一场带当日竞彩码的场次；返回 fixture id（自增，不假设具体值）。"""
    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home = fx_store.upsert_team(db, f"主队{tag}")
    away = fx_store.upsert_team(db, f"客队{tag}")
    fixture = fx_store.upsert_fixture(db, competition, KICKOFF, home, away)
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fixture,
            kind="jingcai",
            business_date=business_date,
            code=f"{business_date}周六00{fid}",
        ),
    )
    fx_store.append_sale_status(
        db,
        SaleStatusInput(
            fixture_id=fixture,
            market_code=None,
            sale_state="on_sale",
            single_eligible=True,
            observed_at="2026-11-08T12:50:00+00:00",
        ),
    )
    fx_store.insert_odds_snapshot(
        db,
        SnapshotInput(
            fixture_id=fixture,
            market_code="ttg",
            selection_code="2",
            source="sporttery",
            odds=2.0,
            captured_at="2026-11-08T12:50:00+00:00",
            observed_at="2026-11-08T12:50:00+00:00",
        ),
    )
    db.commit()
    return fixture


def _bet(
    db: sqlite3.Connection,
    *,
    stake: float,
    strategy: str | None,
    fid: int,
    req_tag: str = "",
) -> int:
    legs = [
        LegInput(fixture_id=fid, market_code="ttg", selection_code="2", locked_odds=2.0)
    ]
    draft = BetDraft(
        mode=BetMode.PAPER,
        stake=stake,
        legs=legs,
        strategy_version=strategy,
        client_request_id=f"acct:{fid}:{strategy}:{stake}:{req_tag}",
        intent_fingerprint=intent_fingerprint(BetMode.PAPER, stake, legs),
    )
    return create_bet_with_legs(db, draft)


def _settle(
    db: sqlite3.Connection,
    bet_id: int,
    *,
    status: BetStatus,
    profit: float,
    payout: float,
    settled_at: str,
) -> None:
    stake = float(
        db.execute(
            "SELECT ROUND(stake_cents / 100.0, 2) AS stake FROM bets WHERE id=?",
            (bet_id,),
        ).fetchone()["stake"]
    )
    bt_store.save_settlement(
        db,
        SettlementInput(
            bet_id=bet_id,
            status=status,
            stake=stake,
            payout=payout,
            profit=profit,
            detail={"test": True},
        ),
    )
    # 结算日钉死（save_settlement 用内部时刻，此处测试口径覆写）
    db.execute("UPDATE bets SET settled_at=? WHERE id=?", (settled_at, bet_id))
    db.commit()


@pytest.fixture
def seeded_client(tmp_path: Path) -> Iterator[TestClient]:
    """合成账栈：auto-v1 两注（won/lost）+人工两注（won/open）+彩池待开奖。"""
    db_path = tmp_path / "account.db"
    db = connect(db_path)
    migrate(db)
    f1, f2, f3, f4 = (
        _fixture(db, tag, fid)
        for fid, tag in ((1, "甲"), (2, "乙"), (3, "丙"), (4, "丁"))
    )
    b1 = _bet(db, stake=2.0, strategy="auto-v1", fid=f1)
    b2 = _bet(db, stake=2.0, strategy="auto-v1", fid=f2)
    b3 = _bet(db, stake=10.0, strategy=None, fid=f3)
    _bet(db, stake=6.0, strategy=None, fid=f4)
    # auto-v1：day1 won +¥2（payout 6 免税），day2 lost −¥2
    _settle(
        db,
        b1,
        status=BetStatus.WON,
        profit=2.0,
        payout=6.0,
        settled_at="2026-11-09T10:00:00+00:00",
    )
    _settle(
        db,
        b2,
        status=BetStatus.LOST,
        profit=-2.0,
        payout=0.0,
        settled_at="2026-11-10T10:00:00+00:00",
    )
    # 人工：day1 won 大奖（payout 15000 → 超限全额 20% 税 3000）；
    # 一注 open=浮仓 ¥5
    _settle(
        db,
        b3,
        status=BetStatus.WON,
        profit=14990.0,
        payout=15000.0,
        settled_at="2026-11-09T11:00:00+00:00",
    )
    # 彩池待开奖组合（浮仓池面 ¥4）
    slip = bt_store.create_slip(db, BetMode.PAPER, source="auto-v1")
    bt_store.add_pool_pick(db, slip, 1, "3", fixture_id=1)
    db.commit()
    bt_store.materialize_combinations(
        db, slip, stake_per_combination=4.0, market_code="ttt14"
    )
    db.commit()
    db.close()
    with TestClient(
        create_app(
            settings=Settings(db_path=db_path, research_db_path=tmp_path / "r.db")
        )
    ) as test_client:
        yield test_client


def test_account_face_curve_drawdown_floating_split_tax(
    seeded_client: TestClient,
) -> None:
    resp = seeded_client.get("/api/v1/paper-account")
    assert resp.status_code == 200
    face = resp.json()

    # 两策略分列不混数
    by_strategy = {row["strategy"]: row for row in face["strategies"]}
    assert set(by_strategy) == {"auto-v1", "manual"}
    auto = by_strategy["auto-v1"]
    manual = by_strategy["manual"]
    assert auto["bets_n"] == 2
    assert auto["settled_n"] == 2
    assert manual["bets_n"] == 2
    assert manual["settled_n"] == 1
    assert manual["open_n"] == 1

    # 曲线按结算日累计含初始：auto day1=1002、day2=1000；回撤=峰谷差
    assert auto["curve"] == [
        {"date": "2026-11-09", "value": 1002.0},
        {"date": "2026-11-10", "value": 1000.0},
    ]
    assert auto["max_drawdown"] == pytest.approx(2.0)
    # 全账
    assert face["total_profit_settled"] == pytest.approx(14990.0)  # 2−2+14990
    assert face["bankroll_now"] == pytest.approx(15990.0)

    # 浮仓单列：open 注 ¥6+彩池未开奖 ¥4，绝不进已实现
    assert face["floating_stake_fixed"] == pytest.approx(6.0)
    assert face["floating_stake_pool"] == pytest.approx(4.0)

    # 税后（票 13 归集口径）：¥6 与 ¥15000 同期（2026-11-08）同游戏归集
    # 15006 → 超限全额 20% 税 3001.2（旧逐注口径为 3000，重算差异如实呈现）；
    # 净利 = 15006 − 3001.2 − 总注 14 = 11990.8
    assert face["tax_total"] == pytest.approx(3001.2)
    assert face["profit_after_tax"] == pytest.approx(11990.8)

    # 样本不足旗标：独立暴露 3 场（f1/f2/f3 已结算；open 注 f4 不算）< 200
    assert face["independent_exposures_n"] == 3
    assert face["sample_sufficient"] is False

    # ROI 双栏出 API 面（等注口径既有；按场口径新列）
    auto_face = by_strategy["auto-v1"]
    assert auto_face["realized_roi"] == pytest.approx(0.0)
    assert auto_face["realized_roi_per_match"] == pytest.approx(0.0)  # (+100%−100%)/2
    assert manual["realized_roi_per_match"] == pytest.approx(1499.0)  # 单场单注=等注

    # 分玩法：ttg 三注已结算（auto 两注+人工一注）
    markets = {row["market"]: row for row in face["per_market"]}
    assert markets["ttg"]["bets_n"] == 3


def test_manual_null_strategy_grouping(seeded_client: TestClient) -> None:
    """人工纸面=strategy_version IS NULL 归 manual（EV 快照缺失列 null 不冒充）。"""
    face = seeded_client.get("/api/v1/paper-account").json()
    manual = next(r for r in face["strategies"] if r["strategy"] == "manual")
    assert manual["mean_decision_ev"] is None
    assert manual["ev_realization_gap"] is None


def test_open_strategy_set_and_void_denominator(tmp_path: Path) -> None:
    """correctness F1/F2：具名策略显式成面不丢账；void 退款不进 ROI 分母。"""
    db_path = tmp_path / "open.db"
    db = connect(db_path)
    migrate(db)
    b_exp = _bet(db, stake=100.0, strategy="exp-a", fid=_fixture(db, "亥", 6))
    b_void = _bet(db, stake=100.0, strategy=None, fid=_fixture(db, "子", 7))
    _settle(
        db,
        b_exp,
        status=BetStatus.LOST,
        profit=-100.0,
        payout=0.0,
        settled_at="2026-11-09T10:00:00+00:00",
    )
    _settle(
        db,
        b_void,
        status=BetStatus.VOID,
        profit=0.0,
        payout=100.0,
        settled_at="2026-11-09T10:00:00+00:00",
    )
    db.close()
    with TestClient(
        create_app(
            settings=Settings(db_path=db_path, research_db_path=tmp_path / "r.db")
        )
    ) as client:
        face = client.get("/api/v1/paper-account").json()
        # F1：exp-a 显式成面，账户不漏项（1000−100=900）
        names = {row["strategy"] for row in face["strategies"]}
        assert names == {"auto-v1", "manual", "exp-a"}
        assert face["bankroll_now"] == pytest.approx(900.0)
        assert face["total_bets_n"] == 2
        # F2：void（退款）不计 ROI 分母——manual 已结算 1 注但分母 0
        manual = next(r for r in face["strategies"] if r["strategy"] == "manual")
        assert manual["stake_settled"] == pytest.approx(0.0)
        assert manual["realized_roi"] is None


# ---- 票 13（edge-audit-20261109）：账户面三修反例 ----


def test_after_tax_aggregates_same_period_same_game(
    db: sqlite3.Connection,
) -> None:
    """票 13 反例①（2024 年第 12 号公告）：同人+同期+同游戏归集计税。

    同期（比赛编号业务日同为 2026-11-08）同游戏两笔 ¥6000 奖金：逐注
    口径各 ≤1 万免税（税 0，旧实现即如此漏税），归集后 12000 → 超限
    全额 20% = 税 2400；净到账 9600。
    """
    b1 = _bet(db, stake=2.0, strategy=None, fid=_fixture(db, "丑", 11))
    b2 = _bet(db, stake=2.0, strategy=None, fid=_fixture(db, "寅", 12))
    for bet in (b1, b2):
        _settle(
            db,
            bet,
            status=BetStatus.WON,
            profit=5998.0,
            payout=6000.0,
            settled_at="2026-11-09T10:00:00+00:00",
        )
    face = paper_account_face(db)
    assert face.tax_total == pytest.approx(2400.0)
    # 税后已实现 = 净到账 9600 − 总注 4
    assert face.profit_after_tax == pytest.approx(9596.0)


def test_after_tax_keeps_periods_isolated(db: sqlite3.Connection) -> None:
    """跨期不合并（反例①对照组）：不同比赛编号业务日各 ¥6000 → 各自免税。"""
    b1 = _bet(
        db,
        stake=2.0,
        strategy=None,
        fid=_fixture(db, "卯", 13, business_date="2026-11-07"),
    )
    b2 = _bet(
        db,
        stake=2.0,
        strategy=None,
        fid=_fixture(db, "辰", 14, business_date="2026-11-08"),
    )
    for bet in (b1, b2):
        _settle(
            db,
            bet,
            status=BetStatus.WON,
            profit=5998.0,
            payout=6000.0,
            settled_at="2026-11-09T10:00:00+00:00",
        )
    face = paper_account_face(db)
    assert face.tax_total == pytest.approx(0.0)
    assert face.profit_after_tax == pytest.approx(11996.0)


def _bulk_single(
    db: sqlite3.Connection, fid: int, *, status: str = "open", settled: bool = False
) -> None:
    """直插一条单腿 paper 注（读面测试的批量种子，绕过建注幂等键）。"""
    db.execute(
        "INSERT INTO bets (mode, market_kind, stake_cents, created_at, status,"
        " payout_cents, profit_cents, settled_at)"
        " VALUES ('paper', 'fixed', 200, '2026-11-08T10:00:00+00:00', ?,"
        " ?, ?, ?)",
        (
            status,
            400 if settled else None,
            200 if settled else None,
            "2026-11-09T10:00:00+00:00" if settled else None,
        ),
    )
    bet_id = int(db.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    db.execute(
        "INSERT INTO bet_legs (bet_id, fixture_id, market_code, selection_code,"
        " locked_odds) VALUES (?, ?, 'ttg', '2', 2.0)",
        (bet_id, fid),
    )
    db.commit()


def test_sample_sufficient_excludes_partial_correction_rows(
    db: sqlite3.Connection,
) -> None:
    """correctness F1 回归：partial（赛果更正回待开）非最终结算，不入暴露分母。

    2 腿 partial 串关覆盖 2 场 + 1 条 won 单关 1 场 → 分母=1（partial 两场剔除）。
    """
    fid_a = _fixture(db, "辰", 20)
    fid_b = _fixture(db, "辰", 21)
    fid_c = _fixture(db, "辰", 22)
    _bulk_single(db, fid_c, status="won", settled=True)
    db.execute(
        "INSERT INTO bets (mode, market_kind, stake_cents, created_at, status)"
        " VALUES ('paper', 'fixed', 200, '2026-11-08T10:00:00+00:00', 'partial')"
    )
    partial_id = int(db.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    db.executemany(
        "INSERT INTO bet_legs (bet_id, fixture_id, market_code, selection_code,"
        " locked_odds) VALUES (?, ?, 'ttg', '2', 2.0)",
        [(partial_id, fid_a), (partial_id, fid_b)],
    )
    db.commit()
    face = paper_account_face(db)
    assert face.independent_exposures_n == 1
    assert face.sample_sufficient is False


def test_sample_sufficient_200_unsettled_same_fixture(
    db: sqlite3.Connection,
) -> None:
    """票 13 反例②：200 条未结/全部同场记录 → sample_sufficient=false。

    分母=已结算、合格（非 void 退款）、按场独立的暴露数——未结注与
    同场重复锚不虚增样本充足性（旧行为 total_bets_n>=200 即 true）。
    """
    fid = _fixture(db, "巳", 15)
    for _ in range(200):
        _bulk_single(db, fid)
    face = paper_account_face(db)
    assert face.total_bets_n == 200
    assert face.independent_exposures_n == 0
    assert face.sample_sufficient is False


def test_sample_sufficient_counts_distinct_settled_fixtures(
    db: sqlite3.Connection,
) -> None:
    """分母按场独立：同场 200 已结算 → 1 场仍 false；跨 200 场各 1 注 → true。"""
    fid = _fixture(db, "午", 16)
    for _ in range(200):
        _bulk_single(db, fid, status="won", settled=True)
    same = paper_account_face(db)
    assert same.independent_exposures_n == 1
    assert same.sample_sufficient is False

    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    for i in range(200):
        home = fx_store.upsert_team(db, f"主队散{i}")
        away = fx_store.upsert_team(db, f"客队散{i}")
        spread_fid = fx_store.upsert_fixture(
            db, competition, f"2026-11-08T1{i % 24:02d}:00:00+00:00", home, away
        )
        _bulk_single(db, spread_fid, status="won", settled=True)
    spread = paper_account_face(db)
    assert spread.independent_exposures_n == 201  # 1 同场 + 200 跨场
    assert spread.sample_sufficient is True


def test_realized_roi_dual_columns(db: sqlite3.Connection) -> None:
    """票 13：ROI 双栏——等注口径与按场口径并列（资金规则一致性）。

    外部审计数值例：场 1 两注 +1/−1、场 2 一注 +1（各 stake ¥1）——
    等注（stake 加权）ROI=1/3≈0.3333；按场口径先算各场 ROI 再跨场
    平均=(0+1)/2=0.5。
    """
    f1 = _fixture(db, "申", 21)
    f2 = _fixture(db, "酉", 22)
    bets = [
        _bet(db, stake=2.0, strategy=None, fid=f1, req_tag="a"),
        _bet(db, stake=2.0, strategy=None, fid=f1, req_tag="b"),
        _bet(db, stake=2.0, strategy=None, fid=f2),
    ]
    outcomes = (
        (BetStatus.WON, 2.0, 4.0),
        (BetStatus.LOST, -2.0, 0.0),
        (BetStatus.WON, 2.0, 4.0),
    )
    for bet, (status, profit, payout) in zip(bets, outcomes, strict=True):
        _settle(
            db,
            bet,
            status=status,
            profit=profit,
            payout=payout,
            settled_at="2026-11-09T10:00:00+00:00",
        )
    face = paper_account_face(db)
    manual = next(f for f in face.strategies if f.strategy == "manual")
    assert manual.realized_roi == pytest.approx(0.3333)  # round 4dp（读面惯例）
    assert manual.realized_roi_per_match == pytest.approx(0.5)


# ---- E-37 探针读数面增强（method-audit 票 10：D-1/D-2/D-3 + ≥200 触发钩子） ----


def _kickoff_fixture(db: sqlite3.Connection, tag: str, kickoff: str) -> int:
    """只带开球时刻的场次（读数面测试不依赖竞彩码/快照链）。"""
    competition = fx_store.upsert_competition(db, "英超", tier=Tier.TIER1)
    home = fx_store.upsert_team(db, f"主{tag}")
    away = fx_store.upsert_team(db, f"客{tag}")
    return fx_store.upsert_fixture(db, competition, kickoff, home, away)


def _probe_bet(
    db: sqlite3.Connection,
    *,
    clv: float | None,
    ev: float | None = None,
    odds: float = 2.0,
    kickoff: str = "2026-11-08T15:00:00+00:00",
    placed: str = "2026-11-08T12:00:00+00:00",
    source: str | None = "calibration_probe",
    strategy: str | None = "auto-v2",
    status: str = "won",
    mode: str = "paper",
    tag: str = "甲",
) -> int:
    """直插一条带 CLV/EV 快照的探针形态注（聚合口径测试种子）。"""
    fixture = _kickoff_fixture(db, tag, kickoff)
    settled = status != "open"
    db.execute(
        """
        INSERT INTO bets (mode, market_kind, stake_cents, placed_at, created_at,
                          status, payout_cents, profit_cents, settled_at,
                          strategy_version, edge_source, clv, snap_ev_model)
        VALUES (?, 'fixed', 200, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mode,
            placed,
            placed,
            status,
            400 if settled else None,
            200 if settled else None,
            "2026-11-09T10:00:00+00:00" if settled else None,
            strategy,
            source,
            clv,
            ev,
        ),
    )
    bet_id = int(db.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    db.execute(
        "INSERT INTO bet_legs (bet_id, fixture_id, market_code, selection_code,"
        " locked_odds) VALUES (?, ?, 'had', 'h', ?)",
        (bet_id, fixture, odds),
    )
    db.commit()
    return bet_id


def test_sign_test_p_matches_exact_binomial() -> None:
    """D-1 符号检验=对 50/50 的两侧精确二项（26 注级小样本即出读数）。

    手算黄金例：beats=20/n=26 → 2·Σ_{k≤6}C(26,k)/2²⁶=2·313912/67108864
    ≈0.009355；对称侧（beats=13/n=26）p 封顶 1.0；n=0 无读数=None。
    """
    assert sign_test_p(20, 26) == pytest.approx(0.009355)
    assert sign_test_p(13, 26) == pytest.approx(1.0)
    assert sign_test_p(0, 1) == pytest.approx(1.0)  # 单注任一侧都无证据
    assert sign_test_p(8, 8) == pytest.approx(0.0078125, abs=1e-6)  # 2·C(8,0)/2⁸
    assert sign_test_p(0, 0) is None


def test_probe_clv_reading_beat_rate_and_sign(
    db: sqlite3.Connection,
) -> None:
    """D-1：beat=clv>0 缩数；符号检验分母剔除恰零平局（教科书口径）。

    8 注：5 正 2 负 1 恰零 → beat_rate=5/8；sign n=7（平局剔除），
    p=2·(C(7,0)+C(7,1)+C(7,2))/2⁷=58/128=0.453125（手算）。F3：ties
    上公开面，(beats,n,sign_p) 可复算。
    """
    for idx, clv in enumerate((0.02, 0.01, 0.03, 0.05, 0.01, -0.02, -0.01, 0.0)):
        _probe_bet(db, clv=clv, tag=f"甲{idx}")
    reading = probe_clv_reading(db)
    assert reading.probe_n == 8
    assert reading.anchored_n == 8
    assert reading.all_face.n == 8
    assert reading.all_face.beats == 5
    assert reading.all_face.ties == 1
    assert reading.all_face.beat_rate == pytest.approx(0.625)
    assert reading.all_face.sign_p == pytest.approx(0.453125)
    # F3 复算钉子：公开面 (beats, n, ties) 直推 sign 检验输入
    assert reading.all_face.sign_p == sign_test_p(
        reading.all_face.beats, reading.all_face.n - reading.all_face.ties
    )
    assert [f.source for f in reading.sources] == ["calibration_probe"]
    assert reading.sources[0].beat_rate == pytest.approx(0.625)
    assert reading.sources[0].ties == 1


def test_probe_clv_reading_population_discipline(
    db: sqlite3.Connection,
) -> None:
    """读数人口=已结算 auto 纸面固定注：人工/live/open/无腿池注不入面。

    已结算但无锚行（backfill skipped_no_anchor 真实中间态）计 probe_n
    （触发线分母）不入 anchored 读数。
    """
    _probe_bet(db, clv=0.02)  # 人口内基准行
    _probe_bet(db, clv=None, tag="乙")  # 已结算无锚（skipped_no_anchor 形态）
    _probe_bet(db, clv=0.01, strategy=None, source=None, tag="丙")  # 人工纸面
    _probe_bet(db, clv=0.01, mode="live", tag="丁")  # live 注
    _probe_bet(db, clv=None, status="open", tag="戊")  # 未结算
    # 无腿池形态注（彩池探针不走 CLV 仪器面）
    db.execute(
        "INSERT INTO bets (mode, market_kind, stake_cents, created_at, status,"
        " settled_at, strategy_version) VALUES ('paper', 'pool', 200,"
        " '2026-11-08T12:00:00+00:00', 'won', '2026-11-09T10:00:00+00:00',"
        " 'auto-v2')"
    )
    db.commit()
    reading = probe_clv_reading(db)
    assert reading.probe_n == 2  # 基准 + 无锚行
    assert reading.anchored_n == 1
    assert reading.all_face.n == 1


def test_probe_clv_reading_retention_monthly_and_lag_buckets(
    db: sqlite3.Connection,
) -> None:
    """D-2：retention=Σclv/Σev 逐月滚动 + 拍点-开球时距分层（>24h 桶必设）。

    数值例全手算：2026-11 三注 Σev=0.20/Σclv=0.02 → 0.10；
    2026-12 两注 Σev=0.10/Σclv=0.07 → 0.70。时距桶按最早腿开球−拍点
    （placed_at 缺省回落 created_at）：60min→0-2h、[120min,24h)→2-24h、
    ≥24h→24h+，负值/不可解析→unknown。
    """
    rows = (
        # (clv, ev, kickoff, placed) —— 时距：60min / 14h / 60h / 36h / 120min
        (0.02, 0.04, "2026-11-08T13:00:00+00:00", "2026-11-08T12:00:00+00:00"),
        (0.01, 0.06, "2026-11-09T02:00:00+00:00", "2026-11-08T12:00:00+00:00"),
        (-0.01, 0.10, "2026-11-10T00:00:00+00:00", "2026-11-08T12:00:00+00:00"),
        (0.04, 0.05, "2026-12-07T00:00:00+00:00", "2026-12-05T12:00:00+00:00"),
        (0.03, 0.05, "2026-12-05T14:00:00+00:00", "2026-12-05T12:00:00+00:00"),
    )
    for idx, (clv, ev, kickoff, placed) in enumerate(rows):
        _probe_bet(db, clv=clv, ev=ev, kickoff=kickoff, placed=placed, tag=f"戊{idx}")
    reading = probe_clv_reading(db)
    assert [(m.month, m.n, m.retention) for m in reading.monthly_retention] == [
        ("2026-11", 3, pytest.approx(0.10)),
        ("2026-12", 2, pytest.approx(0.70)),
    ]
    november = reading.monthly_retention[0]
    assert november.mean_ev == pytest.approx(0.066667, abs=1e-6)
    assert november.mean_clv == pytest.approx(0.006667, abs=1e-6)
    lags = {face.label: face for face in reading.by_kickoff_lag}
    assert set(lags) == {"0-2h", "2-24h", "24h+"}
    assert lags["0-2h"].n == 1
    assert lags["0-2h"].beat_rate == pytest.approx(1.0)
    assert lags["0-2h"].retention == pytest.approx(0.50)
    assert lags["2-24h"].n == 2
    assert lags["2-24h"].retention == pytest.approx(0.04 / 0.11, abs=1e-4)
    assert lags["24h+"].n == 2
    assert lags["24h+"].beat_rate == pytest.approx(0.5)
    assert lags["24h+"].retention == pytest.approx(0.20)
    assert reading.retention_overall == pytest.approx(0.30)
    assert "个人比率" in reading.retention_caveat
    assert "不外推" in reading.retention_caveat


def test_probe_clv_reading_retention_none_when_ev_not_positive(
    db: sqlite3.Connection,
) -> None:
    """Σev≤0（账面 EV 全非正）时 retention=None——不造无意义比率。"""
    _probe_bet(db, clv=0.01, ev=-0.02, tag="己")
    reading = probe_clv_reading(db)
    assert reading.retention_overall is None
    assert reading.monthly_retention[0].retention is None


def test_probe_clv_reading_odds_bands_and_parity_note(
    db: sqlite3.Connection,
) -> None:
    """D-3：赔率带按联合赔率（串关=腿赔率积）分桶；带内 beat 天然高≠技能。

    边界半开 [下界,上界)：1.50 落 1.50-2.00 带；2×2 串关联合 4.00 落
    3.00-5.00 带。
    """
    for idx, odds in enumerate((1.30, 1.50, 2.50, 8.00)):
        _probe_bet(db, clv=0.02, odds=odds, tag=f"庚{idx}")
    # 2串1：联合赔率 2.0×2.0=4.00 → 3.00-5.00
    fixture_a = _kickoff_fixture(db, "辛", "2026-11-08T15:00:00+00:00")
    fixture_b = _kickoff_fixture(db, "壬", "2026-11-08T17:00:00+00:00")
    db.execute(
        """
        INSERT INTO bets (mode, market_kind, stake_cents, created_at, status,
                          payout_cents, profit_cents, settled_at,
                          strategy_version, edge_source, clv)
        VALUES ('paper', 'fixed', 200, '2026-11-08T12:00:00+00:00', 'won', 800,
                600, '2026-11-09T10:00:00+00:00', 'auto-v2',
                'calibration_probe', 0.03)
        """
    )
    parlay_id = int(db.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])
    db.executemany(
        "INSERT INTO bet_legs (bet_id, fixture_id, market_code, selection_code,"
        " locked_odds) VALUES (?, ?, 'had', 'h', 2.0)",
        [(parlay_id, fixture_a), (parlay_id, fixture_b)],
    )
    db.commit()
    reading = probe_clv_reading(db)
    bands = {face.label: face.n for face in reading.by_odds_band}
    assert bands == {
        "1.00-1.50": 1,
        "1.50-2.00": 1,
        "2.00-3.00": 1,
        "3.00-5.00": 1,
        "5.00+": 1,
    }
    assert "≠技能" in reading.band_caveat
    # 串关拍点缺 placed_at → 回落 created_at；时距取最早腿开球（15:00）−
    # 拍点 12:00=180min → 2-24h（与四条单关同桶，5 注全落）
    assert {face.label: face.n for face in reading.by_kickoff_lag} == {"2-24h": 5}


def test_probe_clv_reading_trigger_line_vs_200(db: sqlite3.Connection) -> None:
    """≥200 触发钩子：读数面带计数 vs 200 提示行（重跑 E-30 与 σ_CLV 同批）。"""
    _probe_bet(db, clv=0.02, tag="癸")
    small = probe_clv_reading(db)
    assert "1/200" in small.trigger_note
    assert "E-30" in small.trigger_note
    for idx in range(200):
        _probe_bet(db, clv=0.01, tag=f"子{idx}")
    reached = probe_clv_reading(db)
    assert "201/200" in reached.trigger_note


def test_probe_clv_reading_legacy_naive_kickoff_real_bucket(
    db: sqlite3.Connection,
) -> None:
    """F4：v1 legacy 北京墙钟 naive 开球串经 kickoff_to_utc 真转换入真桶。

    naive「2026-11-08T20:00」=北京墙钟=12:00 UTC，拍点 12:00 UTC → 0min
    → 0-2h 桶（旧 _parse_ts 单模读会当 UTC 解释→负时距→系统性 unknown）。
    坏开球串仍诚实落 unknown。
    """
    _probe_bet(
        db,
        clv=0.02,
        kickoff="2026-11-08T20:00:00",  # v1 legacy 北京墙钟 naive
        placed="2026-11-08T12:00:00+00:00",
        tag="丑",
    )
    _probe_bet(
        db,
        clv=0.01,
        kickoff="not-a-date",  # 坏串 → unknown
        placed="2026-11-08T12:00:00+00:00",
        tag="寅",
    )
    reading = probe_clv_reading(db)
    assert {face.label: face.n for face in reading.by_kickoff_lag} == {
        "0-2h": 1,
        "unknown": 1,
    }


def test_probe_clv_reading_all_tie_clvs_sign_p_none(
    db: sqlite3.Connection,
) -> None:
    """F1 回归：锚定注全恰零平局（sign_n=0）→ sign_p=None，晨检不炸。

    晨检 30 项是整检面——读数段渲染不得对 None 抛 TypeError。
    """
    for idx in range(3):
        _probe_bet(db, clv=0.0, tag=f"卯{idx}")
    reading = probe_clv_reading(db)
    assert reading.all_face.ties == 3
    assert reading.all_face.sign_p is None
    item = check_paper_account(db)
    assert item.status == "ok"
    assert "sign p=n/a" in item.detail
    assert "beat 0/3=0%" in item.detail


def test_probe_clv_reading_retention_denominator_visible(
    db: sqlite3.Connection,
) -> None:
    """F2 回归：retention 分母（EV 双全行）在 face 与渲染恒可见。

    3 注同桶、仅 2 注带 EV 快照：stratum n=3 而 retention 分母=2——
    层面 retention_n 显式分母、全距 retention_n=2、晨检串带 (n2)/den2。
    """
    for clv, ev in ((0.02, 0.03), (0.01, 0.02), (-0.01, None)):
        _probe_bet(db, clv=clv, ev=ev, tag="辰")
    reading = probe_clv_reading(db)
    assert reading.retention_n == 2
    assert reading.retention_overall == pytest.approx(0.6)
    lag = reading.by_kickoff_lag[0]
    assert lag.n == 3
    assert lag.retention_n == 2
    assert lag.retention == pytest.approx(0.6)
    assert reading.by_odds_band[0].retention_n is None  # 赔率带恒 None（D-3）
    item = check_paper_account(db)
    assert "retention=60%(n2)" in item.detail
    assert "ret60%(den2)" in item.detail


def test_probe_clv_reading_tiny_sign_p_renders_below_precision(
    db: sqlite3.Connection,
) -> None:
    """F5：p 低于显示精度渲染 p<0.001，不出 p=0.000 的误导零。"""
    for idx in range(12):  # 全 beat：p=2/2¹²≈0.000488<0.001
        _probe_bet(db, clv=0.02, tag=f"巳{idx}")
    reading = probe_clv_reading(db)
    assert reading.all_face.sign_p is not None
    assert reading.all_face.sign_p < 0.001
    item = check_paper_account(db)
    assert "sign p<0.001" in item.detail


def test_probe_clv_reading_empty_db_honest(db: sqlite3.Connection) -> None:
    """空库=未开始不冒充：零注读数全 None/空表，触发线仍可见。"""
    reading = probe_clv_reading(db)
    assert reading.probe_n == 0
    assert reading.anchored_n == 0
    assert reading.all_face.n == 0
    assert reading.all_face.beat_rate is None
    assert reading.all_face.sign_p is None
    assert reading.monthly_retention == []
    assert reading.by_odds_band == []
    assert reading.by_kickoff_lag == []
    assert "0/200" in reading.trigger_note
