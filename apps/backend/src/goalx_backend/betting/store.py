"""投注域仓储：Bet/BetLeg/BetSlip/Combination、结算落库与 Bankroll 事件。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations, product
from typing import Any

from goalx_backend.betting.snapshot import EMPTY_SNAPSHOT, BetEvSnapshot
from goalx_backend.betting.tax import JC_GAME, TaxedBet
from goalx_backend.betting.tax_cliff import OpenLiveTaxBet, TaxLegRef
from goalx_backend.data import fixtures as fx
from goalx_backend.data.pool import pool_matches_for_period
from goalx_backend.db import atomic, table_exists, utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.markets import BASE_TICKET_YUAN, GOALS4_CODES, POOL_HAD_CODES
from goalx_backend.models import (
    BetMode,
    DecisionStage,
    LegInput,
    MarketKind,
    SettlementInput,
)
from goalx_backend.money import (
    cents_to_yuan,
    cents_to_yuan_or_none,
    yuan_to_cents,
    yuan_to_cents_or_none,
)
from goalx_backend.settlement import base_ticket_win_payout

# 复式组合物化上限（票 07④ 人裁决②：10 万量级；14 场×3 向=478 万曾可
# 整展开）。超限拒绝发生在任何写入之前。
MAX_MATERIALIZED_COMBINATIONS = 100_000

# 任9 固定腿数（票 01 口径单源：子集展开与玩法校验共用；决策侧
# pool_strategy 同引用）。
PICK9_LEGS = 9
# goals4 固定场次数（票 10：四场进球，每场主/客档各成一选）。
GOALS4_MATCHES = 4
# ttt14 固定场次数（票 08：14 场完备才可创建；预览允许未选完整）。
TTT14_LEGS = 14
# 任9 最多可设胆码数（8 胆 + 至少 1 拖；9 胆退化为无拖固定 9 场，显式拒收）。
MAX_PICK9_BANKERS = 8


class CombinationLimitExceeded(GoalxError, ValueError):
    """复式组合数超上限（票 07④）：API 层据此精确映射 422。"""

    default_error_code = "COMBINATION_LIMIT_EXCEEDED"
    default_http_status = 422


class BetCancelConflictError(GoalxError, ValueError):
    """注单已锁定、已购、已结算或已作废，禁止作废（HTTP 409，WC-05 / Ex-A5）。"""

    default_error_code = "BET_CANCEL_CONFLICT"
    default_http_status = 409


class InsufficientBankrollError(GoalxError, ValueError):
    """出金金额超出当前可用真金余额（HTTP 422，WC-07 / Ex-A6）。"""

    default_error_code = "INSUFFICIENT_BANKROLL"
    default_http_status = 422


@dataclass(frozen=True)
class LegSummary:
    """已结注的一腿投影（决策身份与报表用）。"""

    fixture_id: int
    market_code: str
    selection_code: str
    locked_odds: float


DecisionKey = tuple[str, tuple[tuple[int, str, str, float], ...], str | None]


@dataclass(frozen=True)
class SettledBet:
    """一注已结算已购注的领域视图（腿内联，票 34 验证分母的读取口径）。"""

    bet_id: int
    mode: str
    status: str
    market_kind: str
    placed_at: str | None
    settled_at: str | None
    created_at: str | None
    stake: float
    profit: float | None
    legs: tuple[LegSummary, ...]

    @property
    def decision_key(self) -> DecisionKey:
        """该注的决策身份（全仓唯一公式；CLV 与验证看板共用，票 34）。"""
        return decision_key(self.mode, self.legs, self.placed_at)


def decision_key(
    mode: str, legs: tuple[LegSummary, ...], placed_at: str | None
) -> DecisionKey:
    """
    冻结的决策身份：mode + 选项组合与锁定赔率 + 锁定时点（不含金额）。

    同身份的重试/拆分金额注在验证分母里只计一次（重试是同一决策）。
    """
    combo = tuple(
        sorted(
            (leg.fixture_id, leg.market_code, leg.selection_code, leg.locked_odds)
            for leg in legs
        )
    )
    return (mode, combo, placed_at)


def paper_has_actual_terms(bet: sqlite3.Row) -> bool:
    """
    Paper 行是否携带实际条款（票 01：修复前异常旧行判据）。

    actuals 写入已对 paper 关闭（record_purchase 领域拒绝），存量携带者=
    异常旧行：结算/正式分母按绑定价忽略 actuals。审计（ledger_audit）、
    更正通道（settle）与复盘资格（bet_review）共用本判据，行须为
    list_bets/get_bet 口径（含 actual_stake 列与带 actual_odds 的 legs JSON）；
    旧库缺列/缺键按无 actuals（.get 回退）。
    """
    row_dict = dict(bet)
    return str(bet["mode"]) == "paper" and (
        row_dict.get("actual_stake") is not None
        or row_dict.get("actual_stake_cents") is not None
        or any(leg.get("actual_odds") is not None for leg in json.loads(bet["legs"]))
    )


def settled_purchased_bets(conn: sqlite3.Connection) -> list[SettledBet]:
    """
    全部已结算已购注（腿内联，按 settled_at,id 稳定排序）。

    正式纸面成绩面闸门（boundary-hardening 票 04 范围④）：manual_research
    纸面注排除（验证/CLV 共用本分母）；历史 NULL 不回溯排除（裁决③）。
    live 注不受影响。票 01：paper 行携带 actual 条款（修复前异常旧行）
    一并排除——正式成绩价链只认服务器绑定价，异常行见 audit-ledger。
    """
    rows = conn.execute(
        """
        SELECT b.id AS bet_id, b.mode, b.status, b.market_kind, b.placed_at,
               b.settled_at, b.created_at,
               COALESCE(b.actual_stake_cents, b.stake_cents) AS stake_cents,
               b.profit_cents,
               l.fixture_id, l.market_code AS leg_market, l.selection_code,
               COALESCE(l.actual_odds, l.locked_odds) AS locked_odds
        FROM bets b
        JOIN bet_legs l ON l.bet_id = b.id
        WHERE b.status IN ('won', 'lost', 'void')
          AND (
              b.purchased = 1
              OR b.decision_stage IN ('locked_paper', 'purchased_live')
          )
          AND NOT (b.mode = 'paper' AND b.price_source IS 'manual_research')
          AND NOT (b.mode = 'paper' AND (
                b.actual_stake_cents IS NOT NULL
                OR EXISTS (SELECT 1 FROM bet_legs la
                           WHERE la.bet_id = b.id AND la.actual_odds IS NOT NULL)))
        ORDER BY b.settled_at, b.id, l.id
        """
    ).fetchall()
    by_bet: dict[int, dict[str, Any]] = {}
    for row in rows:
        entry = by_bet.setdefault(int(row["bet_id"]), {"row": row, "legs": []})
        entry["legs"].append(
            LegSummary(
                fixture_id=int(row["fixture_id"]),
                market_code=str(row["leg_market"]),
                selection_code=str(row["selection_code"]),
                locked_odds=float(row["locked_odds"]),
            )
        )
    bets = [
        SettledBet(
            bet_id=int(entry["row"]["bet_id"]),
            mode=str(entry["row"]["mode"]),
            status=str(entry["row"]["status"]),
            market_kind=str(entry["row"]["market_kind"]),
            placed_at=(
                str(entry["row"]["placed_at"])
                if entry["row"]["placed_at"] is not None
                else None
            ),
            settled_at=(
                str(entry["row"]["settled_at"])
                if entry["row"]["settled_at"] is not None
                else None
            ),
            created_at=(
                str(entry["row"]["created_at"])
                if entry["row"]["created_at"] is not None
                else None
            ),
            stake=cents_to_yuan(int(entry["row"]["stake_cents"])),
            profit=cents_to_yuan_or_none(
                int(entry["row"]["profit_cents"])
                if entry["row"]["profit_cents"] is not None
                else None
            ),
            legs=tuple(entry["legs"]),
        )
        for entry in by_bet.values()
    ]
    return sorted(bets, key=lambda b: (b.settled_at or "", b.bet_id))


@dataclass(frozen=True)
class SettledForTax:
    """已结算已购固定赔率注的计税投影（税后报告读口）。"""

    bet_id: int
    mode: str
    status: str
    stake: float
    #: won 的奖金（含本金）；lost/void=0
    prize: float
    #: void 的退款（=本金）
    refund: float
    #: 计税组游戏键：恒 ``jc``（竞彩固定赔率单关/串关）
    game: str
    #: 竞彩期次=票内最晚比赛编号日期；缺=None（自成一组，不与他注合并）
    period: str | None
    #: 规则生效日判定用=期次日期；缺=None
    period_date: date | None

    def taxed_bet(self) -> TaxedBet:
        """喂 tax.after_tax_totals 的计税投影。"""
        return TaxedBet(
            game=self.game,
            period=self.period,
            status=self.status,
            stake=self.stake,
            prize=self.prize,
            period_date=self.period_date,
        )


def _fixed_tax_period(
    fixtures: Iterable[int], jc_dates: dict[int, str]
) -> tuple[str | None, date | None]:
    """竞彩期次=票内最晚比赛编号日期（同 account._after_tax 归集口径）。"""
    dates = [jc_dates[fid] for fid in fixtures if fid in jc_dates]
    if not dates:
        return None, None
    latest = max(dates)
    return latest, date.fromisoformat(latest)


def settled_purchased_for_tax(conn: sqlite3.Connection) -> list[SettledForTax]:
    """
    已结算已购**固定赔率**注的计税投影（纸面与真实一并返回，按 ``mode`` 分）。

    分母同 :func:`settled_purchased_bets`（purchased=1、已结算、排除
    manual_research 纸面与携带 actual 条款的异常旧行）——该读口 INNER JOIN
    bet_legs，**池票（bet_slips/combinations）不在其中**，池面税后账须另接。
    计税组口径同 ``account._after_tax``：竞彩期次=票内最晚比赛编号日期；
    腿上没有竞彩编号的注期次未知，保守自成一计税组（period=None）。
    """
    bets = settled_purchased_bets(conn)
    if not bets:
        return []
    ids = [bet.bet_id for bet in bets]
    marks = ",".join("?" * len(ids))
    rows = {
        int(row["id"]): row
        for row in conn.execute(
            f"SELECT id, payout_cents FROM bets WHERE id IN ({marks})",  # noqa: S608 占位符拼接
            ids,
        )
    }
    jc_dates = fx.jingcai_business_dates(
        conn,
        sorted({leg.fixture_id for bet in bets for leg in bet.legs}),
    )
    out: list[SettledForTax] = []
    for bet in bets:
        won, void = bet.status == "won", bet.status == "void"
        period, period_date = _fixed_tax_period(
            (leg.fixture_id for leg in bet.legs), jc_dates
        )
        out.append(
            SettledForTax(
                bet_id=bet.bet_id,
                mode=bet.mode,
                status=bet.status,
                stake=bet.stake,
                prize=cents_to_yuan(int(rows[bet.bet_id]["payout_cents"] or 0))
                if won
                else 0.0,
                refund=bet.stake if void else 0.0,
                game=JC_GAME,
                period=period,
                period_date=period_date,
            )
        )
    return out


def open_live_fixed_bets_for_tax(conn: sqlite3.Connection) -> list[OpenLiveTaxBet]:
    """
    Aggregate open live fixed-odds bets by Jingcai tax group (MD-02 / Ex-1).

    Tax group = max(match_code.business_date) across legs (falling back to
    Beijing kickoff calendar date only when a leg lacks a Jingcai MatchCode).
    Gross prize uses official ¥2 base-ticket rounding via ``base_ticket_win_payout``.
    Paper, settled, and void/aborted bets are excluded.
    """
    rows = conn.execute(
        """
        SELECT b.id AS bet_id,
               ROUND(COALESCE(b.actual_stake_cents, b.stake_cents) / 100.0, 2) AS stake,
               l.fixture_id, l.market_code, l.selection_code,
               COALESCE(l.actual_odds, l.locked_odds) AS eff_odds,
               json_extract(l.meta, '$.goal_line') AS goal_line
        FROM bets b
        JOIN bet_legs l ON l.bet_id = b.id
        WHERE b.mode = 'live'
          AND b.status = 'open'
          AND b.market_kind = 'fixed'
        ORDER BY b.id, l.id
        """
    ).fetchall()
    if not rows:
        return []
    fids = sorted({int(r["fixture_id"]) for r in rows})
    jc_dates = fx.jingcai_business_dates(conn, fids)
    kickoffs = fx.kickoffs_for_fixtures(conn, fids)
    by_bet: dict[int, tuple[float, list[tuple[TaxLegRef, float]]]] = {}
    for r in rows:
        bid = int(r["bet_id"])
        raw_gl = r["goal_line"]
        gl = (
            float(raw_gl)
            if raw_gl is not None and not isinstance(raw_gl, bool)
            else None
        )
        leg_ref = TaxLegRef(
            fixture_id=int(r["fixture_id"]),
            market_code=str(r["market_code"]),
            selection_code=str(r["selection_code"]),
            goal_line=gl,
        )
        odds = float(r["eff_odds"])
        if bid not in by_bet:
            by_bet[bid] = (float(r["stake"]), [])
        by_bet[bid][1].append((leg_ref, odds))

    out: list[OpenLiveTaxBet] = []
    for bid, (stake, leg_pairs) in sorted(by_bet.items()):
        if stake <= 0 or not leg_pairs:
            continue
        valid_odds = [odds for _, odds in leg_pairs if odds > 1.0]
        if len(valid_odds) != len(leg_pairs):
            continue
        dates: list[str] = []
        for leg_ref, _ in leg_pairs:
            d = jc_dates.get(leg_ref.fixture_id)
            if d is None and leg_ref.fixture_id in kickoffs:
                d = fx.beijing_day(kickoffs[leg_ref.fixture_id])
            if d is not None:
                dates.append(d)
        tax_group = max(dates) if dates else "unknown"
        base_prize, _ = base_ticket_win_payout(valid_odds)
        multiplier = stake / float(BASE_TICKET_YUAN)
        gross_prize = round(float(base_prize) * multiplier, 2)
        out.append(
            OpenLiveTaxBet(
                bet_id=bid,
                tax_group=tax_group,
                stake=round(stake, 2),
                gross_prize=gross_prize,
                legs=tuple(leg_ref for leg_ref, _ in leg_pairs),
            )
        )
    return out


def bets_total(conn: sqlite3.Connection) -> int:
    """累计注数（晨检观察项）。"""
    return int(conn.execute("SELECT COUNT(*) FROM bets").fetchone()[0])


def paper_ev_realization_rows(
    conn: sqlite3.Connection, *, settled_from: str, settled_to: str
) -> list[sqlite3.Row]:
    """
    S2 EV 实现差读面（autoresearch 票 02）：窗内已结算纸面注（含模型 EV 快照）。

    与正式成绩面 settled_purchased_bets 同守卫：manual_research 排除（历史
    NULL 不回溯）、携带 actual 条款的异常旧行排除（其实际结算按
    actual_stake/odds，与本面 profit/建议 stake 单位不符）。两处有意收窄：
    ① 只取 purchased=0——回录锁定价重绑（record_purchase）会刷 locked_odds
    而快照不刷新，重绑行的实现差跨条款配对失真（correctness F1）；未回录
    注（auto 系统纸面）建注即决策，条款自建后未变。② void 不进（本金
    退回无实现信号）；EV 快照缺席（非 had 面/快照上线前旧行）非模型口径
    可判面，不硬凑。窗=settled_at 日期。
    """
    return conn.execute(
        """
        SELECT id, strategy_version,
               ROUND(stake_cents / 100.0, 2) AS stake,
               ROUND(profit_cents / 100.0, 2) AS profit,
               snap_ev_model, settled_at
        FROM bets
        WHERE mode = 'paper' AND snap_ev_model IS NOT NULL
          AND purchased = 0
          AND status IN ('won', 'lost')
          AND NOT (price_source IS 'manual_research')
          AND NOT (actual_stake_cents IS NOT NULL
                   OR EXISTS (SELECT 1 FROM bet_legs la
                              WHERE la.bet_id = bets.id
                                AND la.actual_odds IS NOT NULL))
          AND substr(settled_at, 1, 10) BETWEEN ? AND ?
        ORDER BY settled_at, id
        """,
        (settled_from, settled_to),
    ).fetchall()


def count_unpurchased_open(conn: sqlite3.Connection) -> int:
    """未回录且未结算的固定注数（验证页「待回录」计数）。"""
    return int(
        conn.execute(
            """
            SELECT COUNT(*) FROM bets WHERE purchased = 0
              AND decision_stage = 'draft'
              AND status = 'open' AND market_kind = 'fixed'
            """
        ).fetchone()[0]
    )


def dedupe_by_decision(bets: list[SettledBet]) -> tuple[list[SettledBet], int]:
    """按决策身份去重（重试/拆分金额只计一次）；返回 (唯一注, 重复数)。"""
    seen: dict[DecisionKey, SettledBet] = {}
    duplicates = 0
    for bet in bets:
        key = bet.decision_key
        if key in seen:
            duplicates += 1
        else:
            seen[key] = bet
    return sorted(
        seen.values(), key=lambda b: (b.settled_at or "", b.bet_id)
    ), duplicates


def _insert_id(cur: sqlite3.Cursor) -> int:
    """Read the rowid of a plain insert; raises RuntimeError when absent."""
    if not cur.lastrowid:
        raise RuntimeError("INSERT 未产生 rowid")
    return int(cur.lastrowid)


def create_bet(  # noqa: PLR0913 - 仓储原始层, 参数即列
    conn: sqlite3.Connection,
    mode: BetMode,
    market_kind: MarketKind,
    stake: float,
    *,
    purchased: bool = False,
    decision_stage: DecisionStage | None = None,
    placed_at: str | None = None,
    slip_id: int | None = None,
    strategy_version: str | None = None,
    edge_source: str | None = None,
    ev_snapshot: BetEvSnapshot | None = None,
    price_source: str | None = None,
    client_request_id: str | None = None,
    intent_fingerprint: str | None = None,
) -> int:
    """
    Create a bet record (建议未购或已回录；含建注 EV 快照，票 41)；返回 id。

    price_source=价格来源三分类（票 04，v35 列）；None=不落标签（旧行为）。
    edge_source=边缘来源五枚举标签（edge-program 票 01，v46 列）；
    None=不落标签（旧行为/史行不回溯）。
    client_request_id=客户端幂等键（票 06，v37 列）：撞唯一索引抛
    IntegrityError——调用侧捕获后以 bet_id_for_request 取回既有注；
    None=未带键（旧行为，池票/内部调用不受约束）。
    intent_fingerprint=提交意图指纹（票 09，v41 列）：建注时一次写入，
    锁票重绑不改值；None=未带键（不受约束）。
    """
    snap = ev_snapshot or EMPTY_SNAPSHOT
    if decision_stage is not None:
        stage_value = decision_stage.value
    elif purchased:
        stage_value = (
            DecisionStage.PURCHASED_LIVE.value
            if mode is BetMode.LIVE
            else DecisionStage.LOCKED_PAPER.value
        )
    else:
        stage_value = DecisionStage.DRAFT.value
    cur = conn.execute(
        """
            INSERT INTO bets
            (slip_id, mode, market_kind, purchased, decision_stage, stake_cents,
            placed_at, created_at, strategy_version, edge_source,
            snap_prob_consensus, snap_prob_model, snap_ev_consensus, snap_ev_model,
            price_source, client_request_id, intent_fingerprint)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            slip_id,
            mode.value,
            market_kind.value,
            int(purchased),
            stage_value,
            yuan_to_cents(stake),
            placed_at,
            utc_now_iso(),
            strategy_version,
            edge_source,
            snap.prob_consensus,
            snap.prob_model,
            snap.ev_consensus,
            snap.ev_model,
            price_source,
            client_request_id,
            intent_fingerprint,
        ),
    )
    return _insert_id(cur)


