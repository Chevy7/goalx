"""逐级减量与税后报告（evaluation/ticket_funnel）：合成 Silver 上的计数与税后净额。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import UTC, date, datetime

import duckdb

from goalx_backend.betting import store as bt_store
from goalx_backend.betting import tax
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import jc_menu
from goalx_backend.evaluation import replay_clock
from goalx_backend.evaluation import ticket_funnel as tf
from goalx_backend.markets import CRS_KEYS, HAFU_KEYS
from goalx_backend.models import (
    BetMode,
    BetStatus,
    LegInput,
    MarketKind,
    MatchCodeInput,
    SettlementInput,
    Tier,
)
from goalx_backend.settlement import ResultFacts

ALL = ("had", "hhad", "ttg", "crs", "hafu")
CRS_SILVER = tuple(key[1:] for key in CRS_KEYS)  # Silver outcome 码（s 前缀已剥）

SAT = datetime(2026, 10, 17, tzinfo=UTC)
SUN = datetime(2026, 10, 18, tzinfo=UTC)
MAY = datetime(2023, 5, 6, tzinfo=UTC)
BEAT = tf.decision_beat_ms(date(2026, 10, 17))  # 北京周六 19:00 = 11:00 UTC


def _ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def at(day: datetime, hour: int, minute: int = 0) -> int:
    """某个 UTC 日子里的时刻 → epoch ms（合成数据一律按 UTC 摆位）。"""
    return _ms(day.replace(hour=hour, minute=minute))


SAT_18 = at(SAT, 10)  # 北京周六 18:00
SAT_23 = at(SAT, 15)  # 北京周六 23:00


def _silver_db() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(
        """
        CREATE TABLE jc_sp_change_event (
            match_id VARCHAR, playtype VARCHAR, outcome VARCHAR, goal_line DOUBLE,
            published_at TIMESTAMP WITH TIME ZONE, observed_at TIMESTAMP WITH TIME ZONE,
            source_order INTEGER, odds_h DOUBLE, odds_d DOUBLE, odds_a DOUBLE,
            sp DOUBLE, kickoff TIMESTAMP WITH TIME ZONE, league VARCHAR)
        """
    )
    return con


def _row(
    con: duckdb.DuckDBPyConnection,
    match_id: str,
    playtype: str,
    published_ms: int,
    kickoff_ms: int | None,
    *,
    observed_ms: int | None = None,
    outcome: str | None = None,
    goal_line: float | None = None,
    order: int = 0,
    triple: tuple[float | None, float | None, float | None] | None = None,
    sp: float | None = None,
) -> None:
    con.execute(
        "INSERT INTO jc_sp_change_event VALUES "
        "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '假联赛')",
        [
            match_id,
            playtype,
            outcome,
            goal_line,
            datetime.fromtimestamp(published_ms / 1000, tz=UTC),
            None
            if observed_ms is None
            else datetime.fromtimestamp(observed_ms / 1000, tz=UTC),
            order,
            None if triple is None else triple[0],
            None if triple is None else triple[1],
            None if triple is None else triple[2],
            sp,
            None
            if kickoff_ms is None
            else datetime.fromtimestamp(kickoff_ms / 1000, tz=UTC),
        ],
    )


def _seed(
    con: duckdb.DuckDBPyConnection,
    match_id: str,
    kickoff_ms: int | None,
    plays: tuple[str, ...],
    *,
    published_ms: int,
    observed_ms: int,
    had: tuple[float | None, float | None, float | None] = (2.0, 3.0, 4.0),
) -> None:
    """在同一个源自报时刻给指定玩法落一整格（had 三价可缺一角）。"""
    for play in plays:
        if play == "had":
            _row(
                con,
                match_id,
                "had",
                published_ms,
                kickoff_ms,
                observed_ms=observed_ms,
                triple=had,
            )
        elif play == "hhad":
            _row(
                con,
                match_id,
                "hhad",
                published_ms,
                kickoff_ms,
                observed_ms=observed_ms,
                goal_line=-1.0,
                triple=(2.9, 3.3, 2.1),
            )
        else:
            codes: tuple[str, ...] = {
                "ttg": tuple(str(n) for n in range(8)),
                "crs": CRS_SILVER,
                "hafu": HAFU_KEYS,
            }[play]
            for order, code in enumerate(codes):
                _row(
                    con,
                    match_id,
                    play,
                    published_ms,
                    kickoff_ms,
                    observed_ms=observed_ms,
                    outcome=code,
                    order=order,
                    sp=8.0,
                )


def _seed_one_sale_day(con: duckdb.DuckDBPyConnection) -> None:
    """一个北京周六销售日 + 各类边界场。

    名义停售锚（replay_clock.sale_stop_ms，UTC）：A 11:00 / B 13:30 /
    C 14:00 / D 10:20 / E 11:30 / F 14:00 / I 12:00。
    """
    # A：五玩法一格，价龄 10 分钟，本机可见
    _seed(
        con,
        "A",
        at(SAT, 12),
        ALL,
        published_ms=at(SAT, 10, 50),
        observed_ms=at(SAT, 10, 55),
    )
    # B：两代价——早一代让 19:00 决策拍有完整格，晚一代决定停售锚上的价龄（5 分钟）
    _seed(
        con,
        "B",
        at(SAT, 14, 30),
        ALL,
        published_ms=at(SAT, 9, 30),
        observed_ms=at(SAT, 15),
    )
    _seed(
        con,
        "B",
        at(SAT, 14, 30),
        ALL,
        published_ms=at(SAT, 13, 25),
        observed_ms=at(SAT, 15),
        had=(2.5, 3.0, 2.8),
    )
    # C：凌晨场（销售日仍是周六）；晚一代 had/hhad 已 20 分钟，其余 5 分钟
    _seed(
        con, "C", at(SAT, 17), ALL, published_ms=at(SAT, 9), observed_ms=at(SAT, 15, 30)
    )
    _seed(
        con,
        "C",
        at(SAT, 17),
        ("had", "hhad"),
        published_ms=at(SAT, 13, 40),
        observed_ms=at(SAT, 15, 30),
        had=(1.5, 3.0, 6.0),
    )
    _seed(
        con,
        "C",
        at(SAT, 17),
        ("ttg", "crs", "hafu"),
        published_ms=at(SAT, 13, 55),
        observed_ms=at(SAT, 15, 30),
    )
    # D：距决策拍仅 20 分钟（进漏斗、不进组票）；只有 HAD，价龄 30 分钟
    _seed(
        con,
        "D",
        at(SAT, 11, 20),
        ("had",),
        published_ms=at(SAT, 9, 50),
        observed_ms=at(SAT, 11),
    )
    # E：只有 ttg——不是官方销售 ID
    _seed(
        con,
        "E",
        at(SAT, 12, 30),
        ("ttg",),
        published_ms=at(SAT, 11),
        observed_ms=at(SAT, 11, 5),
    )
    # F：HAD 价晚于停售锚才发布
    _seed(
        con,
        "F",
        at(SAT, 15, 30),
        ("had",),
        published_ms=at(SAT, 14, 30),
        observed_ms=at(SAT, 14, 35),
    )
    # I：HAD 缺一角
    _seed(
        con,
        "I",
        at(SAT, 13),
        ("had",),
        published_ms=at(SAT, 10, 30),
        observed_ms=at(SAT, 10, 35),
        had=(2.2, 3.1, None),
    )
    _seed(
        con, "G", None, ("had",), published_ms=at(SAT, 10), observed_ms=at(SAT, 10)
    )  # 无开球
    _seed(
        con,
        "H",
        at(SUN, 12),
        ("had",),
        published_ms=at(SUN, 10),
        observed_ms=at(SUN, 10),
    )  # 锚在窗外


def _build(
    con: duckdb.DuckDBPyConnection,
    results: dict[str, ResultFacts] | None = None,
    stake: float = tf.TICKET_STAKE,
    status_of: tf.StatusResolver | None = None,
) -> tf.TicketFunnelReport:
    """周六窗口（北京 18:00–23:00）上的漏斗。"""
    return tf.build_ticket_funnel(
        con,
        from_ms=SAT_18,
        to_ms=SAT_23,
        results=results,
        stake=stake,
        status_of=status_of,
    )


def _layer(report: tf.TicketFunnelReport, name: str) -> tf.FunnelLayer:
    return next(layer for layer in report.layers if layer.name == name)


# ---- 漏斗各层 ----


def test_funnel_counts_each_layer_and_drops() -> None:
    """合成 Silver：逐层按玩法计数正确，逐层差量对得上。"""
    con = _silver_db()
    _seed_one_sale_day(con)
    report = _build(con)
    assert report.excluded == {"kickoff_unknown": 1, "anchor_outside_window": 1}
    assert [layer.name for layer in report.layers] == [
        "l1_corpus",
        "l2_had_sold",
        "l3_priced_source_clock",
        "l3b_locally_visible",
        "l4_grid_complete",
        "l5_age_le_15m",
    ]
    l1, l2, l3, l3b, l4, l5 = report.layers
    assert l1.by_market == {"had": 6, "hhad": 3, "ttg": 4, "crs": 3, "hafu": 3}
    assert l1.all_markets == 3
    assert l1.drop_from_parent == {}
    assert l2.by_market == {
        "had": 6,
        "hhad": 3,
        "ttg": 3,
        "crs": 3,
        "hafu": 3,
    }  # E 出局
    assert l2.drop_from_parent == {
        "had": 0,
        "hhad": 0,
        "ttg": 1,
        "crs": 0,
        "hafu": 0,
        "all": 0,
    }
    assert l3.by_market == {
        "had": 5,
        "hhad": 3,
        "ttg": 3,
        "crs": 3,
        "hafu": 3,
    }  # F 的 HAD 晚于锚
    assert l3.drop_from_parent == {
        "had": 1,
        "hhad": 0,
        "ttg": 0,
        "crs": 0,
        "hafu": 0,
        "all": 0,
    }
    assert l3b.by_market == {
        "had": 2,
        "hhad": 1,
        "ttg": 1,
        "crs": 1,
        "hafu": 1,
    }  # 本机可见：A、I
    assert l3b.drop_from_parent == {
        "had": 3,
        "hhad": 2,
        "ttg": 2,
        "crs": 2,
        "hafu": 2,
        "all": 2,
    }
    assert l4.by_market == {
        "had": 4,
        "hhad": 3,
        "ttg": 3,
        "crs": 3,
        "hafu": 3,
    }  # I 缺一角
    assert l4.drop_from_parent == {
        "had": 1,
        "hhad": 0,
        "ttg": 0,
        "crs": 0,
        "hafu": 0,
        "all": 0,
    }
    assert l5.by_market == {
        "had": 2,
        "hhad": 2,
        "ttg": 3,
        "crs": 3,
        "hafu": 3,
    }  # C 的 had/hhad 已 20 分钟
    assert l5.drop_from_parent == {
        "had": 2,
        "hhad": 1,
        "ttg": 0,
        "crs": 0,
        "hafu": 0,
        "all": 1,
    }
    assert l5.parent == "l4_grid_complete"
    assert l3b.parent == "l3_priced_source_clock"  # 旁支：L4 不从 L3b 收窄
    assert l4.parent == "l3_priced_source_clock"
    con.close()


def test_funnel_window_narrowing_and_determinism() -> None:
    """窗口只取名义锚落在窗内的 ID；同输入重跑逐值相同（含 to_dict）。"""
    con = _silver_db()
    _seed_one_sale_day(con)
    first = _build(con)
    second = _build(con)
    assert first == second
    assert first.to_dict() == second.to_dict()
    assert json.dumps(first.to_dict()) == json.dumps(second.to_dict())
    # 窗口收窄到北京周六 19:00–22:00（UTC 11:00–14:00）：只剩 A、B、E、I
    narrow = tf.build_ticket_funnel(con, from_ms=at(SAT, 11), to_ms=at(SAT, 14))
    assert _layer(narrow, "l1_corpus").all_markets == 2  # A、B
    assert _layer(narrow, "l2_had_sold").by_market["had"] == 3  # A、B、I
    assert narrow.excluded == {"anchor_outside_window": 4, "kickoff_unknown": 1}
    con.close()


def test_funnel_empty_input_is_all_zero() -> None:
    """空输入：各层全零、组票层全零，to_dict 可序列化，不报错。"""
    con = _silver_db()
    report = _build(con)
    assert report.excluded == {}
    assert len(report.layers) == 6
    for layer in report.layers:
        assert layer.by_market == dict.fromkeys(tf.MARKET_CODES, 0)
        assert layer.all_markets == 0
    tickets = report.tickets
    assert (tickets.sale_days_n, tickets.candidate_matches_n, tickets.pairs_n) == (
        0,
        0,
        0,
    )
    assert tickets.pairs_by_eligibility == {}
    assert tickets.problem_counts == {}
    assert tickets.faces["unknown"].net_after_tax == 0.0
    assert tickets.faces["saleable"].bets_n == 0
    payload = report.to_dict()
    assert json.dumps(payload, ensure_ascii=False)
    assert payload["tickets"]["faces"]["unknown"]["rule_version"] == "jc-incidental-v1"
    con.close()


def test_decision_beat_is_beijing_1900_of_sale_day() -> None:
    assert at(SAT, 11) == BEAT
    # 凌晨场的销售日是前一自然日：决策拍随销售日走，停售锚落前夜 22:00
    small_hours = at(SAT, 17)  # 周日 01:00 北京（= 周六 17:00 UTC）
    assert replay_clock.sale_day_of(small_hours) == date(2026, 10, 17)
    assert replay_clock.sale_stop_ms(small_hours) == at(SAT, 14)
    assert tf.decision_beat_ms(date(2026, 10, 17)) <= replay_clock.sale_stop_ms(
        small_hours
    )


# ---- 组票层 ----


def test_funnel_ticket_layer_counts_and_problems() -> None:
    """组票层：候选/对数/两腿有价/资格三态/问题计数。"""
    con = _silver_db()
    _seed_one_sale_day(con)
    tickets = _build(con).tickets
    assert tickets.sale_days_n == 1
    assert tickets.candidate_matches_n == 5  # A B C F I（D 距决策拍仅 20 分钟）
    assert tickets.pairs_n == 10
    assert tickets.priced_pairs_n == 6  # F 在 19:00 决策拍上还没有 HAD 价
    assert tickets.pairs_by_eligibility == {"known_unsaleable": 3, "unknown": 3}
    assert tickets.problem_counts == {
        "grid_incomplete": 3,
        "parlay_formula_unknown": 6,  # Silver 菜单没有过关公式证据（组合许可未知）
        "parlay_permission_unknown": 6,  # Silver 菜单没有玩法级开关证据
        "price_age_unbounded": 6,  # 研究口径不设价龄阈值——原因留痕
        "quote_not_visible_at_anchor": 5,  # 回填数据对老锚本机不可见——原因留痕
        "sale_status_unknown": 6,  # Silver 没有销售状态证据——两条独立的未知
        "selection_missing": 3,
    }
    assert tickets.tickets_n == 45  # 3 对完整 ×9 + 3 对含 I ×6（I 缺客胜价）
    assert set(tickets.faces) == {"saleable", "unknown"}
    con.close()


def test_funnel_after_tax_net_with_and_without_results() -> None:
    """给了官方赛果：按销售日归组结算与计税；不给赛果则全 open、净额 0。"""
    con = _silver_db()
    _seed_one_sale_day(con)
    results = {
        "A": ResultFacts(home_goals=1, away_goals=0),
        "B": ResultFacts(home_goals=0, away_goals=2),
        "C": ResultFacts(home_goals=1, away_goals=1),
        "I": ResultFacts(home_goals=2, away_goals=0),
    }
    report = _build(con, results=results)
    unknown = report.tickets.faces["unknown"]
    # 3 对 × 9 张 = 27 张；各对恰一张中（B 取决策拍上的早一代价）：
    # 2×2.0×4.0、2×2.0×3.0、2×4.0×3.0
    assert (unknown.bets_n, unknown.settled_n, unknown.open_n) == (27, 27, 0)
    assert (unknown.won_n, unknown.lost_n, unknown.void_n) == (3, 24, 0)
    assert unknown.prize_gross == 52.0
    assert unknown.stake == 54.0
    assert unknown.tax == 0.0  # 同一销售日并组 52 元，远在免征线内
    assert unknown.net_after_tax == -2.0
    assert unknown.groups_n == 1
    assert unknown.rule_version == "jc-incidental-v1"
    assert unknown.counterfactual_groups_n == 0
    assert report.tickets.faces["saleable"] == tax.after_tax_totals([])
    assert report.tickets.pairs_by_eligibility.get("saleable", 0) == 0  # 过关许可无证据

    blind = _build(con)
    blind_unknown = blind.tickets.faces["unknown"]
    assert (blind_unknown.settled_n, blind_unknown.open_n) == (0, 27)
    assert blind_unknown.net_after_tax == 0.0
    con.close()


def test_funnel_groups_tax_per_sale_day_and_flags_counterfactual() -> None:
    """税组=同一销售日：同日各对的奖金并组；2024-09-01 前的销售日标反事实。"""
    con = _silver_db()
    # 2023-05-06（周六）三场，决策拍 19:00 北京 = 11:00 UTC；价都发在拍前
    for name, kickoff in (("X", at(MAY, 12)), ("Y", at(MAY, 14)), ("Z", at(MAY, 16))):
        _seed(
            con,
            name,
            kickoff,
            ("had",),
            published_ms=at(MAY, 10),
            observed_ms=at(MAY, 10),
            had=(1.2, 6.0, 12.0),
        )
    results = {name: ResultFacts(home_goals=3, away_goals=0) for name in "XYZ"}
    report = tf.build_ticket_funnel(
        con, from_ms=at(MAY, 9), to_ms=at(MAY, 16), results=results
    )
    unknown = report.tickets.faces["unknown"]
    assert unknown.settled_n == 27  # 3 对 × 9 张
    assert unknown.won_n == 3  # 每对恰「主胜×主胜」一张：2×1.2×1.2=2.88
    assert unknown.prize_gross == 8.64
    assert unknown.tax == 0.0
    assert unknown.groups_n == 1
    assert unknown.counterfactual_groups_n == 1  # 2023-05-06 早于 2024-09-01
    assert unknown.net_after_tax == -45.36  # 8.64 − 54
    con.close()


def test_funnel_groups_tax_within_sale_day_across_threshold() -> None:
    """同一销售日的票并成一个计税组：单张都不越线，并组越线才按全额计税。"""
    con = _silver_db()
    for name, kickoff in (("X", at(SAT, 12)), ("Y", at(SAT, 14)), ("Z", at(SAT, 16))):
        _seed(
            con,
            name,
            kickoff,
            ("had",),
            published_ms=at(SAT, 10),
            observed_ms=at(SAT, 10),
            had=(1.5, 4.0, 8.0),
        )
    results = {
        "X": ResultFacts(home_goals=1, away_goals=0),
        "Y": ResultFacts(home_goals=1, away_goals=1),
        "Z": ResultFacts(home_goals=0, away_goals=0),
    }
    report = _build(con, results=results, stake=600.0)
    unknown = report.tickets.faces["unknown"]
    assert unknown.settled_n == 27
    assert unknown.won_n == 3
    # 中的三张：X主×Y平 3600、X主×Z平 3600、Y平×Z平 9600——单张都在线内
    assert unknown.prize_gross == 16800.0
    assert unknown.groups_n == 1
    assert unknown.tax == 3360.0  # 并组 16800 越线，按全额 20%
    assert unknown.net_after_tax == 16800.0 - 3360.0 - 27 * 600.0
    con.close()


# ---- 已购票税后报告 ----


def _fixture_with_code(db: sqlite3.Connection, n: int, business_date: str) -> int:
    competition = fx_store.upsert_competition(db, "假联赛", tier=Tier.TIER2)
    home = fx_store.upsert_team(db, f"纸主{n}")
    away = fx_store.upsert_team(db, f"纸客{n}")
    fid = fx_store.upsert_fixture(
        db, competition, "2026-10-17T12:00:00+00:00", home, away
    )
    fx_store.upsert_match_code(
        db,
        MatchCodeInput(
            fixture_id=fid,
            kind="jingcai",
            business_date=business_date,
            code=f"周六{n:03d}",
            source_match_id=str(9000 + n),
        ),
    )
    return fid


def _bet(
    db: sqlite3.Connection,
    mode: BetMode,
    *,
    stake: float,
    legs: tuple[tuple[int, str, float], ...] = (),
    purchased: bool = True,
) -> int:
    """建一注（默认已购）并落腿；结算由调用方另行落。"""
    bet_id = bt_store.create_bet(db, mode, MarketKind.FIXED, stake, purchased=purchased)
    for fixture_id, selection, odds in legs:
        bt_store.add_leg(
            db,
            bet_id,
            LegInput(
                fixture_id=fixture_id,
                market_code="had",
                selection_code=selection,
                locked_odds=odds,
            ),
        )
    db.commit()
    return bet_id


def _settle(
    db: sqlite3.Connection, bet_id: int, status: BetStatus, stake: float, payout: float
) -> None:
    profit = {"won": payout - stake, "lost": -stake, "void": 0.0}[status.value]
    bt_store.save_settlement(
        db,
        SettlementInput(
            bet_id=bet_id,
            status=status,
            stake=stake,
            payout=payout,
            profit=profit,
            detail={"status": status.value},
        ),
    )
    db.commit()


def test_after_tax_report_splits_paper_and_live_denominators(db) -> None:
    """纸面与真实各按自己的分母；同期同游戏并组计税；窗外与未购不进。"""
    d1 = _fixture_with_code(db, 1, "2026-10-17")
    d2 = _fixture_with_code(db, 2, "2026-10-17")
    d3 = _fixture_with_code(db, 3, "2026-10-18")
    first = _bet(db, BetMode.PAPER, stake=2000.0, legs=((d1, "h", 3.0),))
    second = _bet(db, BetMode.PAPER, stake=2000.0, legs=((d2, "h", 3.0),))
    _settle(db, first, BetStatus.WON, 2000.0, 6000.0)
    _settle(db, second, BetStatus.WON, 2000.0, 6000.0)
    outside = _bet(db, BetMode.PAPER, stake=2.0, legs=((d3, "h", 3.0),))
    _settle(db, outside, BetStatus.WON, 2.0, 6.0)
    lost = _bet(db, BetMode.PAPER, stake=2.0, legs=((d1, "h", 3.0),))
    _settle(db, lost, BetStatus.LOST, 2.0, 0.0)
    void = _bet(db, BetMode.PAPER, stake=2.0, legs=((d1, "h", 3.0),))
    _settle(db, void, BetStatus.VOID, 2.0, 2.0)
    live = _bet(db, BetMode.LIVE, stake=2.0, legs=((d1, "h", 3.0),))
    _settle(db, live, BetStatus.WON, 2.0, 100.0)
    _bet(
        db, BetMode.PAPER, stake=2.0, legs=((d1, "h", 3.0),), purchased=False
    )  # 未购：不进
    report = tf.after_tax_report(
        db, business_date_from="2026-10-17", business_date_to="2026-10-17"
    )
    paper = report.paper
    assert paper.bets_n == 4
    assert (paper.won_n, paper.lost_n, paper.void_n) == (2, 1, 1)
    assert paper.prize_gross == 12000.0
    assert paper.tax == 2400.0  # 同期并组越线，按全额 20%
    assert paper.stake == 4002.0
    assert paper.refund == 2.0
    assert paper.net_after_tax == 12000.0 - 2400.0 - 4002.0
    assert paper.groups_n == 1
    assert paper.rule_version == "jc-incidental-v1"
    assert paper.counterfactual_groups_n == 0
    live_face = report.live
    assert live_face.bets_n == 1
    assert live_face.prize_gross == 100.0
    assert live_face.net_after_tax == 98.0
    assert report.undated_excluded_n == 0
    assert report.to_dict()["paper"]["tax"] == 2400.0
    assert asdict(report.live)["bets_n"] == 1


def test_after_tax_report_zero_when_nothing_purchased(db) -> None:
    """没有已购票：纸面与真实都如实给全零。"""
    _bet(db, BetMode.PAPER, stake=2.0, purchased=False)
    report = tf.after_tax_report(
        db, business_date_from="2026-10-01", business_date_to="2026-10-31"
    )
    assert report.paper.bets_n == 0
    assert report.live.bets_n == 0
    assert report.paper.net_after_tax == 0.0
    assert report.live.net_after_tax == 0.0
    assert report.live.rule_version == "jc-incidental-v1"


def test_after_tax_report_counterfactual_and_undated(db) -> None:
    """2024-09-01 前的期次标反事实；期次无日期的注进不了窗、计数不静默丢。"""
    old = _fixture_with_code(db, 1, "2024-08-31")
    competition = fx_store.upsert_competition(db, "无码联赛", tier=Tier.TIER2)
    home = fx_store.upsert_team(db, "无码主队")
    away = fx_store.upsert_team(db, "无码客队")
    bare_fixture = fx_store.upsert_fixture(
        db, competition, "2026-08-31T12:00:00+00:00", home, away
    )
    dated = _bet(db, BetMode.PAPER, stake=2.0, legs=((old, "h", 3.0),))
    _settle(db, dated, BetStatus.WON, 2.0, 6.0)
    report = tf.after_tax_report(
        db, business_date_from="2024-08-01", business_date_to="2024-08-31"
    )
    assert report.paper.counterfactual_groups_n == 1
    assert report.paper.rule_version == "jc-incidental-v1"
    assert report.paper.net_after_tax == 4.0
    undated = _bet(db, BetMode.PAPER, stake=2.0, legs=((bare_fixture, "h", 3.0),))
    _settle(db, undated, BetStatus.WON, 2.0, 6.0)
    both = tf.after_tax_report(
        db, business_date_from="2024-08-01", business_date_to="2024-08-31"
    )
    assert both.undated_excluded_n == 1
    assert both.paper.bets_n == 1  # 无日期的注不进窗
    by_id = {row.bet_id: row for row in bt_store.settled_purchased_for_tax(db)}
    assert by_id[undated].period is None
    assert by_id[undated].taxed_bet().period_date is None
    assert by_id[dated].period == "2024-08-31"
    assert by_id[dated].period_date == date(2024, 8, 31)


def test_funnel_kickoff_fallback_admits_ids_without_silver_kickoff() -> None:
    """Silver 行缺开球的官方 ID：给出开球补位即入窗（经身份链接到完赛语料的口径）。"""
    con = _silver_db()
    try:
        kickoff = at(SAT, 14)  # 北京 22:00 开球
        _seed(
            con,
            "9001",
            None,
            ALL,
            published_ms=kickoff - 3_600_000,
            observed_ms=kickoff,
        )
        without = tf.build_ticket_funnel(con, from_ms=SAT_18, to_ms=SAT_23)
        assert without.excluded == {"kickoff_unknown": 1}
        with_fallback = tf.build_ticket_funnel(
            con, from_ms=SAT_18, to_ms=SAT_23, kickoffs={"9001": kickoff}
        )
    finally:
        con.close()
    assert with_fallback.excluded == {}
    assert _layer(with_fallback, "l1_corpus").all_markets == 1


def _forward_status(
    match_id: str, anchor_ms: int, *, parlay: bool = True, state: str = "on_sale"
) -> jc_menu.AnchorMenu:
    """前向原文证据形状的菜单（价格随意——叠加只取状态与开关）。"""
    ref = (9, anchor_ms - 60_000, "ab" * 32)
    return jc_menu.AnchorMenu(
        source="forward",
        anchor_ms=anchor_ms,
        match_id=match_id,
        fixture_id=None,
        kickoff_ms=None,
        business_date=None,
        markets={
            "had": jc_menu.MarketMenu(
                market_code="had",
                prices={"h": 1.9, "d": 3.1, "a": 4.2},
                goal_line=None,
                sale_state=state,
                single_eligible=False,
                parlay_eligible=parlay,
                last_seen_at=anchor_ms - 60_000,
                published_at=anchor_ms - 120_000,
                confirmations=1,
                confirmed_from=anchor_ms - 60_000,
                content_hashes=("ab" * 32,),
                gone_seen_at=None,
                stopped_seen_at=None,
                locally_visible=True,
                pool_status="Selling",
                parlay_confirmations=2,
                parlay_confirmation_refs=(ref,),
            )
        },
        parlay_formulas={"had": frozenset({"2x1", "8x1", "Single"})},
    )


def test_funnel_overlays_forward_status_via_resolver() -> None:
    """给了前向原文证据解析器：历史菜单叠上销售态与过关许可，unknown 变 saleable。

    quant-data-repair 票 03 第三批 C2：历史口径（源时钟）菜单在原文覆盖范围内
    带出状态；覆盖不到的 ID 保持未知（具名原因不变）。
    """
    con = _silver_db()
    _seed_one_sale_day(con)

    def status_of(match_id: str, anchor_ms: int) -> jc_menu.AnchorMenu | None:
        return _forward_status(match_id, anchor_ms) if match_id in ("A", "B") else None

    report = _build(con, status_of=status_of)
    tickets = report.tickets
    # A×B 两腿都有在售与过关许可证据、公式齐备 → 可售；其余对仍有一腿缺证据
    assert tickets.pairs_by_eligibility == {
        "known_unsaleable": 3,
        "saleable": 1,
        "unknown": 2,
    }
    assert tickets.faces["saleable"].bets_n == 9
    # 除 A×B 外的 5 对各有一腿（C 或 I）没有前向证据——三项未知都具名
    assert tickets.problem_counts["parlay_permission_unknown"] == 5
    assert tickets.problem_counts["sale_status_unknown"] == 5
    assert tickets.problem_counts["parlay_formula_unknown"] == 5
    # 名义锚上的状态证据覆盖面（按玩法）：只有 had 叠得上
    assert report.status_evidence["had"] == {
        "menus": 5,
        "sale_state_known": 2,
        "on_sale": 2,
        "parlay_known": 2,
        "parlay_allowed": 2,
    }
    assert report.status_evidence["hhad"]["sale_state_known"] == 0
    # 解析器看到的是各 ID 自己的锚（名义锚与决策拍各一次）
    con.close()


def test_funnel_without_resolver_keeps_status_unknown() -> None:
    """不给解析器（原文不可得）：状态与许可照旧未知，覆盖面计 0。"""
    con = _silver_db()
    _seed_one_sale_day(con)
    report = _build(con)
    assert report.tickets.pairs_by_eligibility.get("saleable", 0) == 0
    assert report.status_evidence["had"] == {
        "menus": 5,
        "sale_state_known": 0,
        "on_sale": 0,
        "parlay_known": 0,
        "parlay_allowed": 0,
    }
    con.close()


def test_funnel_overlay_marks_stopped_leg_known_unsaleable() -> None:
    """前向证据说该腿在锚时已停售 → 整票已知不可售（不是未知）。"""
    con = _silver_db()
    _seed_one_sale_day(con)

    def status_of(match_id: str, anchor_ms: int) -> jc_menu.AnchorMenu | None:
        if match_id == "A":
            return _forward_status(match_id, anchor_ms, parlay=False, state="stopped")
        return _forward_status(match_id, anchor_ms) if match_id == "B" else None

    report = _build(con, status_of=status_of)
    assert report.tickets.pairs_by_eligibility.get("saleable", 0) == 0
    # A×B、A×C、A×I 三对里 A 腿停售
    assert report.tickets.problem_counts["sale_stopped"] == 3
    con.close()


# ---- 全历史逐级减量与复审对账（quant-data-repair 票 03 第三批 C5）----


def _seed_all_history(con: duckdb.DuckDBPyConnection) -> None:
    """两个销售日年份：2026-10-17（_seed_one_sale_day）与 2023-05-06（X、Y）。

    另加一个非严格身份的 J（2026 销售日，五玩法全格）。
    """
    _seed_one_sale_day(con)
    for name, kickoff in (("X", at(MAY, 12)), ("Y", at(MAY, 14))):
        _seed(
            con,
            name,
            kickoff,
            ALL,
            published_ms=at(MAY, 9),
            observed_ms=at(MAY, 10),
        )
    _seed(
        con,
        "J",
        at(SAT, 13),
        ALL,
        published_ms=at(SAT, 9),
        observed_ms=at(SAT, 10),
    )
    # K：五玩法全格，但 Silver 行没有开球——我方进不了名义锚各层
    _seed(
        con,
        "K",
        None,
        ALL,
        published_ms=at(MAY, 9),
        observed_ms=at(MAY, 10),
    )


def _review_stops() -> dict[str, int]:
    """复审规则母体：严格身份且有开球的官方 ID → 名义停售锚（J 不是严格身份）。"""
    stops: dict[str, int] = {}
    for name, kickoff in (
        ("A", at(SAT, 12)),
        ("B", at(SAT, 14, 30)),
        ("C", at(SAT, 17)),
        ("D", at(SAT, 11, 20)),
        ("H", at(SUN, 12)),
        ("I", at(SAT, 13)),
        ("X", at(MAY, 12)),
        ("Y", at(MAY, 14)),
        ("K", at(MAY, 16)),  # 复审口径有开球（我方没有）
    ):
        stops[name] = tf.replay_clock.sale_stop_ms(kickoff)
    return stops


def test_all_history_funnel_layers_reconciliation_and_ledger() -> None:
    """全历史：按销售日年份分批逐层减量；与复审规则集对账并给逐 ID 台账。"""
    con = _silver_db()
    _seed_all_history(con)
    report = tf.all_history_funnel(
        con, review_stops=_review_stops(), strict_ids=set(_review_stops())
    )
    assert report.batches == ("2023", "2026")
    assert report.excluded == {"kickoff_unknown": 2}  # G、K
    names = [layer.name for layer in report.layers]
    assert names == [
        "corpus",
        "official_sold",
        "priced_at_nominal_stop",
        "grid_complete",
        "status_known",
        "parlay_known",
    ]
    corpus, sold, priced, grid, status, parlay = report.layers
    assert corpus.by_market == {"had": 12, "hhad": 7, "ttg": 8, "crs": 7, "hafu": 7}
    assert corpus.all_markets == 7  # A B C J K X Y（K 无开球，后面各层出局）
    # 官方销售=有 HAD 行（E 只有 ttg，出局；无开球的 G 仍算进前两层）
    assert sold.by_market == {"had": 12, "hhad": 7, "ttg": 7, "crs": 7, "hafu": 7}
    assert sold.drop_from_parent == {
        "had": 0,
        "hhad": 0,
        "ttg": 1,
        "crs": 0,
        "hafu": 0,
        "all": 0,
    }
    # 名义锚前有价：F 的 HAD 晚于锚
    assert priced.by_market == {"had": 9, "hhad": 6, "ttg": 6, "crs": 6, "hafu": 6}
    # 网格完整：I 缺一角
    assert grid.by_market == {"had": 8, "hhad": 6, "ttg": 6, "crs": 6, "hafu": 6}
    assert grid.all_markets == 6
    # 没给前向证据解析器：状态与过关许可全是未知（具名未知，不猜）
    assert status.by_market == dict.fromkeys(ALL, 0)
    assert parlay.all_markets == 0
    assert status.drop_from_parent["had"] == 8
    # 对账：复审规则集不含非严格身份的 J
    review = report.review
    # 复审规则集 6（A B C X Y K）；我方五格 6（多 J、少 K——K 无开球进不了锚前各层）
    assert (review.review_population_n, review.review_five_surface_n) == (9, 6)
    assert (review.ours_five_surface_n, review.both_n) == (6, 5)
    assert (review.only_ours, review.only_review) == (("J",), ("K",))
    assert review.reasons == {"kickoff_unknown": 1, "not_strict_identity": 1}
    # 逐 ID 台账：每层成员资格一目了然
    ledger = {row["match_id"]: row for row in report.ledger_lines()}
    assert set(ledger) == set("ABCDEFGHIJKXY")
    assert ledger["J"]["five_surface"] is True
    assert ledger["J"]["in_review_set"] is False
    assert ledger["I"]["grid_complete"] == {"had": False}
    assert ledger["G"]["anchor_ms"] is None
    assert ledger["K"]["diff_reason"] == "kickoff_unknown"
    assert ledger["K"]["in_review_set"] is True
    assert ledger["K"]["review_anchor_ms"] == _review_stops()["K"]
    assert ledger["A"]["status_known"] == {}
    # 组票层（全历史、无前向证据）：含 I 的 4 对已知不可售，其余 7 对未知
    # （三个销售日：2026-10-17、2026-10-18 只有 H 一场、2023-05-06）
    assert report.tickets.sale_days_n == 3
    assert report.tickets.pairs_by_eligibility == {"known_unsaleable": 4, "unknown": 7}
    con.close()


def test_all_history_funnel_with_forward_status() -> None:
    """给了前向证据解析器：覆盖到的 ID 状态/过关已知，同锚整票出现可售。"""
    con = _silver_db()
    _seed_all_history(con)
    covered = {"A", "B", "J", "X", "Y"}

    def status_of(match_id: str, anchor_ms: int) -> jc_menu.AnchorMenu | None:
        return _forward_status(match_id, anchor_ms) if match_id in covered else None

    stops = _review_stops()
    report = tf.all_history_funnel(
        con, review_stops=stops, strict_ids=set(stops), status_of=status_of
    )
    _corpus, _sold, _priced, _grid, status, parlay = report.layers
    assert status.by_market == {"had": 5, "hhad": 0, "ttg": 0, "crs": 0, "hafu": 0}
    assert parlay.by_market == {"had": 5, "hhad": 0, "ttg": 0, "crs": 0, "hafu": 0}
    assert report.status_evidence["had"] == {
        "menus": 9,
        "sale_state_known": 5,
        "on_sale": 5,
        "parlay_known": 5,
        "parlay_allowed": 5,
    }
    # 可售对：A×B、A×J、B×J（2026 销售日）+ X×Y（2023 销售日）；
    # C 没有前向证据，与它组成的三对仍未知
    assert report.tickets.pairs_by_eligibility["saleable"] == 4
    assert report.tickets.pairs_by_eligibility["unknown"] == 3
    assert report.tickets.faces["saleable"].bets_n == 36
    ledger = {row["match_id"]: row for row in report.ledger_lines()}
    assert ledger["A"]["status_known"] == {"had": True}
    assert ledger["A"]["parlay_known"] == {"had": True}
    assert sorted(ledger["A"]["saleable_with"]) == ["B", "J"]
    con.close()


def test_all_history_funnel_empty() -> None:
    """空表：各层 0、无批次、台账为空。"""
    con = _silver_db()
    report = tf.all_history_funnel(con)
    assert report.batches == ()
    assert [layer.all_markets for layer in report.layers] == [0] * 6
    assert report.review.review_five_surface_n == 0
    assert list(report.ledger_lines()) == []
    assert report.tickets.pairs_n == 0
    con.close()


def test_day_catalog_kickoff_read_port() -> None:
    """复审母体开球读口：日页目录的北京墙钟开球 → epoch 毫秒；无开球/无行不入。"""
    from goalx_backend.data.ingest import coverage_reads

    con = duckdb.connect()
    con.execute("CREATE TABLE day_catalog (sid VARCHAR, kickoff TIMESTAMP)")
    con.execute(
        "INSERT INTO day_catalog VALUES ('s1', TIMESTAMP '2026-10-17 22:00:00'),"
        " ('s2', NULL)"
    )
    kickoffs = coverage_reads.day_catalog_kickoff_ms_by_sid(con, ["s1", "s2", "s3"])
    assert list(kickoffs) == ["s1"]
    assert kickoffs["s1"] == at(SAT, 14)  # 北京 22:00 = UTC 14:00
    assert coverage_reads.day_catalog_kickoff_ms_by_sid(con, []) == {}
    con.close()


def test_cli_all_history_flag() -> None:
    """ticket-funnel --all-history：窗口参数可省；非全历史仍要窗口。"""
    from goalx_backend import cli

    parser = cli.build_parser()
    args = parser.parse_args(["ticket-funnel", "--all-history", "--out", "x.json"])
    assert args.all_history is True
    assert (args.from_day, args.to_day) == (None, None)
    window = parser.parse_args(
        [
            "ticket-funnel",
            "--from-day",
            "2026-11-01",
            "--to-day",
            "2026-11-30",
            "--out",
            "x",
        ]
    )
    assert window.all_history is False
