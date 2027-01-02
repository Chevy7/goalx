"""
/bets/summary 全量聚合面（iterate 票 10）：复盘页经济账的服务端单源。

根因=「一端点两职责」：列表要有界（渲染事实），聚合要全量（经济账事实）。
本面只承担后者——totalPnl/命中率/累计序列（按日桶）永远全量口径，不受
列表有界 100 截断；history 五指标与 overview 快照卡各取所需。

结算口径 = 历史页 canon「已锁定且已结算」（purchased 且 settled_at 非空）：
未锁定的死建议（结算批照跑）不进经济账。日桶 = 北京业务日
（beijing_business_date 全仓唯一出处；account.py 的 UTC substr 是其自家
shortcut，不在此复用）。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime

from goalx_backend.betting import store as bt_store
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.fixtures import beijing_business_date
from goalx_backend.models import BetMode


@dataclass(frozen=True)
class SummaryFilters:
    """复盘聚合与分页列表共享的多维切片条件（WC-06 / Ex-A6）。"""

    mode: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    competition: str | None = None
    market_code: str | None = None
    strategy_version: str | None = None
    slip_form: str | None = None
    status: str | None = None


@dataclass(frozen=True)
class SummaryFilterChoices:
    """全量已结注的可选过滤维元数据（不随当前子切片收缩，防下拉框锁死）。"""

    competitions: list[str] = field(default_factory=list)
    markets: list[str] = field(default_factory=list)
    strategy_versions: list[str] = field(default_factory=list)
    has_unversioned_strategy: bool = False


ClvCandidate = tuple[int, bt_store.DecisionKey, list[tuple[int, str, float]]]


@dataclass(frozen=True)
class DayBucket:
    """一个北京业务日的已结算聚合（客户端按日求和可复原任意时间范围口径）。"""

    date: str
    settled_n: int
    won_n: int
    decided_n: int
    pnl: float
    sum_ev_consensus: float
    n_ev_consensus: int
    sum_ev_model: float
    n_ev_model: int


@dataclass(frozen=True)
class ModeSummary:
    """一个模式（paper/live）的全量聚合行（总量=日桶归约，单一记账源）。"""

    mode: str
    bets_n: int
    open_n: int
    settled_n: int
    won_n: int
    decided_n: int
    total_pnl: float
    stake_settled: float
    sum_ev_consensus: float
    n_ev_consensus: int
    sum_ev_model: float
    n_ev_model: int
    days: list[DayBucket] = field(default_factory=list)
    roi_stake_weighted: float | None = None
    max_drawdown: float = 0.0


@dataclass
class _DayAcc:
    """日桶累计器（可变）；ModeSummary 的全部日桶口径字段由此归约。"""

    settled_n: int = 0
    won_n: int = 0
    decided_n: int = 0
    pnl: float = 0.0
    sum_ev_consensus: float = 0.0
    n_ev_consensus: int = 0
    sum_ev_model: float = 0.0
    n_ev_model: int = 0

    def add(self, row: sqlite3.Row) -> None:
        """一行已结算注入桶（won/decided 命中率口径与历史页一致：void 不入分母）。"""
        status = str(row["status"])
        self.settled_n += 1
        if status == "won":
            self.won_n += 1
        if status != "void":
            self.decided_n += 1
        self.pnl += float(row["profit"] or 0.0)
        if row["snap_ev_consensus"] is not None:
            self.sum_ev_consensus += float(row["snap_ev_consensus"])
            self.n_ev_consensus += 1
        if row["snap_ev_model"] is not None:
            self.sum_ev_model += float(row["snap_ev_model"])
            self.n_ev_model += 1


@dataclass
class _ModeAcc:
    """模式级累计器：bets_n/open_n/stake 全量记，结算行只进日桶（单源）。"""

    mode: str
    bets_n: int = 0
    open_n: int = 0
    stake_settled: float = 0.0
    decided_stake: float = 0.0
    days: dict[str, _DayAcc] = field(default_factory=dict)


def _r2(value: float) -> float:
    """
    分位舍入 + 负零归零。

    correctness：0.3-0.1-0.2 型浮点残差 round 出 -0.0，晨检 f"{:+.2f}"
    与 API 面都不该渗出 -0.00/-0.0。
    """
    rounded = round(value, 2)
    return rounded + 0.0  # -0.0 + 0.0 == 0.0


def _buckets_max_drawdown(buckets: list[DayBucket]) -> float:
    """按日桶累计盈亏序列计算峰值至谷底最大回撤（绝对额，>= 0）。"""
    running = 0.0
    peak = 0.0
    max_dd = 0.0
    for bucket in buckets:
        running += bucket.pnl
        peak = max(peak, running)
        max_dd = max(max_dd, peak - running)
    return _r2(max_dd)


def _load_leg_meta(
    conn: sqlite3.Connection,
    bet_ids: list[int] | None = None,
) -> tuple[
    dict[int, list[sqlite3.Row]],
    dict[int, fx_store.FixtureBrief],
]:
    if bet_ids is not None and not bet_ids:
        return {}, {}
    leg_rows: list[sqlite3.Row] = []
    if bet_ids is None:
        leg_rows = conn.execute(
            """
            SELECT bet_id, fixture_id, market_code, selection_code,
                   locked_odds, actual_odds
            FROM bet_legs
            ORDER BY bet_id, id
            """
        ).fetchall()
    else:
        for start in range(0, len(bet_ids), 500):
            chunk = bet_ids[start : start + 500]
            marks = ",".join("?" for _ in chunk)
            leg_rows.extend(
                conn.execute(
                    f"""
                    SELECT bet_id, fixture_id, market_code, selection_code,
                           locked_odds, actual_odds
                    FROM bet_legs
                    WHERE bet_id IN ({marks})
                    ORDER BY bet_id, id
                    """,  # noqa: S608
                    chunk,
                ).fetchall()
            )
    legs_by_bet: dict[int, list[sqlite3.Row]] = {}
    fids: set[int] = set()
    for leg in leg_rows:
        legs_by_bet.setdefault(int(leg["bet_id"]), []).append(leg)
        fids.add(int(leg["fixture_id"]))
    return legs_by_bet, fx_store.fixture_briefs_by_ids(conn, fids)


def _matches_strategy_filter(row: sqlite3.Row, strategy_filter: str | None) -> bool:
    if not strategy_filter or strategy_filter == "all":
        return True
    sv = row["strategy_version"]
    if strategy_filter in ("__null__", "manual"):
        return sv is None
    return str(sv or "") == strategy_filter


def _matches_leg_filter(
    bet_legs: list[sqlite3.Row],
    briefs: dict[int, fx_store.FixtureBrief],
    filters: SummaryFilters,
) -> bool:
    if filters.slip_form and filters.slip_form != "all":
        is_single = len(bet_legs) == 1
        if (filters.slip_form == "single") != is_single:
            return False
    if filters.market_code and filters.market_code != "all":
        if filters.market_code == "parlay":
            if len(bet_legs) <= 1:
                return False
        elif not any(
            str(leg["market_code"]) == filters.market_code for leg in bet_legs
        ):
            return False
    if filters.competition and filters.competition != "all":
        comps = {
            briefs[int(leg["fixture_id"])].competition
            for leg in bet_legs
            if int(leg["fixture_id"]) in briefs
            and briefs[int(leg["fixture_id"])].competition
        }
        if filters.competition not in comps:
            return False
    return True


def _matches_settled_filter(
    row: sqlite3.Row,
    day: str,
    bet_legs: list[sqlite3.Row],
    briefs: dict[int, fx_store.FixtureBrief],
    filters: SummaryFilters,
) -> bool:
    mode_ok = not filters.mode or str(row["mode"]) == filters.mode
    date_ok = (not filters.start_date or day >= filters.start_date) and (
        not filters.end_date or day <= filters.end_date
    )
    status_ok = (
        not filters.status
        or filters.status == "all"
        or str(row["status"]) == filters.status
    )
    if not (mode_ok and date_ok and status_ok):
        return False
    if not _matches_strategy_filter(row, filters.strategy_version):
        return False
    return _matches_leg_filter(bet_legs, briefs, filters)


def _append_clv_candidate(
    clv_candidates: dict[str, list[ClvCandidate]],
    mode_str: str,
    bet_id: int,
    placed_at: str | None,
    bet_legs: list[sqlite3.Row],
) -> None:
    if not bet_legs:
        return
    leg_summaries = tuple(
        bt_store.LegSummary(
            fixture_id=int(leg["fixture_id"]),
            market_code=str(leg["market_code"]),
            selection_code=str(leg["selection_code"]),
            locked_odds=float(
                leg["actual_odds"]
                if leg["actual_odds"] is not None
                else leg["locked_odds"]
            ),
        )
        for leg in bet_legs
    )
    dec_key = bt_store.decision_key(mode_str, leg_summaries, placed_at)
    clv_legs = [(ls.fixture_id, ls.market_code, ls.locked_odds) for ls in leg_summaries]
    clv_candidates[mode_str].append((bet_id, dec_key, clv_legs))


def _collect_filter_choices_for_bet(
    row: sqlite3.Row,
    bet_legs: list[sqlite3.Row],
    briefs: dict[int, fx_store.FixtureBrief],
    competitions_seen: set[str],
    markets_seen: set[str],
    strategies_seen: set[str],
) -> bool:
    for leg in bet_legs:
        markets_seen.add(str(leg["market_code"]))
        brief = briefs.get(int(leg["fixture_id"]))
        if brief is not None and brief.competition:
            competitions_seen.add(brief.competition)
    if row["strategy_version"] is None:
        return True
    strategies_seen.add(str(row["strategy_version"]))
    return False


def bets_summary_filtered(
    conn: sqlite3.Connection,
    filters: SummaryFilters | None = None,
) -> tuple[list[ModeSummary], SummaryFilterChoices, dict[str, list[ClvCandidate]]]:
    """两模式全量/多维切片聚合 + 可选维枚举 + DecisionKey 去重 CLV 候选集。"""
    active = filters or SummaryFilters()
    accs = {mode.value: _ModeAcc(mode=mode.value) for mode in BetMode}
    clv_candidates: dict[str, list[ClvCandidate]] = {mode.value: [] for mode in BetMode}
    legs_by_bet, briefs = _load_leg_meta(conn)

    competitions_seen: set[str] = set()
    markets_seen: set[str] = set()
    strategies_seen: set[str] = set()
    has_unversioned = False

    rows = conn.execute(
        """
        SELECT id, mode, purchased, decision_stage, status, settled_at, placed_at,
               ROUND(profit_cents / 100.0, 2) AS profit,
               ROUND(stake_cents / 100.0, 2) AS stake,
               ROUND(actual_stake_cents / 100.0, 2) AS actual_stake,
               strategy_version, cancelled_at,
               snap_ev_consensus, snap_ev_model
        FROM bets
        WHERE cancelled_at IS NULL
        """
    ).fetchall()
    for row in rows:
        mode_str = str(row["mode"])
        acc = accs.get(mode_str)
        if acc is None:
            continue
        if not active.mode or active.mode == mode_str:
            acc.bets_n += 1
            if row["status"] == "open":
                acc.open_n += 1
        committed = bool(row["purchased"]) or str(row["decision_stage"]) in (
            "locked_paper",
            "purchased_live",
        )
        if not (committed and row["settled_at"]):
            continue
        bet_id = int(row["id"])
        bet_legs = legs_by_bet.get(bet_id, [])
        if _collect_filter_choices_for_bet(
            row,
            bet_legs,
            briefs,
            competitions_seen,
            markets_seen,
            strategies_seen,
        ):
            has_unversioned = True

        day = beijing_business_date(datetime.fromisoformat(str(row["settled_at"])))
        if not _matches_settled_filter(row, day, bet_legs, briefs, active):
            continue

        eff_stake = float(
            row["actual_stake"] if row["actual_stake"] is not None else row["stake"]
        )
        acc.stake_settled += eff_stake
        if str(row["status"]) != "void":
            acc.decided_stake += eff_stake
        acc.days.setdefault(day, _DayAcc()).add(row)
        _append_clv_candidate(
            clv_candidates,
            mode_str,
            bet_id,
            str(row["placed_at"]) if row["placed_at"] is not None else None,
            bet_legs,
        )

    faces: list[ModeSummary] = []
    for mode in BetMode:
        acc = accs[mode.value]
        buckets = [
            DayBucket(
                date=day,
                settled_n=bucket.settled_n,
                won_n=bucket.won_n,
                decided_n=bucket.decided_n,
                pnl=_r2(bucket.pnl),
                sum_ev_consensus=round(bucket.sum_ev_consensus, 6),
                n_ev_consensus=bucket.n_ev_consensus,
                sum_ev_model=round(bucket.sum_ev_model, 6),
                n_ev_model=bucket.n_ev_model,
            )
            for day, bucket in sorted(acc.days.items())
        ]
        total_pnl = _r2(sum(b.pnl for b in buckets))
        roi = round(total_pnl / acc.decided_stake, 6) if acc.decided_stake > 0 else None
        faces.append(
            ModeSummary(
                mode=acc.mode,
                bets_n=acc.bets_n,
                open_n=acc.open_n,
                settled_n=sum(b.settled_n for b in buckets),
                won_n=sum(b.won_n for b in buckets),
                decided_n=sum(b.decided_n for b in buckets),
                total_pnl=total_pnl,
                stake_settled=round(acc.stake_settled, 2),
                sum_ev_consensus=round(sum(b.sum_ev_consensus for b in buckets), 6),
                n_ev_consensus=sum(b.n_ev_consensus for b in buckets),
                sum_ev_model=round(sum(b.sum_ev_model for b in buckets), 6),
                n_ev_model=sum(b.n_ev_model for b in buckets),
                days=buckets,
                roi_stake_weighted=roi,
                max_drawdown=_buckets_max_drawdown(buckets),
            )
        )
    choices = SummaryFilterChoices(
        competitions=sorted(competitions_seen),
        markets=sorted(markets_seen),
        strategy_versions=sorted(strategies_seen),
        has_unversioned_strategy=has_unversioned,
    )
    return faces, choices, clv_candidates


def bets_summary(conn: sqlite3.Connection) -> list[ModeSummary]:
    """两模式全量聚合（[paper, live] 恒定序；SQL 归 betting 域，ADR-0008）。"""
    faces, _, _ = bets_summary_filtered(conn, None)
    return faces


def query_settled_history_page(
    conn: sqlite3.Connection,
    filters: SummaryFilters | None = None,
    *,
    limit: int = 50,
    offset: int = 0,
) -> tuple[int, list[sqlite3.Row]]:
    """与 bets_summary_filtered 完全同源口径的分页历史明细查询（WC-06 / Ex-A6）。"""
    active = filters or SummaryFilters()
    candidates = conn.execute(
        """
        SELECT id, mode, purchased, decision_stage, status, settled_at,
               strategy_version
        FROM bets
        WHERE cancelled_at IS NULL
          AND settled_at IS NOT NULL
          AND (
              purchased = 1
              OR decision_stage IN ('locked_paper', 'purchased_live')
          )
        ORDER BY settled_at DESC, id DESC
        """
    ).fetchall()
    legs_by_bet, briefs = _load_leg_meta(conn, [int(r["id"]) for r in candidates])
    matched_ids: list[int] = []
    for row in candidates:
        bet_id = int(row["id"])
        day = beijing_business_date(datetime.fromisoformat(str(row["settled_at"])))
        if _matches_settled_filter(
            row, day, legs_by_bet.get(bet_id, []), briefs, active
        ):
            matched_ids.append(bet_id)
    total = len(matched_ids)
    page_ids = matched_ids[offset : offset + limit]
    if not page_ids:
        return total, []
    marks = ",".join("?" for _ in page_ids)
    rows = conn.execute(
        f"""
        SELECT b.id, b.slip_id, b.mode, b.market_kind, b.purchased,
               b.decision_stage,
               ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.actual_stake_cents / 100.0, 2) AS actual_stake,
               b.strategy_version,
               b.price_source, b.edge_source, b.clv, b.client_request_id,
               b.placed_at, b.created_at, b.status,
               ROUND(b.payout_cents / 100.0, 2) AS payout,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.settled_at, b.cancelled_at, b.cancel_reason,
               b.snap_prob_consensus, b.snap_prob_model,
               b.snap_ev_consensus, b.snap_ev_model,
               s.created_at AS locked_at,
               (SELECT COUNT(*) FROM bet_legs l WHERE l.bet_id = b.id) AS leg_count,
               (SELECT json_group_array(json_object(
                   'fixture_id', l.fixture_id,
                   'market_code', l.market_code,
                   'selection_code', l.selection_code,
                   'locked_odds', l.locked_odds,
                   'actual_odds', l.actual_odds,
                   'snapshot_id', l.snapshot_id,
                   'valuation_id', json_extract(l.meta, '$.valuation_id'),
                   'valuation_receipt', json_extract(l.meta, '$.valuation_receipt'),
                   'calibration_cell_key',
                   json_extract(l.meta, '$.calibration_cell_key'),
                   'goal_line', json_extract(l.meta, '$.goal_line')
               )) FROM bet_legs l WHERE l.bet_id = b.id) AS legs
        FROM bets b
        LEFT JOIN bet_slips s ON s.id = b.slip_id
        WHERE b.id IN ({marks})
        """,  # noqa: S608
        page_ids,
    ).fetchall()
    by_id = {int(row["id"]): row for row in rows}
    return total, [by_id[bid] for bid in page_ids if bid in by_id]