def bet_id_for_request(conn: sqlite3.Connection, client_request_id: str) -> int | None:
    """同幂等键的既有注 id（无则 None）——重复提交去重回带。"""
    row = conn.execute(
        "SELECT id FROM bets WHERE client_request_id = ?", (client_request_id,)
    ).fetchone()
    return int(row["id"]) if row is not None else None


def update_leg_price_binding(  # noqa: PLR0913 - 仓储原始层, 参数即列
    conn: sqlite3.Connection,
    bet_id: int,
    fixture_id: int,
    locked_odds: float,
    snapshot_id: int | None,
    *,
    observation_sha256: str | None = None,
    quote_source: str | None = None,
    quote_observed_at: str | None = None,
) -> None:
    """
    锁定时价重绑（票 04）：locked_odds 刷新为服务器决策价+快照及内容寻址身份。

    仅 system_paper 纸面注的确认路径调用（同票事务内）；(bet, fixture)
    唯一——一注内 fixture 不重复由建注串关校验保证。
    """
    conn.execute(
        """
        UPDATE bet_legs
        SET locked_odds = ?, snapshot_id = ?,
            observation_sha256 = ?, quote_source = ?, quote_observed_at = ?
        WHERE bet_id = ? AND fixture_id = ?
        """,
        (
            locked_odds,
            snapshot_id,
            observation_sha256,
            quote_source,
            quote_observed_at,
            bet_id,
            fixture_id,
        ),
    )


def legs_for_bet(conn: sqlite3.Connection, bet_id: int) -> list[sqlite3.Row]:
    """一注的腿终态（票 09 confirm 阶段读源：bet_legs 当前值，按插入序）。"""
    return conn.execute(
        """
        SELECT fixture_id, selection_code, locked_odds, snapshot_id,
               observation_sha256, quote_source, quote_observed_at
        FROM bet_legs WHERE bet_id = ?
        ORDER BY id
        """,
        (bet_id,),
    ).fetchall()


def record_price_stage(  # noqa: PLR0913 - 仓储原始层, 参数即列
    conn: sqlite3.Connection,
    bet_id: int,
    fixture_id: int,
    selection_code: str,
    stage: str,
    *,
    odds: float | None,
    snapshot_id: int | None,
    recorded_at: str,
    observation_sha256: str | None = None,
    quote_source: str | None = None,
    quote_observed_at: str | None = None,
) -> None:
    """
    落一行五价时点（票 09）：odds NULL=事件发生但价缺（诚实记缺）。

    UNIQUE(bet, fixture, stage) INSERT OR IGNORE——重跑/幂等重放吸收，
    不产生重复时间线（首行即事件首发生时刻，重放不覆盖）。
    """
    conn.execute(
        """
        INSERT OR IGNORE INTO bet_price_timeline
            (bet_id, fixture_id, selection_code, stage, odds, snapshot_id,
             recorded_at, observation_sha256, quote_source, quote_observed_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bet_id,
            fixture_id,
            selection_code,
            stage,
            odds,
            snapshot_id,
            recorded_at,
            observation_sha256,
            quote_source,
            quote_observed_at,
        ),
    )


def official_paper_decision_legs(
    conn: sqlite3.Connection, date_from: str, date_to: str
) -> list[sqlite3.Row]:
    """
    正式纸面决策的腿级读数面（票 09 读数脚本的 betting 共享口径）。

    分母=预注册 §2：paper 已锁（purchased）非 manual_research（历史 NULL
    不排除），以 confirm 阶段行的 recorded_at 落窗（无时间线的存量注天然
    不进）。discovery/confirm 两阶段价 LEFT JOIN 带出；decision/ticket 由
    调用方按需另查（存活与 live 面协报告）。
    """
    return conn.execute(
        """
        SELECT b.id AS bet_id, b.price_source, b.placed_at, b.created_at,
               l.fixture_id, l.market_code, l.selection_code,
               l.locked_odds, l.snapshot_id AS leg_snapshot_id,
               l.observation_sha256 AS leg_observation_sha256,
               l.quote_source AS leg_quote_source,
               l.quote_observed_at AS leg_quote_observed_at,
               d.recorded_at AS discovery_at, d.odds AS discovery_odds,
               d.snapshot_id AS discovery_snapshot_id,
               d.observation_sha256 AS discovery_observation_sha256,
               c.recorded_at AS confirm_at, c.odds AS confirm_odds,
               c.snapshot_id AS confirm_snapshot_id,
               c.observation_sha256 AS confirm_observation_sha256
        FROM bets b
        JOIN bet_legs l ON l.bet_id = b.id
        LEFT JOIN bet_price_timeline d
            ON d.bet_id = b.id AND d.fixture_id = l.fixture_id
            AND d.selection_code = l.selection_code AND d.stage = 'discovery'
        LEFT JOIN bet_price_timeline c
            ON c.bet_id = b.id AND c.fixture_id = l.fixture_id
            AND c.selection_code = l.selection_code AND c.stage = 'confirm'
        WHERE b.mode = 'paper'
          AND (b.purchased = 1 OR b.decision_stage = 'locked_paper')
          AND b.price_source IS NOT 'manual_research'
          AND c.recorded_at IS NOT NULL
          AND substr(c.recorded_at, 1, 10) BETWEEN ? AND ?
        ORDER BY c.recorded_at, b.id, l.id
        """,
        (date_from, date_to),
    ).fetchall()


def add_leg(conn: sqlite3.Connection, bet_id: int, leg: LegInput) -> int:
    """Append one leg to a bet (锁定下注时赔率、让球线与内容寻址报价凭证)。"""
    details = leg.model_dump(
        include={
            "goal_line",
            "valuation_id",
            "valuation_receipt",
            "calibration_cell_key",
            "recheck_price",
        },
        exclude_none=True,
    )
    meta = json.dumps(details) if details else None
    cur = conn.execute(
        """
            INSERT INTO bet_legs
(bet_id, fixture_id, market_code, selection_code,
            locked_odds, snapshot_id, meta,
            observation_sha256, quote_source, quote_observed_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            bet_id,
            leg.fixture_id,
            leg.market_code,
            leg.selection_code,
            leg.locked_odds,
            leg.snapshot_id,
            meta,
            leg.observation_sha256,
            leg.quote_source,
            leg.quote_observed_at,
        ),
    )
    return _insert_id(cur)


def bets_for_fixture_between(
    conn: sqlite3.Connection, fixture_id: int, start: str, end: str
) -> list[sqlite3.Row]:
    """
    含这一场为腿、在 ``[start, end)`` 内建单的票据及其结算（只读）。

    错链定位用（quant-data-repair 票 02）：票据按腿挂场次，结算读的是该场
    的正式赛果——旧链有效期间建的票据可能按错链的赛果结算。一腿一行。
    """
    return conn.execute(
        """
        SELECT l.id AS leg_id, l.market_code, l.selection_code,
               b.id AS bet_id, b.mode, b.status AS bet_status, b.created_at,
               b.settled_at,
               ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               s.id AS settlement_id, s.status AS settlement_status,
               s.computed_at,
               ROUND(s.profit_cents / 100.0, 2) AS settlement_profit
        FROM bet_legs l
        JOIN bets b ON b.id = l.bet_id
        LEFT JOIN settlements s ON s.bet_id = b.id
        WHERE l.fixture_id = ? AND b.created_at >= ? AND b.created_at < ?
        ORDER BY b.created_at, b.id, l.id
        """,
        (fixture_id, start, end),
    ).fetchall()


def list_bets(
    conn: sqlite3.Connection,
    *,
    mode: BetMode | None = None,
    only_open: bool = False,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """
    List bets with their legs aggregated as JSON (复盘列表; 含实际条款列)。

    iterate 票 10：limit 有界展示面（API 缺省 100）；聚合口径移
    /bets/summary 服务端算，本列表不再承担聚合源职责。only_open 面
    （待办/结算判定）天然小，调用方不传 limit 保持全量。
    """
    sql = """
            SELECT b.id, b.slip_id, b.mode, b.market_kind, b.purchased,
            b.decision_stage,
            ROUND(b.stake_cents / 100.0, 2) AS stake,
            ROUND(b.actual_stake_cents / 100.0, 2) AS actual_stake,
            b.strategy_version, b.price_source, b.edge_source, b.clv,
            b.client_request_id,
            b.placed_at, b.created_at, b.status,
            ROUND(b.payout_cents / 100.0, 2) AS payout,
            ROUND(b.profit_cents / 100.0, 2) AS profit,
            b.settled_at,
            b.cancelled_at, b.cancel_reason,
            b.snap_prob_consensus, b.snap_prob_model,
            b.snap_ev_consensus, b.snap_ev_model,
            s.created_at AS locked_at,
            (SELECT COUNT(*) FROM bet_legs l WHERE l.bet_id = b.id) AS leg_count,
(SELECT
            json_group_array(json_object(
'fixture_id', l.fixture_id, 'market_code',
            l.market_code,
'selection_code', l.selection_code, 'locked_odds',
            l.locked_odds, 'actual_odds', l.actual_odds,
'snapshot_id', l.snapshot_id,
'observation_sha256', l.observation_sha256,
'quote_source', l.quote_source,
'quote_observed_at', l.quote_observed_at,
'valuation_id',json_extract(l.meta,'$.valuation_id'),
'valuation_receipt',json_extract(l.meta,'$.valuation_receipt'),
'calibration_cell_key',json_extract(l.meta,'$.calibration_cell_key'),
'recheck_price',json_extract(l.meta,'$.recheck_price'),
'goal_line', json_extract(l.meta, '$.goal_line')))
FROM
            bet_legs l WHERE l.bet_id = b.id) AS legs
FROM bets b LEFT JOIN bet_slips s ON s.id = b.slip_id WHERE 1=1
        """
    params: list[Any] = []
    if mode is not None:
        sql += " AND b.mode = ?"
        params.append(mode.value)
    if only_open:
        sql += " AND b.status = 'open' AND b.cancelled_at IS NULL"
    sql += " ORDER BY b.created_at DESC, b.id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return conn.execute(sql, params).fetchall()


def get_bet(conn: sqlite3.Connection, bet_id: int) -> sqlite3.Row | None:
    """Fetch one bet with aggregated legs (含实际条款与服务器锁定时点)。"""
    return conn.execute(
        """
            SELECT b.*,
            ROUND(b.stake_cents / 100.0, 2) AS stake,
            ROUND(b.actual_stake_cents / 100.0, 2) AS actual_stake,
            ROUND(b.payout_cents / 100.0, 2) AS payout,
            ROUND(b.profit_cents / 100.0, 2) AS profit,
            s.created_at AS locked_at,
(SELECT json_group_array(json_object(
'fixture_id', l.fixture_id,
            'market_code', l.market_code,
'selection_code', l.selection_code,
            'locked_odds', l.locked_odds, 'actual_odds', l.actual_odds,
'snapshot_id', l.snapshot_id,
'observation_sha256', l.observation_sha256,
'quote_source', l.quote_source,
'quote_observed_at', l.quote_observed_at,
'valuation_id',json_extract(l.meta,'$.valuation_id'),
'valuation_receipt',json_extract(l.meta,'$.valuation_receipt'),
'calibration_cell_key',json_extract(l.meta,'$.calibration_cell_key'),
'recheck_price',json_extract(l.meta,'$.recheck_price'),
'goal_line', json_extract(l.meta,
            '$.goal_line')))
FROM bet_legs l WHERE l.bet_id = b.id) AS legs
FROM bets b LEFT JOIN bet_slips s ON s.id = b.slip_id
            WHERE b.id = ?
        """,
        (bet_id,),
    ).fetchone()


def create_slip(
    conn: sqlite3.Connection,
    mode: BetMode,
    *,
    pool_period_id: int | None = None,
    pool_market_code: str | None = None,
    placed_at: str | None = None,
    note: str | None = None,
    source: str = "manual",
) -> int:
    """Create a bet slip (一张实际投注票)；返回 id。"""
    cur = conn.execute(
        """
            INSERT INTO bet_slips
            (mode, source, pool_period_id, pool_market_code, placed_at, note,
             created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mode.value,
            source,
            pool_period_id,
            pool_market_code,
            placed_at,
            note,
            utc_now_iso(),
        ),
    )
    return _insert_id(cur)


def attach_bets_to_slip(
    conn: sqlite3.Connection, slip_id: int, bet_ids: list[int], placed_at: str
) -> int:
    """票级回录：把勾选的建议注挂到一张票并标记已购；返回注数。"""
    for bet_id in bet_ids:
        conn.execute(
            """
            UPDATE bets
            SET slip_id = ?,
                purchased = 1,
                decision_stage = CASE
                    WHEN mode = 'live' THEN 'purchased_live'
                    ELSE 'locked_paper'
                END,
                placed_at = ?
            WHERE id = ?
            """,
            (slip_id, placed_at, bet_id),
        )
    return len(bet_ids)


def set_actual_terms(
    conn: sqlite3.Connection,
    bet_id: int,
    stake: float,
    odds_by_fixture: dict[int, float],
) -> None:
    """记录实际执行条款（真实回录）；不覆盖建议快照，结算读实际值。"""
    conn.execute(
        "UPDATE bets SET actual_stake_cents = ? WHERE id = ?",
        (yuan_to_cents(stake), bet_id),
    )
    for fixture_id, odds in odds_by_fixture.items():
        conn.execute(
            "UPDATE bet_legs SET actual_odds = ? WHERE bet_id = ? AND fixture_id = ?",
            (odds, bet_id, fixture_id),
        )


def add_pool_pick(
    conn: sqlite3.Connection,
    slip_id: int,
    match_seq: int,
    selection_code: str,
    *,
    fixture_id: int | None = None,
    is_banker: bool = False,
) -> int:
    """Add one multi-select pick to a pool slip (复式票的一格多选之一)。"""
    cur = conn.execute(
        """
            INSERT INTO pool_picks
                (slip_id, match_seq, fixture_id, selection_code, is_banker)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(slip_id, match_seq, selection_code) DO UPDATE SET
                is_banker = MAX(pool_picks.is_banker, excluded.is_banker)
        """,
        (slip_id, match_seq, fixture_id, selection_code, int(is_banker)),
    )
    return _insert_id(cur)


def pool_pick_matrix(
    pick_rows: Iterable[tuple[int, str]],
) -> dict[int, list[str]]:
    """
    (match_seq, selection_code) 行 → 逐场选择矩阵（去重+排序，票 01 单源）。

    创建（落库后回读）与预览（载荷直入）共用，保证同输入同展开序。
    """
    seen: dict[int, set[str]] = {}
    for seq, code in pick_rows:
        seen.setdefault(int(seq), set()).add(str(code))
    return {seq: sorted(seen[seq]) for seq in sorted(seen)}


def _validate_market_code(market_code: str) -> None:
    """票级 Market 字面量守卫：未知 Market fail-closed，不静默落到连乘口径。"""
    if market_code not in ("pick9", "ttt14", "goals4"):
        raise ValueError(f"未知池票 Market {market_code!r}（可选 pick9/ttt14/goals4）")


def validate_pool_selection_codes(
    by_match: dict[int, list[str]], market_code: str
) -> None:
    """
    选择码闭集守卫（报告审计票 08）。

    预览/创建共用——非法码 4xx 拒绝，不静默物化死码（goals4 闭集校验
    此前只在完备路径生效，预览会吞掉）。
    """
    _validate_market_code(market_code)
    closed = GOALS4_CODES if market_code == "goals4" else POOL_HAD_CODES
    for seq in sorted(by_match):
        bad = sorted(pick for pick in by_match[seq] if pick not in closed)
        if bad:
            allowed = "/".join(sorted(closed))
            msg = f"{market_code} 选择码须为闭集内池码（{allowed}）: 场 {seq} 含 {bad}"
            raise ValueError(msg)


def require_pool_slip_creatable(
    by_match: dict[int, list[str]], market_code: str
) -> None:
    """
    创建完备性守卫（票 08）。

    ttt14 需 14 场有效选择（此前 1 场也落通用连乘建票）；pick9 ≥9 场 /
    goals4 双侧齐由 count_pool_combinations 拒。选择码闭集一并复检
    （预览/创建同校验）。
    """
    validate_pool_selection_codes(by_match, market_code)
    if market_code == "ttt14" and len(by_match) != TTT14_LEGS:
        raise ValueError(f"ttt14 需 {TTT14_LEGS} 场有效选择（当前 {len(by_match)} 场）")


def validate_pool_period_ownership(
    conn: sqlite3.Connection,
    by_match: dict[int, list[str]],
    pool_period_id: int,
) -> None:
    """
    期次归属守卫（票 08）。

    已指定期次的池票：每个 match_seq 都须是该期场次——跨期场次（或
    期次无场次）不落库。预览载荷无期次身份，只在创建侧校验。
    """
    period_seqs = {
        int(row["match_seq"]) for row in pool_matches_for_period(conn, pool_period_id)
    }
    foreign = sorted(set(by_match) - period_seqs)
    if foreign:
        raise ValueError(
            f"场次 {foreign} 不属于期次 {pool_period_id}（已指定期次须用该期场次）"
        )


def require_fixtures_exist(
    conn: sqlite3.Connection, fixture_ids: list[int | None]
) -> None:
    """
    池票 pick 的 fixture 存在性守卫（票 08 预存注记收口）。

    fixture_id 可空（期次场次未链映射时带 null）；带值时须真实存在——
    否则 add_pool_pick 撞 FK 裸 500。预览/创建同校验（票 08 模式）。
    """
    wanted = sorted({fid for fid in fixture_ids if fid is not None})
    if not wanted:
        return
    # 存在性探测走 data 包函数（ADR-0008：包外不裸写 fixtures SQL）
    found = fx.kickoffs_for_fixtures(conn, wanted)
    missing = [fid for fid in wanted if fid not in found]
    if missing:
        raise ValueError(f"fixture {missing} 不存在（pick 的 fixture_id 须为真实场次）")


def _goals4_sides(picks: list[str]) -> tuple[list[str], list[str]]:
    """
    goals4 一场的双侧档位（票 10）：返回 (主档升序, 客档升序)。

    非法码（闭集 h0..h3/a0..a3 外）或单侧缺选 raise——组合无法成形，
    fail-loud（死档不落库：永不命中的选择码只会物化废票）。
    """
    home = sorted(p for p in picks if p.startswith("h"))
    away = sorted(p for p in picks if p.startswith("a"))
    other = [p for p in picks if p not in GOALS4_CODES]
    if other:
        # 闭集校验（correctness W3）：仅前缀校验会放进 h9/ax 之类死档
        raise ValueError(f"goals4 选择码须为档位码（h0..h3/a0..a3）: {other}")
    if not home or not away:
        raise ValueError("goals4 每场须主/客档各至少一选")
    return home, away


def goals4_selections_complete(by_match: dict[int, list[str]]) -> bool:
    """goals4 预览完备探针（票 10）：4 场且每场双侧齐、无非法码。"""
    if len(by_match) != GOALS4_MATCHES:
        return False
    try:
        for picks in by_match.values():
            _goals4_sides(picks)
    except ValueError:
        return False
    return True


def pool_slip_incomplete(by_match: dict[int, list[str]], market_code: str) -> bool:
    """
    池票"未成票"单源判定（预览诚实 0 用；审计批C #9）。

    与创建侧完备守卫同口径（ttt14 与 require_pool_slip_creatable 同判
    ``len != 14``），规则集中本模块——预览端点只消费布尔，不再各市场
    inline 级联。
    """
    if market_code == "pick9":
        return len(by_match) < PICK9_LEGS
    if market_code == "ttt14":
        return len(by_match) != TTT14_LEGS
    if market_code == "goals4":
        return not goals4_selections_complete(by_match)
    return False


def _count_goals4(by_match: dict[int, list[str]]) -> int:
    """goals4 组合数：每场 |主档|×|客档| 之积（4 场固定，双侧齐才成形）。"""
    if len(by_match) != GOALS4_MATCHES:
        raise ValueError(
            f"goals4 需 {GOALS4_MATCHES} 场各选主/客档（当前 {len(by_match)} 场）"
        )
    total = 1
    for picks in by_match.values():
        home, away = _goals4_sides(picks)
        total *= len(home) * len(away)
        if total > MAX_MATERIALIZED_COMBINATIONS:
            raise CombinationLimitExceeded(
                f"组合数已连乘至 {total} 超上限 {MAX_MATERIALIZED_COMBINATIONS}"
                + f"（{len(by_match)} 场 goals4 复式）；缩小复式面后重试"
            )
    return total


def validate_pool_bankers(
    by_match: Mapping[int, Sequence[str]],
    market_code: str,
    bankers: Sequence[int] = (),
) -> frozenset[int]:
    """校验任9胆码集合（0..8 胆且均位于已选场次内；非 pick9 禁止设胆）。"""
    _validate_market_code(market_code)
    if not bankers:
        return frozenset()
    normalized = [int(seq) for seq in bankers]
    if len(set(normalized)) != len(normalized):
        raise ValueError("胆码场序不能重复")
    if market_code != "pick9":
        raise ValueError(f"{market_code} 不支持设胆（仅任选9场可设胆码）")
    if len(normalized) > MAX_PICK9_BANKERS:
        raise ValueError(
            f"任选9场最多可设 {MAX_PICK9_BANKERS} 个胆码（当前 {len(normalized)} 胆）"
        )
    outside = sorted(seq for seq in normalized if seq not in by_match)
    if outside:
        raise ValueError(f"胆码 {outside} 必须位于已选场次内")
    return frozenset(normalized)


def _count_pick9_combinations(
    by_match: dict[int, list[str]],
    ordered_seqs: list[int],
    banker_set: frozenset[int],
) -> int:
    if len(ordered_seqs) < PICK9_LEGS:
        raise ValueError(
            f"任9 需至少 {PICK9_LEGS} 场已选（当前 {len(ordered_seqs)} 场）"
        )
    banker_prod = 1
    for seq in sorted(banker_set):
        banker_prod *= len(by_match[seq])
        if banker_prod > MAX_MATERIALIZED_COMBINATIONS:
            raise CombinationLimitExceeded(
                f"胆码组合已连乘至 {banker_prod} 超上限 "
                f"{MAX_MATERIALIZED_COMBINATIONS}；缩小复式面后重试"
            )
    float_sizes = [len(by_match[seq]) for seq in ordered_seqs if seq not in banker_set]
    choose_n = PICK9_LEGS - len(banker_set)
    total = 0
    for subset in combinations(float_sizes, choose_n):
        subtotal = banker_prod
        for size in subset:
            subtotal *= size
        total += subtotal
        if total > MAX_MATERIALIZED_COMBINATIONS:
            raise CombinationLimitExceeded(
                f"组合数已累加至 {total} 超上限 {MAX_MATERIALIZED_COMBINATIONS}"
                + f"（{len(ordered_seqs)} 场任9 复式）；缩小复式面后重试"
            )
    return total


def count_pool_combinations(
    by_match: dict[int, list[str]],
    market_code: str,
    *,
    bankers: Sequence[int] = (),
) -> int:
    r"""
    组合数（票 01/10 + WC-03 胆拖单源）：任9 胆拖子集积 / 14 场连乘 / goals4 双侧积。

    pick9 = (∏_{i∈B} |P_i|) × ∑_{S⊆F\B, |S|=9-|B|} ∏_{j∈S} |P_j|；
    ttt14 = 整体连乘；goals4 = 每场 |主档|×|客档| 之积（4 场固定，双侧齐才成形）。
    先算后拒：超 ``MAX_MATERIALIZED_COMBINATIONS`` 抛 ``CombinationLimitExceeded``。
    """
    banker_set = validate_pool_bankers(by_match, market_code, bankers)
    if not by_match:
        raise ValueError("无已选场次，组合数为 0")
    ordered_seqs = sorted(by_match)
    if market_code == "goals4":
        return _count_goals4(by_match)
    if market_code == "pick9":
        return _count_pick9_combinations(by_match, ordered_seqs, banker_set)
    total = 1
    for seq in ordered_seqs:
        total *= len(by_match[seq])
        if total > MAX_MATERIALIZED_COMBINATIONS:
            raise CombinationLimitExceeded(
                f"组合数已连乘至 {total} 超上限 {MAX_MATERIALIZED_COMBINATIONS}"
                + f"（{len(ordered_seqs)} 场复式）；缩小复式面后重试"
            )
    return total


def iter_pool_selections(
    by_match: dict[int, list[str]],
    market_code: str,
    *,
    bankers: Sequence[int] = (),
) -> Iterator[list[dict[str, int | str]]]:
    """逐组合惰性产出选择行（票 01/10 + WC-03 胆拖单源；物化与预览同序）。"""
    banker_set = validate_pool_bankers(by_match, market_code, bankers)
    seqs = list(by_match)
    if market_code == "goals4":
        sides = [_goals4_sides(by_match[s]) for s in seqs]
        for pairs in product(*(product(h, a) for h, a in sides)):
            yield [
                {"match_seq": s, "selection_code": code}
                for s, (home, away) in zip(seqs, pairs, strict=True)
                for code in (home, away)
            ]
        return
    if market_code == "pick9":
        if banker_set:
            float_seqs = [s for s in seqs if s not in banker_set]
            choose_n = PICK9_LEGS - len(banker_set)
            subsets: Iterator[tuple[int, ...]] = (
                tuple(sorted((*banker_set, *float_sub)))
                for float_sub in combinations(float_seqs, choose_n)
            )
        else:
            subsets = combinations(seqs, PICK9_LEGS)
    else:
        subsets = iter((tuple(seqs),))
    for subset in subsets:
        for picks in product(*(by_match[s] for s in subset)):
            yield [
                {"match_seq": s, "selection_code": pick}
                for s, pick in zip(subset, picks, strict=True)
            ]


def pool_selections_sha256(
    by_match: dict[int, list[str]],
    market_code: str,
    *,
    bankers: Sequence[int] = (),
) -> str:
    """组合流的可校验摘要（票 01）：预览 ↔ 物化对账用，canon json 行拼接。"""
    digest = hashlib.sha256()
    for selections in iter_pool_selections(by_match, market_code, bankers=bankers):
        digest.update(
            json.dumps(selections, ensure_ascii=False, separators=(",", ":")).encode()
        )
        digest.update(b"\n")
    return digest.hexdigest()


# 空组合流的摘要（票 01 预览 <9 场未成票读数；sha256(b"") 恒定值提级为常量）
EMPTY_SELECTIONS_SHA256 = hashlib.sha256(b"").hexdigest()


def materialize_combinations(
    conn: sqlite3.Connection,
    slip_id: int,
    *,
    stake_per_combination: float = 2.0,
    market_code: str = "pick9",
) -> int:
    """
    Expand pool picks into concrete combinations (任9 复式 1—N 组合).

    market_code（票 01 票级 Market 口径）：``pick9`` = 全部 9 场子集 ×
    各子集内逐场 picks 之积（n≥9）；``ttt14`` = 整体所选场连乘（14 腿
    不动）。

    重跑替换而非累加（幂等）；返回组合数。组合数先算后展开：超上限
    直接拒绝（票 07④，人裁决②取 10 万量级），拒绝发生在任何写入之前；
    规模内按生成器分批插入，不整建组合列表在内存（14 场×3 向
    =478 万曾整展开）。
    """
    rows = conn.execute(
        """
            SELECT match_seq, selection_code, is_banker
            FROM pool_picks WHERE slip_id = ?
            ORDER BY match_seq, selection_code
        """,
        (slip_id,),
    ).fetchall()
    by_match = pool_pick_matrix(
        (int(row["match_seq"]), str(row["selection_code"])) for row in rows
    )
    bankers = sorted(
        {int(row["match_seq"]) for row in rows if int(row["is_banker"] or 0) == 1}
    )
    total = count_pool_combinations(by_match, market_code, bankers=bankers)
    conn.execute("DELETE FROM combinations WHERE slip_id = ?", (slip_id,))
    conn.executemany(
        """
            INSERT INTO combinations (slip_id, seq, stake_cents, selections)
            VALUES (?, ?, ?, ?)
        """,
        (
            (
                slip_id,
                seq,
                yuan_to_cents(stake_per_combination),
                json.dumps(selections, ensure_ascii=False, separators=(",", ":")),
            )
            for seq, selections in enumerate(
                iter_pool_selections(by_match, market_code, bankers=bankers)
            )
        ),
    )
    return total


def _slip_aggregates() -> str:
    """
    票级聚合子查询（票 01）：bets 面与池票组合回读面共用。

    组合活口径排除标记隔离史行（quarantine_reason IS NULL）；隔离行单列
    计数 = 对账注记（人裁决 2026-11-03：原行保留、不改写）。
    """
    return """
        (SELECT COUNT(*) FROM bets b WHERE b.slip_id = s.id) AS bet_count,
        -- 票 03(a)：票金按有效执行金额聚合——live 回录 actual_stake 优先
        -- （缺失回退建议金额），paper 恒建议金额；注级 stake 原始建议快照保留
        (SELECT ROUND(COALESCE(SUM(CASE WHEN b.mode = 'live'
                                  AND b.actual_stake_cents IS NOT NULL
                             THEN b.actual_stake_cents
                             ELSE b.stake_cents END), 0) / 100.0, 2)
         FROM bets b WHERE b.slip_id = s.id)
        AS stake_total,
        (SELECT ROUND(COALESCE(SUM(b.profit_cents), 0) / 100.0, 2) FROM bets b
         WHERE b.slip_id = s.id AND b.status != 'open') AS profit_total,
        (SELECT COUNT(*) FROM combinations c
         WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL)
        AS combination_count,
        (SELECT ROUND(COALESCE(SUM(c.stake_cents), 0) / 100.0, 2) FROM combinations c
         WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL)
        AS pool_stake_total,
        (SELECT COUNT(*) FROM combinations c
         WHERE c.slip_id = s.id AND c.quarantine_reason IS NOT NULL)
        AS quarantined_combinations,
        (SELECT COUNT(*) FROM pool_picks p WHERE p.slip_id = s.id)
        AS pool_pick_count,
        (SELECT c.selections FROM combinations c
         WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL
         ORDER BY c.seq LIMIT 1)
        AS sample_selections,
        (SELECT st.status FROM settlements st WHERE st.slip_id = s.id)
        AS settlement_status,
        (SELECT ROUND(st.payout_cents / 100.0, 2)
         FROM settlements st WHERE st.slip_id = s.id)
        AS settlement_payout,
        (SELECT ROUND(st.profit_cents / 100.0, 2)
         FROM settlements st WHERE st.slip_id = s.id)
        AS settlement_profit,
        (SELECT st.detail FROM settlements st WHERE st.slip_id = s.id)
        AS settlement_detail
    """


def get_slip(conn: sqlite3.Connection, slip_id: int) -> sqlite3.Row | None:
    """Fetch one slip with bet and combination aggregates."""
    return conn.execute(
        f"""
        SELECT s.*, {_slip_aggregates()}
        FROM bet_slips s WHERE s.id = ?
        """,  # noqa: S608 常量子查询拼接
        (slip_id,),
    ).fetchone()


def list_slips(
    conn: sqlite3.Connection, *, limit: int | None = None
) -> list[sqlite3.Row]:
    """
    List slips with bet and combination aggregates.

    票 04 D11：API 端点必须传 limit——每行 6 个相关子查询含 3 次
    combinations 全列聚合，无界=每开页全扫组合表（一季池票 ≈500 万行）。
    """
    sql = f"""
        SELECT s.*, {_slip_aggregates()}
        FROM bet_slips s
        ORDER BY s.created_at DESC, s.id DESC
        """  # noqa: S608 常量子查询拼接
    params: list[Any] = []
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return conn.execute(sql, params).fetchall()


def save_settlement(
    conn: sqlite3.Connection, record: SettlementInput, *, reason: str = "settlement"
) -> int:
    """Persist a settlement (upsert by bet or slip)；同步 bet 状态。"""
    previous = conn.execute(
        "SELECT * FROM settlements WHERE bet_id = ? OR slip_id = ?",
        (record.bet_id, record.slip_id),
    ).fetchone()
    payload = json.dumps(record.detail, ensure_ascii=False)
    at = utc_now_iso()
    stake_cents = yuan_to_cents(record.stake)
    payout_cents = yuan_to_cents(record.payout)
    profit_cents = yuan_to_cents(record.profit)
    if record.bet_id is not None:
        conn.execute(
            """
                INSERT INTO settlements
(bet_id, slip_id, status, stake_cents, payout_cents, profit_cents,
                detail, computed_at)
VALUES (?, NULL, ?, ?, ?, ?, ?, ?)
ON
                CONFLICT(bet_id) DO UPDATE SET status=excluded.status,
                stake_cents=excluded.stake_cents, payout_cents=excluded.payout_cents,
                profit_cents=excluded.profit_cents,
                detail=excluded.detail, computed_at=excluded.computed_at
            """,
            (
                record.bet_id,
                record.status.value,
                stake_cents,
                payout_cents,
                profit_cents,
                payload,
                at,
            ),
        )
        conn.execute(
            """
                UPDATE bets
                SET status = ?, payout_cents = ?, profit_cents = ?, settled_at = ?
                WHERE id = ?
            """,
            (record.status.value, payout_cents, profit_cents, at, record.bet_id),
        )
        row = conn.execute(
            "SELECT id FROM settlements WHERE bet_id = ?", (record.bet_id,)
        ).fetchone()
    else:
        slip_id = record.slip_id
        if slip_id is None:
            raise ValueError("settlement 必须挂 bet 或 slip 之一")
        conn.execute(
            """
                INSERT INTO settlements
(bet_id, slip_id, status, stake_cents, payout_cents, profit_cents,
                detail, computed_at)
VALUES (NULL, ?, ?, ?, ?, ?, ?, ?)
ON
                CONFLICT(slip_id) DO UPDATE SET status=excluded.status,
                stake_cents=excluded.stake_cents, payout_cents=excluded.payout_cents,
                profit_cents=excluded.profit_cents,
                detail=excluded.detail, computed_at=excluded.computed_at
            """,
            (
                slip_id,
                record.status.value,
                stake_cents,
                payout_cents,
                profit_cents,
                payload,
                at,
            ),
        )
        row = conn.execute(
            "SELECT id FROM settlements WHERE slip_id = ?", (slip_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError("settlement upsert 后未找到行")
    conn.execute(
        """INSERT INTO settlement_revisions
           (settlement_id, previous, replacement, reason, recorded_at)
           VALUES (?, ?, ?, ?, ?)""",
        (
            int(row["id"]),
            json.dumps(dict(previous)) if previous else None,
            record.model_dump_json(),
            reason,
            at,
        ),
    )
    if record.bet_id is not None and record.detail.get("status") == "open":
        conn.execute(
            """UPDATE bets SET status='open', payout_cents=NULL, profit_cents=NULL,
               settled_at=NULL WHERE id=?""",
            (record.bet_id,),
        )
    return int(row["id"])


_BANKROLL_EVENT_SELECT = (
    "SELECT id, occurred_at, kind, amount_cents, balance_after_cents, "
    "ROUND(amount_cents / 100.0, 2) AS amount_cny, "
    "ROUND(balance_after_cents / 100.0, 2) AS balance_after, "
    "bet_id, slip_id, note FROM bankroll_events"
)


def bankroll_balance_cents(conn: sqlite3.Connection) -> int | None:
    """Current bankroll in exact integer cents (None before the first event)."""
    row = conn.execute(
        "SELECT balance_after_cents FROM bankroll_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return int(row["balance_after_cents"]) if row is not None else None


def bankroll_balance(conn: sqlite3.Connection) -> float | None:
    """Current bankroll in yuan (None before the first event)."""
    cents = bankroll_balance_cents(conn)
    return cents_to_yuan(cents) if cents is not None else None


def record_bankroll_event(
    conn: sqlite3.Connection,
    kind: str,
    amount_cny: float,
    *,
    bet_id: int | None = None,
    slip_id: int | None = None,
    note: str | None = None,
    occurred_at: str | None = None,
) -> int:
    """Append a bankroll movement using exact integer-cent arithmetic (Schema v2)."""
    at = occurred_at or utc_now_iso()
    amount_cents = yuan_to_cents(amount_cny)
    balance_cents = bankroll_balance_cents(conn) or 0
    cur = conn.execute(
        """
            INSERT INTO bankroll_events
(occurred_at, kind, amount_cents, balance_after_cents,
            bet_id, slip_id, note)
VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (at, kind, amount_cents, balance_cents + amount_cents, bet_id, slip_id, note),
    )
    return _insert_id(cur)


def list_bankroll_events(
    conn: sqlite3.Connection, limit: int = 50
) -> list[sqlite3.Row]:
    """Recent bankroll events (newest first)."""
    return conn.execute(
        f"{_BANKROLL_EVENT_SELECT} ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()


def record_deposit(
    conn: sqlite3.Connection,
    amount_cny: float,
    *,
    note: str | None = None,
    occurred_at: str | None = None,
) -> sqlite3.Row:
    """Record a deposit (kind=deposit)；返回新事件行。"""
    if not amount_cny > 0 or yuan_to_cents(amount_cny) <= 0:
        raise ValueError("入金金额必须大于 0")
    with atomic(conn):
        event_id = record_bankroll_event(
            conn, "deposit", amount_cny, note=note, occurred_at=occurred_at
        )
        row = conn.execute(
            f"{_BANKROLL_EVENT_SELECT} WHERE id = ?", (event_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError("deposit 落库后未找到行")
    return row


def record_withdrawal(
    conn: sqlite3.Connection,
    amount_cny: float,
    *,
    note: str | None = None,
    occurred_at: str | None = None,
) -> sqlite3.Row:
    """
    记录一笔真金出金（kind=withdraw，WC-07 / Ex-A6）。

    在写锁内核验可用余额：``amount_cny > balance`` 抛 ``InsufficientBankrollError``
    （HTTP 422）；绝不触碰任何投注盈亏列。
    """
    if not amount_cny > 0 or yuan_to_cents(amount_cny) <= 0:
        raise ValueError("出金金额必须大于 0")
    with atomic(conn):
        current_cents = bankroll_balance_cents(conn) or 0
        req_cents = yuan_to_cents(amount_cny)
        if req_cents > current_cents:
            raise InsufficientBankrollError(
                f"出金金额 ¥{cents_to_yuan(req_cents):.2f} "
                f"超出当前可用真金余额 ¥{cents_to_yuan(current_cents):.2f}"
            )
        event_id = record_bankroll_event(
            conn,
            "withdraw",
            -cents_to_yuan(req_cents),
            note=note,
            occurred_at=occurred_at,
        )
        row = conn.execute(
            f"{_BANKROLL_EVENT_SELECT} WHERE id = ?", (event_id,)
        ).fetchone()
    if row is None:
        raise RuntimeError("withdraw 落库后未找到行")
    return row


def cancel_bet_draft(
    conn: sqlite3.Connection,
    bet_id: int,
    *,
    reason: str | None = None,
) -> sqlite3.Row:
    """
    将未锁定、未购买且 status='open' 的草稿注作废（append-only，WC-05）。

    已锁定、已购买、已结算或已作废注单统一抛 ``BetCancelConflictError``（HTTP 409）。
    """
    clean_reason = reason.strip() if reason and reason.strip() else None
    with atomic(conn):
        bet = get_bet(conn, bet_id)
        if bet is None:
            raise LookupError(f"bet {bet_id} 不存在")
        if (
            bool(bet["purchased"])
            or str(bet["decision_stage"]) != DecisionStage.DRAFT.value
            or bet["slip_id"] is not None
            or str(bet["status"]) != "open"
            or bet["cancelled_at"] is not None
        ):
            raise BetCancelConflictError(
                f"注单 #{bet_id} 已锁定、已结算或已作废，禁止作废"
            )
        at = utc_now_iso()
        cur = conn.execute(
            """
            UPDATE bets
            SET status = 'void',
                cancelled_at = ?,
                cancel_reason = ?,
                payout_cents = 0,
                profit_cents = 0,
                settled_at = NULL
            WHERE id = ?
              AND purchased = 0
              AND decision_stage = 'draft'
              AND slip_id IS NULL
              AND status = 'open'
              AND cancelled_at IS NULL
            """,
            (at, clean_reason, bet_id),
        )
        if cur.rowcount != 1:
            raise BetCancelConflictError(f"注单 #{bet_id} 状态已变更，无法作废")
        updated = get_bet(conn, bet_id)
    if updated is None:
        raise RuntimeError("bet vanished after cancel")
    return updated


def open_bet_fixture_ids(conn: sqlite3.Connection) -> set[int]:
    """所有未结且未作废注单关联的 fixture_id 集合（待出赛果扩围用，WC-05）。"""
    rows = conn.execute(
        """
        SELECT DISTINCT l.fixture_id
        FROM bets b
        JOIN bet_legs l ON l.bet_id = b.id
        WHERE b.status = 'open' AND b.cancelled_at IS NULL
        """
    ).fetchall()
    return {int(row[0]) for row in rows}


def bankroll_events_for_bet(conn: sqlite3.Connection, bet_id: int) -> list[sqlite3.Row]:
    """一注的全部资金流水（结算冲正的一致性核查用）。"""
    return conn.execute(
        "SELECT kind, amount_cents, ROUND(amount_cents / 100.0, 2) AS amount_cny, "
        "slip_id FROM bankroll_events WHERE bet_id = ?",
        (bet_id,),
    ).fetchall()


def has_settlement_or_bankroll_event(conn: sqlite3.Connection, bet_id: int) -> bool:
    """回录守卫：已有结算或资金记录的注不可再次回录。"""
    return (
        conn.execute(
            """SELECT 1 FROM bankroll_events WHERE bet_id=? UNION ALL
               SELECT 1 FROM settlements WHERE bet_id=?""",
            (bet_id, bet_id),
        ).fetchone()
        is not None
    )


def settlement_exists(conn: sqlite3.Connection, bet_id: int) -> bool:
    """该注是否已有结算行（更正重算的跳过条件之一）。"""
    return (
        conn.execute("SELECT 1 FROM settlements WHERE bet_id = ?", (bet_id,)).fetchone()
        is not None
    )


def count_pending_pool_slips(conn: sqlite3.Connection) -> int:
    """无结算行的奖池票数（奖池兑付未支持前保持待结，不清零）。"""
    return int(
        conn.execute(
            """SELECT COUNT(*) FROM bet_slips s
           WHERE EXISTS (SELECT 1 FROM pool_picks p WHERE p.slip_id = s.id)
           AND NOT EXISTS (SELECT 1 FROM settlements st WHERE st.slip_id = s.id)"""
        ).fetchone()[0]
    )


def list_pending_pool_slips(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """未结算的传统足彩池票（含期次 ID、玩法码与样本组合）。"""
    return conn.execute(
        """
        SELECT s.id, s.mode, s.pool_period_id, s.pool_market_code,
               (SELECT ROUND(c.stake_cents / 100.0, 2) FROM combinations c
                WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL
                ORDER BY c.seq LIMIT 1) AS stake_per_combination,
               (SELECT c.selections FROM combinations c
                WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL
                ORDER BY c.seq LIMIT 1) AS sample_selections
        FROM bet_slips s
        WHERE EXISTS (SELECT 1 FROM pool_picks p WHERE p.slip_id = s.id)
          AND NOT EXISTS (SELECT 1 FROM settlements st WHERE st.slip_id = s.id)
        ORDER BY s.id
        """
    ).fetchall()


def pool_slips_for_period(
    conn: sqlite3.Connection, pool_period_id: int
) -> list[sqlite3.Row]:
    """某期次的全部纸面池票（派彩录入/更正时幂等核对用）。"""
    return conn.execute(
        """
        SELECT s.id, s.mode, s.pool_period_id, s.pool_market_code,
               (SELECT ROUND(c.stake_cents / 100.0, 2) FROM combinations c
                WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL
                ORDER BY c.seq LIMIT 1) AS stake_per_combination,
               (SELECT c.selections FROM combinations c
                WHERE c.slip_id = s.id AND c.quarantine_reason IS NULL
                ORDER BY c.seq LIMIT 1) AS sample_selections,
               (SELECT st.detail FROM settlements st WHERE st.slip_id = s.id)
               AS settlement_detail
        FROM bet_slips s
        WHERE s.pool_period_id = ?
          AND EXISTS (SELECT 1 FROM pool_picks p WHERE p.slip_id = s.id)
        ORDER BY s.id
        """,
        (pool_period_id,),
    ).fetchall()


def settled_pool_gross_by_period_game(
    conn: sqlite3.Connection,
    pool_period_id: int,
    market_code: str,
    *,
    exclude_slip_id: int | None = None,
    before_slip_id: int | None = None,
) -> float:
    """同 (pool_game, period) 计税组已结算池票的毛奖金合计（按票序幂等归集计税）。"""
    rows = conn.execute(
        """
        SELECT s.id, ROUND(st.payout_cents / 100.0, 2) AS payout, st.detail
        FROM bet_slips s
        JOIN settlements st ON st.slip_id = s.id
        WHERE s.pool_period_id = ? AND s.mode = 'paper'
        ORDER BY s.id
        """,
        (pool_period_id,),
    ).fetchall()
    total = 0.0
    for row in rows:
        row_id = int(row["id"])
        if exclude_slip_id is not None and row_id == exclude_slip_id:
            continue
        if before_slip_id is not None and row_id >= before_slip_id:
            continue
        try:
            detail = json.loads(str(row["detail"]))
        except json.JSONDecodeError:
            continue
        if isinstance(detail, dict) and detail.get("market_code") == market_code:
            gross = detail.get("gross_payout", row["payout"])
            if isinstance(gross, int | float):
                total += float(gross)
    return round(total, 2)


def pool_picks_for_slip(conn: sqlite3.Connection, slip_id: int) -> list[sqlite3.Row]:
    """一张池票的逐场选择行（match_seq / fixture_id / selection_code / is_banker）。"""
    return conn.execute(
        """
        SELECT match_seq, fixture_id, selection_code, is_banker
        FROM pool_picks
        WHERE slip_id = ?
        ORDER BY match_seq, selection_code
        """,
        (slip_id,),
    ).fetchall()


def pool_picks_by_slip_ids(
    conn: sqlite3.Connection, slip_ids: Sequence[int]
) -> dict[int, list[sqlite3.Row]]:
    """批量读取多张池票的选择行（列表页防 N+1）。"""
    if not slip_ids:
        return {}
    unique = sorted({int(sid) for sid in slip_ids})
    marks = ",".join("?" for _ in unique)
    rows = conn.execute(
        f"""
        SELECT slip_id, match_seq, fixture_id, selection_code, is_banker
        FROM pool_picks
        WHERE slip_id IN ({marks})
        ORDER BY slip_id, match_seq, selection_code
        """,  # noqa: S608
        unique,
    ).fetchall()
    out: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        out.setdefault(int(row["slip_id"]), []).append(row)
    return out


_EXECUTION_RECEIPT_SELECT = (
    "SELECT id, bet_id, slip_id, outcome, decision_joint_odds, walk_away_floor, "
    "terminal_odds, slippage_odds, slippage_ev_delta, printed_stake_cents, "
    "CASE WHEN printed_stake_cents IS NULL THEN NULL "
    "ELSE ROUND(printed_stake_cents / 100.0, 2) END AS printed_stake, "
    "printed_at, bankroll_delta_cents, "
    "ROUND(bankroll_delta_cents / 100.0, 2) AS bankroll_delta, "
    "note, recorded_at FROM bet_execution_receipts"
)

_EXECUTION_RECEIPTS_DDL = """
CREATE TABLE IF NOT EXISTS bet_execution_receipts (
    id INTEGER PRIMARY KEY,
    bet_id INTEGER NOT NULL UNIQUE REFERENCES bets(id),
    slip_id INTEGER REFERENCES bet_slips(id),
    outcome TEXT NOT NULL CHECK (outcome IN ('purchased', 'aborted_below_floor')),
    decision_joint_odds REAL NOT NULL CHECK (decision_joint_odds > 1),
    walk_away_floor REAL,
    terminal_odds REAL NOT NULL CHECK (terminal_odds > 1),
    slippage_odds REAL NOT NULL,
    slippage_ev_delta REAL,
    printed_stake_cents INTEGER CHECK (
        printed_stake_cents IS NULL OR printed_stake_cents >= 200
    ),
    printed_at TEXT,
    bankroll_delta_cents INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    recorded_at TEXT NOT NULL
) STRICT
"""


def ensure_bet_execution_receipts(conn: sqlite3.Connection) -> None:
    """幂等建表（STRICT append-only 执行回执表，Schema v2）。"""
    conn.execute(_EXECUTION_RECEIPTS_DDL)


def get_execution_receipt(conn: sqlite3.Connection, bet_id: int) -> sqlite3.Row | None:
    """读取单注执行回执；表尚未初始化（只读空库）返回 None。"""
    if not table_exists(conn, "bet_execution_receipts"):
        return None
    return conn.execute(
        f"{_EXECUTION_RECEIPT_SELECT} WHERE bet_id = ?",
        (bet_id,),
    ).fetchone()


def execution_receipts_by_bet_ids(
    conn: sqlite3.Connection, bet_ids: Iterable[int]
) -> dict[int, sqlite3.Row]:
    """批量读取执行回执（避免列表 N+1）；表缺失返回空字典。"""
    ids = sorted({int(bid) for bid in bet_ids})
    if not ids or not table_exists(conn, "bet_execution_receipts"):
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"{_EXECUTION_RECEIPT_SELECT} WHERE bet_id IN ({placeholders})",
        ids,
    ).fetchall()
    return {int(row["bet_id"]): row for row in rows}


def list_execution_receipts(
    conn: sqlite3.Connection, *, limit: int = 100
) -> list[sqlite3.Row]:
    """按记录时刻倒序读取执行回执列表；表缺失返回空列表。"""
    if not table_exists(conn, "bet_execution_receipts"):
        return []
    return conn.execute(
        f"{_EXECUTION_RECEIPT_SELECT} ORDER BY recorded_at DESC, id DESC LIMIT ?",
        (limit,),
    ).fetchall()


@dataclass(frozen=True)
class ExecutionReceiptRecord:
    """待写入的 append-only 执行回执行载荷。"""

    bet_id: int
    slip_id: int | None
    outcome: str
    decision_joint_odds: float
    walk_away_floor: float | None
    terminal_odds: float
    slippage_odds: float
    slippage_ev_delta: float | None
    printed_stake: float | None
    printed_at: str | None
    bankroll_delta: float
    note: str | None
    recorded_at: str


def insert_execution_receipt(
    conn: sqlite3.Connection,
    record: ExecutionReceiptRecord,
) -> sqlite3.Row:
    """插入一条 append-only 执行回执并返回完整行。"""
    cur = conn.execute(
        """
        INSERT INTO bet_execution_receipts (
            bet_id, slip_id, outcome, decision_joint_odds, walk_away_floor,
            terminal_odds, slippage_odds, slippage_ev_delta, printed_stake_cents,
            printed_at, bankroll_delta_cents, note, recorded_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record.bet_id,
            record.slip_id,
            record.outcome,
            record.decision_joint_odds,
            record.walk_away_floor,
            record.terminal_odds,
            record.slippage_odds,
            record.slippage_ev_delta,
            yuan_to_cents_or_none(record.printed_stake),
            record.printed_at,
            yuan_to_cents(record.bankroll_delta),
            record.note,
            record.recorded_at,
        ),
    )
    row = conn.execute(
        f"{_EXECUTION_RECEIPT_SELECT} WHERE id = ?",
        (_insert_id(cur),),
    ).fetchone()
    if row is None:  # pragma: no cover - defensive
        raise RuntimeError("execution receipt vanished after insert")
    return row


def mark_bet_aborted_below_floor(
    conn: sqlite3.Connection, bet_id: int, recorded_at: str
) -> bool:
    """
    将未购建议注归档为 ``void``（跌破红线弃单，零资金事件）。

    仅允许命中 ``purchased = 0 AND decision_stage = 'draft' AND status = 'open'``。
    """
    cur = conn.execute(
        """
        UPDATE bets
        SET status = 'void',
            settled_at = ?,
            payout_cents = 0,
            profit_cents = 0
        WHERE id = ?
          AND purchased = 0
          AND decision_stage = 'draft'
          AND status = 'open'
        """,
        (recorded_at, bet_id),
    )
    return cur.rowcount == 1


# ---------------------------------------------------------------------------
# MD-03: 单场人工研判笔记（workstation.sqlite, RPO=0, append-only, STRICT）
# DDL owned by migrations.py / storage_schemas.py (ADR-0008).
# ---------------------------------------------------------------------------


def insert_fixture_note(
    conn: sqlite3.Connection,
    *,
    fixture_id: int,
    note_kind: str,
    body: str,
    created_at: str,
) -> sqlite3.Row:
    """追加一条单场人工研判笔记（RPO=0，不反向参与任何概率或资格裁决）。"""
    cur = conn.execute(
        """
        INSERT INTO fixture_notes (fixture_id, note_kind, body, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (fixture_id, note_kind, body.strip(), created_at),
    )
    row = conn.execute(
        "SELECT id, fixture_id, note_kind, body, created_at "
        "FROM fixture_notes WHERE id = ?",
        (_insert_id(cur),),
    ).fetchone()
    if row is None:  # pragma: no cover - defensive
        raise RuntimeError("fixture note vanished after insert")
    return row


def list_fixture_notes(
    conn: sqlite3.Connection,
    *,
    fixture_id: int,
    as_of: str | None = None,
) -> list[sqlite3.Row]:
    """按创建时间倒序读取单场人工研判笔记（``as_of`` 给定时严格 PIT 过滤）。"""
    if not table_exists(conn, "fixture_notes"):
        return []
    if as_of is not None:
        return conn.execute(
            """
            SELECT id, fixture_id, note_kind, body, created_at
            FROM fixture_notes
            WHERE fixture_id = ? AND created_at <= ?
            ORDER BY created_at DESC, id DESC
            """,
            (fixture_id, as_of),
        ).fetchall()
    return conn.execute(
        """
        SELECT id, fixture_id, note_kind, body, created_at
        FROM fixture_notes
        WHERE fixture_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (fixture_id,),
    ).fetchall()
