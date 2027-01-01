"""
纸面账户 P&L 聚合面（auto-paper 票 04）：只读派生，不复制结算引擎。

口径来自 prereg B 节（2026-11-11 修订⑦：定论门撤，测量仪定位）：
账户=初始 ¥1000+Σ已结算 P&L；待结算浮仓单列（彩池未开奖组合+未赛
open 注 stake）；EV 实现差（实现 ROI vs 决策 EV 均值，snap_ev_model
口径）为**测量读数**——定论权=历史回放（mining-loop 票 03 人裁：
策略 EV 历史已判，前向永不承担找机会/定论职能）；独立暴露（已结算、
合格、按场独立）<200 只报曲线（小样本描述性标注，非门）。auto-v1 与
人工纸面分列（handoff「不混成一个数字」纪律）。

edge-audit-20261109 票 13 三修（外部审计反例转正）：
- 税后视图复用 tax_on_prize 的**计税组归集**口径（同人+同期+同游戏合并
  后套税函数，2024 年第 12 号公告；竞彩期=票内最晚比赛编号日期）——
  旧逐注口径下同期同游戏两笔 6000 奖金漏税 2400。
- sample_sufficient 分母=独立暴露数（已结算、非 void、按场去重），非
  全部 paper 注数——未结注/同场重复锚不虚增样本充足性。
- CLV 滚动统计按场簇并一（同场多锚先并成场均值再跨场平均），标准误
  为跨场样本标准误——按行独立会虚增同场复制行的证据精度。
- ROI 双栏：等注口径（realized_roi，stake 加权）与按场口径
  （realized_roi_per_match，场 ROI 先并再跨场等权）并列呈现。
shortcut: haircut 面未接（评估侧按 source_era 校准，账户面接 haircut
随首个 haircut 消费票定口径）。
shortcut: 彩池已实现 P&L 尚无写入方（combinations.hit 无 setter，settle
保持待结算）——奖金导入落地时账户面须补 pool 已结算进 bankroll_now。

method-audit 票 10（E-37 读数面增强，判读级）：probe_clv_reading 在
edge_source_faces 均值 z 之外并出 beat rate 双统计量（D-1 符号检验）、
EV retention 仪表（D-2 账面 EV÷实现 CLV，逐月+时距分层）、CLV 赔率带/
时距分层（D-3）与探针 ≥200 触发钩子——晨检项 15 消费，周报/月读层可
零重算复用；不动 E-30 门、不改 edge_source_faces 现有字段（API 契约
零变化）。探针量小期纪律：全部读数只描述不判（E-37 定论权=历史回放）。
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from goalx_backend.betting.auto_strategy import AUTO_V1
from goalx_backend.betting.probes import AUTO_V2
from goalx_backend.betting.tax import tax_on_prize
from goalx_backend.data.fixtures import (
    beijing_business_date,
    get_fixture,
    jingcai_business_dates,
    kickoff_to_utc,
)
from goalx_backend.data.pool import pool_period_meta
from goalx_backend.db import table_exists

INITIAL_BANKROLL = 1000.0  # prereg B：账户=初始 ¥1000+已结算 P&L
# 小样本描述性标注线（票 13 收窄语义；2026-11-11 修订⑦：定论门撤——
# 不再承诺「满 200 即判盈亏」，定论权=历史回放）：独立暴露（已结算、
# 合格、按场独立）<200 只报曲线——非全部 paper 注数
SAMPLE_FLOOR = 200
MANUAL = "manual"
CLV_ROLLING_WINDOW = 50  # CLV 滚动窗=回滚触发器 A 窗（vision 票 03 人裁）
# ---- E-37 探针读数面增强（method-audit 票 10：判读级，不动 E-30 门） ----
#: D-2/D-3 拍点-开球时距桶（分钟，[下界,上界)）。>24h 桶必设——Buchdahl
#: 2026-10：>24h 提前注 EV 几乎全蒸发（低限额存活 28–30%），与 E-09 同向。
KICKOFF_LAG_BUCKETS_MINUTES: tuple[tuple[float, float, str], ...] = (
    (0.0, 120.0, "0-2h"),
    (120.0, 1440.0, "2-24h"),
    (1440.0, math.inf, "24h+"),
)
#: 时距不可算（拍点/开球缺或坏串、负值=PIT 破损）的诚实桶
KICKOFF_LAG_UNKNOWN = "unknown"
#: D-3 赔率带（上界, 标签），按联合赔率分桶（串关=腿赔率积；单关=腿赔率）
ODDS_BAND_EDGES: tuple[tuple[float, str], ...] = (
    (1.50, "1.00-1.50"),
    (2.00, "1.50-2.00"),
    (3.00, "2.00-3.00"),
    (5.00, "3.00-5.00"),
    (math.inf, "5.00+"),
)
#: D-2 三不标注（spec 用户故事 18）：业界比率随限额/时距漂移 28%→75%，
#: 不当常数引用、不外推
RETENTION_CAVEAT = (
    "个人比率、JC 语境自测、不外推：业界 retention 随限额/拍点-开球时距"
    "大幅漂移 28%→75%（Buchdahl 2026-10：低限额存活 28–30%、>24h 提前注"
    "几乎全蒸发）——不当常数引用"
)
#: D-3 措辞防线（spec 用户故事 19）：短赔隐含概率高，beat rate 天然高
BAND_CAVEAT = "短赔 beat rate 天然高≠技能（结构效应）；分带读数只描述不判"


@dataclass(frozen=True)
class StrategyFace:
    """
    一个策略面（auto-v1 或人工纸面）的账户行。

    ROI 双栏（edge-audit 票 13，资金规则一致性）：realized_roi=等注口径
    （Σ利润/Σ注金，stake 加权）；realized_roi_per_match=按场口径（单场注
    先并成场 ROI，再跨场等权平均——「每场固定预算」读法）。跨场串关不属
    按场口径（注金跨场无单一归属），不入其分母分子。
    """

    strategy: str
    bets_n: int
    settled_n: int
    open_n: int
    stake_settled: float
    profit_settled: float
    realized_roi: float | None
    mean_decision_ev: float | None
    ev_realization_gap: float | None
    # 按场口径 ROI（无可归场注=None，与 realized_roi 缺省语义一致）
    realized_roi_per_match: float | None = None
    curve: list[tuple[str, float]] = field(default_factory=list)  # (结算日, 累计)
    max_drawdown: float = 0.0


@dataclass(frozen=True)
class DailyEquityPoint:
    """纸面账户逐业务日净值点（税额严格归属计税组所属业务日，WC-07 / Ex-A6）。"""

    date: str
    pre_tax_pnl: float
    tax_deducted: float
    after_tax_pnl: float
    pre_tax_equity: float
    after_tax_equity: float


@dataclass(frozen=True)
class LiveAttributionFace:
    """真金实盘四步税后归因聚合（恒等式容差 ±¥0.02，WC-07 / Ex-A6）。"""

    theoretical_ev: float
    slippage_delta: float
    clv_delta: float
    tax_total: float
    residual: float
    realized_net_pnl: float
    settled_n: int = 0
    receipts_n: int = 0
    clv_bets_n: int = 0


@dataclass(frozen=True)
class LiveTradingSummaryFace:
    """剔除出入金与 CostLedger 的纯真金交易净值与回撤摘要（WC-07 / Ex-A6）。"""

    trading_net_pnl: float
    trading_max_drawdown: float
    trading_current_drawdown: float
    trading_curve: list[tuple[str, float]]
    attribution: LiveAttributionFace
    trading_after_tax_curve: list[tuple[str, float]] = field(default_factory=list)


@dataclass(frozen=True)
class PaperAccountFace:
    """全账视图：两策略分列 + 全账合计 + 浮仓/分玩法/税后。"""

    initial_bankroll: float
    strategies: list[StrategyFace]
    total_bets_n: int
    total_profit_settled: float
    bankroll_now: float
    sample_sufficient: bool
    # 分母=已结算、合格（非 void）、按场独立的暴露数（票 13；≠total_bets_n）
    independent_exposures_n: int
    floating_stake_fixed: float
    floating_stake_pool: float
    # market/bets_n/profit 三键行（API 层 PerMarketView 收紧类型）
    per_market: list[dict[str, float | int | str]]
    tax_total: float
    profit_after_tax: float
    # 分来源账户行（edge-program 票 01）：edge_source 非空纸面注
    per_edge_source: list[EdgeSourceFace] = field(default_factory=list)
    # 实票滑点与收盘价值（CLV）四步归因实测字段
    slippage_delta_total: float = 0.0
    receipts_n: int = 0
    clv_delta_total: float = 0.0
    clv_bets_n: int = 0
    daily_equity: list[DailyEquityPoint] = field(default_factory=list)


def _paper_attribution(strategy: str) -> str:
    """Keep manual prices in the account even if a client supplied a strategy label."""
    if strategy == MANUAL:
        return "(strategy_version IS NULL OR price_source IS 'manual_research')"
    return "strategy_version = ? AND price_source IS NOT 'manual_research'"


def _strategy_rows(conn: sqlite3.Connection, strategy: str) -> list[sqlite3.Row]:
    where = _paper_attribution(strategy)
    return conn.execute(
        f"""
        SELECT ROUND(b.stake_cents / 100.0, 2) AS stake, b.status,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.settled_at, b.snap_ev_model,
               (SELECT COUNT(*) FROM bet_legs l WHERE l.bet_id = b.id) AS leg_count
        FROM bets b WHERE b.mode = 'paper' AND b.cancelled_at IS NULL AND {where}
        ORDER BY b.settled_at, b.id
        """,  # noqa: S608 — where 为二选一常量
        (strategy,) if strategy != MANUAL else (),
    ).fetchall()


def _curve_and_drawdown(
    rows: list[sqlite3.Row],
) -> tuple[list[tuple[str, float]], float]:
    """按结算日累计（含初始）+ 最大回撤（峰值到谷底，绝对额）。"""
    by_day: dict[str, float] = {}
    for row in rows:
        if row["status"] == "open" or not row["settled_at"]:
            continue
        day = str(row["settled_at"])[:10]
        by_day[day] = by_day.get(day, 0.0) + float(row["profit"] or 0.0)
    curve: list[tuple[str, float]] = []
    running = INITIAL_BANKROLL
    peak = INITIAL_BANKROLL
    drawdown = 0.0
    for day in sorted(by_day):
        running += by_day[day]
        curve.append((day, round(running, 2)))
        peak = max(peak, running)
        drawdown = max(drawdown, peak - running)
    return curve, round(drawdown, 2)


def _roi_per_match(conn: sqlite3.Connection, strategy: str) -> float | None:
    """
    按场口径 ROI：单场注（全部腿同一场）按场并账，场 ROI 跨场等权平均。

    void 不入分母（同等注口径）；多腿跨场串关不属按场口径。
    """
    where = _paper_attribution(strategy)
    rows = conn.execute(
        f"""
        SELECT ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               (SELECT GROUP_CONCAT(DISTINCT l.fixture_id) FROM bet_legs l
                WHERE l.bet_id = b.id) AS fixtures
        FROM bets b
        WHERE b.mode = 'paper' AND b.cancelled_at IS NULL
          AND b.status != 'open' AND b.status != 'void'
          AND {where}
        """,  # noqa: S608 — where 为二选一常量
        (strategy,) if strategy != MANUAL else (),
    ).fetchall()
    by_fixture: dict[int, list[float]] = {}
    stakes: dict[int, float] = {}
    for row in rows:
        raw = row["fixtures"]
        if raw is None:
            continue
        fixture_ids = {int(part) for part in str(raw).split(",")}
        if len(fixture_ids) != 1:
            continue  # 跨场串关无单一场归属
        fid = fixture_ids.pop()
        by_fixture.setdefault(fid, []).append(float(row["profit"] or 0.0))
        stakes[fid] = stakes.get(fid, 0.0) + float(row["stake"])
    rois = [
        sum(profits) / stakes[fid]
        for fid, profits in by_fixture.items()
        if stakes[fid] > 0
    ]
    return sum(rois) / len(rois) if rois else None


def strategy_face(conn: sqlite3.Connection, strategy: str) -> StrategyFace:
    """一个策略面的聚合行（含曲线与回撤；ROI 双栏）。"""
    rows = _strategy_rows(conn, strategy)
    settled = [r for r in rows if r["status"] != "open"]
    # ROI 分母剔除 void（退款非投注结果，correctness F2）；partial=更正真实结果保留
    stake_settled = sum(float(r["stake"]) for r in settled if r["status"] != "void")
    profit = sum(float(r["profit"] or 0.0) for r in settled)
    evs = [float(r["snap_ev_model"]) for r in settled if r["snap_ev_model"] is not None]
    realized_roi = profit / stake_settled if stake_settled else None
    mean_ev = sum(evs) / len(evs) if evs else None
    roi_per_match = _roi_per_match(conn, strategy)
    curve, drawdown = _curve_and_drawdown(rows)
    return StrategyFace(
        strategy=strategy,
        bets_n=len(rows),
        settled_n=len(settled),
        open_n=len(rows) - len(settled),
        stake_settled=round(stake_settled, 2),
        profit_settled=round(profit, 2),
        realized_roi=round(realized_roi, 4) if realized_roi is not None else None,
        mean_decision_ev=round(mean_ev, 4) if mean_ev is not None else None,
        ev_realization_gap=(
            round(realized_roi - mean_ev, 4)
            if realized_roi is not None and mean_ev is not None
            else None
        ),
        realized_roi_per_match=(
            round(roi_per_match, 4) if roi_per_match is not None else None
        ),
        curve=curve,
        max_drawdown=drawdown,
    )


def _settled_paper_pool_slips(
    conn: sqlite3.Connection,
) -> list[tuple[int, str, float, float, float, str | None, str, str | None]]:
    """读取已结算纸面池票 (slip_id, status, stake, gross, profit, at, game, pno)。"""
    rows = conn.execute(
        """
        SELECT s.id AS slip_id, s.pool_period_id, s.pool_market_code,
               st.status,
               ROUND(st.stake_cents / 100.0, 2) AS stake,
               ROUND(st.payout_cents / 100.0, 2) AS payout,
               st.detail, st.computed_at AS settled_at
        FROM bet_slips s
        JOIN settlements st ON st.slip_id = s.id
        WHERE st.bet_id IS NULL AND s.mode = 'paper'
        ORDER BY st.computed_at, s.id
        """
    ).fetchall()
    if not rows:
        return []
    pids = sorted(
        {int(r["pool_period_id"]) for r in rows if r["pool_period_id"] is not None}
    )
    pmeta = pool_period_meta(conn, pids) if pids else {}
    out: list[tuple[int, str, float, float, float, str | None, str, str | None]] = []
    for row in rows:
        slip_id = int(row["slip_id"])
        status = str(row["status"])
        stake = float(row["stake"] or 0.0)
        detail: dict[str, object] = {}
        if row["detail"]:
            try:
                parsed = json.loads(str(row["detail"]))
                if isinstance(parsed, dict):
                    detail = parsed
            except json.JSONDecodeError:
                detail = {}
        gross_raw = detail.get("gross_payout", row["payout"])
        gross = float(gross_raw) if isinstance(gross_raw, int | float) else 0.0
        pre_tax_profit = 0.0 if status == "void" else round(gross - stake, 2)
        pid = row["pool_period_id"]
        meta = pmeta.get(int(pid)) if pid is not None else None
        mkt = str(
            detail.get("market_code")
            or row["pool_market_code"]
            or (meta[0] if meta else "")
        ).strip()
        pno_raw = detail.get("period_no") or (meta[1] if meta else None)
        pno = str(pno_raw) if pno_raw else None
        game = f"pool:{mkt}" if mkt else f"pool-slip:{slip_id}"
        settled_at = str(row["settled_at"]) if row["settled_at"] is not None else None
        out.append(
            (slip_id, status, stake, gross, pre_tax_profit, settled_at, game, pno)
        )
    return out


def _per_market(conn: sqlite3.Connection) -> list[dict[str, float | int | str]]:
    """分玩法盈亏：单腿注=其玩法；多腿=parlay；彩池票=pool（组合面）。"""
    rows = conn.execute(
        """
        SELECT b.id,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.status,
               (SELECT COUNT(*) FROM bet_legs l WHERE l.bet_id = b.id) AS leg_count,
               (SELECT l.market_code FROM bet_legs l WHERE l.bet_id = b.id LIMIT 1)
                   AS first_market
        FROM bets b WHERE b.mode = 'paper' AND b.cancelled_at IS NULL
        """
    ).fetchall()
    pool_rows = conn.execute(
        """
        SELECT ROUND(COALESCE(SUM(c.stake_cents), 0) / 100.0, 2) AS stake
        FROM combinations c
        JOIN bet_slips s ON s.id = c.slip_id
        WHERE c.hit IS NULL AND c.quarantine_reason IS NULL
          AND NOT EXISTS (SELECT 1 FROM settlements st WHERE st.slip_id = s.id)
        """
    ).fetchone()
    agg: dict[str, dict[str, float | int | str]] = {}
    for row in rows:
        if row["status"] == "open":
            continue
        market = (
            "parlay" if int(row["leg_count"]) > 1 else str(row["first_market"] or "?")
        )
        bucket = agg.setdefault(market, {"market": market, "bets_n": 0, "profit": 0.0})
        bucket["bets_n"] = int(bucket["bets_n"]) + 1
        bucket["profit"] = round(
            float(bucket["profit"]) + float(row["profit"] or 0.0), 2
        )
    for _sid, _st, _sk, _gr, pre_profit, _at, _gm, _pno in _settled_paper_pool_slips(
        conn
    ):
        bucket = agg.setdefault("pool", {"market": "pool", "bets_n": 0, "profit": 0.0})
        bucket["bets_n"] = int(bucket["bets_n"]) + 1
        bucket["profit"] = round(float(bucket["profit"]) + pre_profit, 2)
    pool_open_stake = float(pool_rows["stake"] or 0.0)
    if pool_open_stake > 0:
        agg.setdefault("pool", {"market": "pool", "bets_n": 0, "profit": 0.0})
    return sorted(agg.values(), key=lambda item: str(item["market"]))


def _floating(conn: sqlite3.Connection) -> tuple[float, float]:
    """待结算浮仓：open 注 stake + 彩池未开奖组合 stake。"""
    fixed = conn.execute(
        """
        SELECT ROUND(COALESCE(SUM(stake_cents), 0) / 100.0, 2) AS s FROM bets
        WHERE mode = 'paper' AND status = 'open' AND cancelled_at IS NULL
        """
    ).fetchone()
    pool = conn.execute(
        """
        SELECT ROUND(COALESCE(SUM(c.stake_cents), 0) / 100.0, 2) AS s
        FROM combinations c
        JOIN bet_slips s ON s.id = c.slip_id
        WHERE c.hit IS NULL AND c.quarantine_reason IS NULL
          AND NOT EXISTS (SELECT 1 FROM settlements st WHERE st.slip_id = s.id)
        """
    ).fetchone()
    return round(float(fixed["s"] or 0.0), 2), round(float(pool["s"] or 0.0), 2)


def _after_tax(ctx: dict[int, _SettledBetCtx]) -> tuple[float, float]:
    """
    税后已实现（edge-audit 票 13）：同人+同期+同游戏奖金归集计税。

    2024 年第 12 号公告：同一人同一期同一游戏的中奖收入合并为一次中奖
    收入（≤1 万免、超限全额 20%，复用 tax_on_prize）。竞彩期=票内最晚
    比赛编号日期；池票按（池游戏, 期号）归集；无期次信息的注保守自成
    一计税组（不与他注合并）。纸面面以系统自身为单一纳税人（tax.py
    边界(2) 假设）。返回 (税额合计, 税后净利)。
    """
    prizes: dict[tuple[str, str], float] = {}
    for bet_id, bet in ctx.items():
        if bet.status != "won":
            continue
        key = (bet.game, bet.period or f"bet:{bet_id}")
        prizes[key] = prizes.get(key, 0.0) + float(bet.payout or 0.0)
    tax_total = sum(tax_on_prize(prize)[0] for prize in prizes.values())
    net_profit = -tax_total
    for bet in ctx.values():
        if bet.status == "void":
            continue  # 退款非投注结果（同账户面口径）
        if bet.status == "won":
            net_profit += float(bet.payout or 0.0)
        net_profit -= bet.stake
    return round(tax_total, 2), round(net_profit, 2)


@dataclass(frozen=True)
class _SettledBetCtx:
    """已结算纸面注的归集上下文（税期归集/独立暴露分母共用，票 13）。"""

    status: str
    stake: float
    payout: float | None
    profit: float
    settled_at: str | None
    # 计税组两键（同人=纸面单一纳税人假设）：游戏与期次
    game: str  # 固定="jc"；池="pool:<market>"（缺期次面="pool-slip:<id>"）
    period: str | None  # 竞彩=票内最晚编号业务日；池=期号；缺=None
    fixtures: frozenset[int]  # 票内场次集（按场独立暴露/按场 ROI 的聚类键）


def _settled_bet_context(conn: sqlite3.Connection) -> dict[int, _SettledBetCtx]:
    """已结算（含 void，剔除作废草稿）纸面注 → {bet_id: 归集上下文}（只读）。"""
    bets = conn.execute(
        """
        SELECT b.id, b.status,
               ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.payout_cents / 100.0, 2) AS payout,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.settled_at,
               b.market_kind, b.slip_id
        FROM bets b
        WHERE b.mode = 'paper' AND b.status != 'open' AND b.cancelled_at IS NULL
        ORDER BY b.settled_at, b.id
        """
    ).fetchall()
    pool_slips = _settled_paper_pool_slips(conn)
    if not bets and not pool_slips:
        return {}
    legs: dict[int, set[int]] = {}
    for leg in conn.execute(
        """
        SELECT l.bet_id, l.fixture_id FROM bet_legs l
        JOIN bets b ON b.id = l.bet_id
        WHERE b.mode = 'paper' AND b.status != 'open' AND b.cancelled_at IS NULL
        """
    ):
        legs.setdefault(int(leg["bet_id"]), set()).add(int(leg["fixture_id"]))
    jc_dates = jingcai_business_dates(
        conn, sorted({fid for fids in legs.values() for fid in fids})
    )
    slip_periods = {
        int(row["slip_id"]): int(row["pid"])
        for row in conn.execute(
            """
            SELECT id AS slip_id, pool_period_id AS pid
            FROM bet_slips WHERE pool_period_id IS NOT NULL
            """
        )
    }
    period_meta = pool_period_meta(conn, sorted(set(slip_periods.values())))
    pool_rows = {
        slip_id: period_meta[pid]
        for slip_id, pid in slip_periods.items()
        if pid in period_meta
    }
    context: dict[int, _SettledBetCtx] = {}
    for row in bets:
        bet_id = int(row["id"])
        market_kind = str(row["market_kind"])
        fixtures = frozenset(legs.get(bet_id, ()))
        if market_kind == "pool":
            slip_id = row["slip_id"]
            pool_meta = pool_rows.get(int(slip_id)) if slip_id is not None else None
            if pool_meta is not None:
                game = f"pool:{pool_meta[0]}"
                period = pool_meta[1]
            else:  # 无期次面：保守自成一计税组（绝不与他注合并）
                game = f"pool-bet:{bet_id}"
                period = None
        else:
            game = "jc"  # 竞彩足球单场竞猜=同一游戏（系统仅足球面）
            period = max(
                (jc_dates[fid] for fid in fixtures if fid in jc_dates), default=None
            )
        context[bet_id] = _SettledBetCtx(
            status=str(row["status"]),
            stake=float(row["stake"]),
            payout=None if row["payout"] is None else float(row["payout"]),
            profit=float(row["profit"] or 0.0),
            settled_at=(
                str(row["settled_at"]) if row["settled_at"] is not None else None
            ),
            game=game,
            period=period,
            fixtures=fixtures,
        )
    for (
        slip_id,
        p_status,
        p_stake,
        p_gross,
        p_profit,
        p_settled_at,
        p_game,
        p_period,
    ) in pool_slips:
        context[-slip_id] = _SettledBetCtx(
            status=p_status,
            stake=p_stake,
            payout=p_gross,
            profit=p_profit,
            settled_at=p_settled_at,
            game=p_game,
            period=p_period,
            fixtures=frozenset(),
        )
    return context


def _bet_business_day(bet: _SettledBetCtx) -> str | None:
    """计税组/纸面日桶业务日：竞彩优先取最晚比赛编号业务日，否则回退结算北京业务日。"""
    if bet.game == "jc" and bet.period is not None:
        return bet.period
    if bet.settled_at:
        try:
            return beijing_business_date(datetime.fromisoformat(bet.settled_at))
        except ValueError:
            return bet.settled_at[:10]
    return None


def _build_daily_equity(
    ctx: dict[int, _SettledBetCtx],
) -> list[DailyEquityPoint]:
    """按计税组所属业务日归集税前盈亏与税额，消除末日一次性扣税断崖（WC-07）。"""
    if not ctx:
        return []
    pre_tax_by_day: dict[str, float] = {}
    group_prizes: dict[tuple[str, str], float] = {}
    group_day: dict[tuple[str, str], str] = {}

    for bet_id, bet in ctx.items():
        day = _bet_business_day(bet)
        if day is None:
            continue
        pre_tax_by_day[day] = pre_tax_by_day.get(day, 0.0) + bet.profit
        key = (bet.game, bet.period or f"bet:{bet_id}")
        prev_day = group_day.get(key)
        if prev_day is None or day > prev_day:
            group_day[key] = day
        if bet.status == "won":
            group_prizes[key] = group_prizes.get(key, 0.0) + float(bet.payout or 0.0)

    tax_by_day: dict[str, float] = {}
    for key, prize in group_prizes.items():
        tax_val = tax_on_prize(prize)[0]
        if tax_val > 0 and key in group_day:
            gday = group_day[key]
            tax_by_day[gday] = tax_by_day.get(gday, 0.0) + tax_val

    all_days = sorted(set(pre_tax_by_day) | set(tax_by_day))
    pre_running = INITIAL_BANKROLL
    after_running = INITIAL_BANKROLL
    points: list[DailyEquityPoint] = []
    for day in all_days:
        pre_pnl = round(pre_tax_by_day.get(day, 0.0), 2)
        tax_ded = round(tax_by_day.get(day, 0.0), 2)
        after_pnl = round(pre_pnl - tax_ded, 2)
        pre_running = round(pre_running + pre_pnl, 2)
        after_running = round(after_running + after_pnl, 2)
        points.append(
            DailyEquityPoint(
                date=day,
                pre_tax_pnl=pre_pnl,
                tax_deducted=tax_ded,
                after_tax_pnl=after_pnl,
                pre_tax_equity=pre_running,
                after_tax_equity=after_running,
            )
        )
    return points


def compute_trading_pnl_curve(
    daily_pnls: Sequence[tuple[str, float]],
) -> tuple[list[tuple[str, float]], float, float, float]:
    """
    纯交易累计净盈亏曲线与回撤（严格剔除出入金与期间成本，WC-07 / Ex-A6）。

    返回 ``(curve, trading_net_pnl, max_drawdown, current_drawdown)``。
    """
    if not daily_pnls:
        return [], 0.0, 0.0, 0.0
    by_day: dict[str, float] = {}
    for day, pnl in daily_pnls:
        by_day[day] = by_day.get(day, 0.0) + float(pnl)
    running = 0.0
    peak = 0.0
    max_dd = 0.0
    curve: list[tuple[str, float]] = []
    for day in sorted(by_day):
        running = round(running + by_day[day], 2) + 0.0
        curve.append((day, running))
        peak = max(peak, running)
        max_dd = max(max_dd, peak - running)
    cur_dd = round(max(0.0, peak - running), 2) + 0.0
    return curve, running, round(max_dd, 2) + 0.0, cur_dd


def _load_live_bet_legs_meta(
    conn: sqlite3.Connection, bet_ids: list[int]
) -> tuple[dict[int, set[int]], dict[int, float], dict[int, str]]:
    marks = ",".join("?" for _ in bet_ids)
    legs_by_bet: dict[int, set[int]] = {}
    joint_by_bet: dict[int, float] = {}
    for leg in conn.execute(
        f"""
        SELECT bet_id, fixture_id, COALESCE(actual_odds, locked_odds) AS eff_odds
        FROM bet_legs WHERE bet_id IN ({marks})
        """,  # noqa: S608
        bet_ids,
    ).fetchall():
        bid = int(leg["bet_id"])
        legs_by_bet.setdefault(bid, set()).add(int(leg["fixture_id"]))
        joint_by_bet[bid] = joint_by_bet.get(bid, 1.0) * float(leg["eff_odds"])
    jc_dates = jingcai_business_dates(
        conn, sorted({fid for fids in legs_by_bet.values() for fid in fids})
    )
    return legs_by_bet, joint_by_bet, jc_dates


def _live_slippage_summary(
    conn: sqlite3.Connection, bet_ids: list[int]
) -> tuple[float, int]:
    if not table_exists(conn, "bet_execution_receipts"):
        return 0.0, 0
    marks = ",".join("?" for _ in bet_ids)
    r_rows = conn.execute(
        f"""
        SELECT ROUND(
            COALESCE(b.actual_stake_cents, b.stake_cents) / 100.0, 2
        ) AS eff_stake,
               r.decision_joint_odds, r.terminal_odds, r.slippage_ev_delta
        FROM bets b
        JOIN bet_execution_receipts r ON r.bet_id = b.id
        WHERE b.id IN ({marks})
          AND b.status IN ('won', 'lost')
          AND r.outcome = 'purchased'
        """,  # noqa: S608
        bet_ids,
    ).fetchall()
    slippage_total = 0.0
    for r_row in r_rows:
        stake_val = float(r_row["eff_stake"] or 0.0)
        if r_row["slippage_ev_delta"] is not None:
            slippage_total += float(r_row["slippage_ev_delta"]) * stake_val
        else:
            dec_odds = float(r_row["decision_joint_odds"] or 0.0)
            term_odds = float(r_row["terminal_odds"] or 0.0)
            if dec_odds > 0.0:
                slippage_total += ((term_odds - dec_odds) / dec_odds) * stake_val
    return slippage_total, len(r_rows)


def _row_ev_and_clv_delta(
    row: sqlite3.Row, eff_stake: float, joint_odds: float
) -> tuple[float, float, int]:
    ev_raw = (
        row["snap_ev_consensus"]
        if row["snap_ev_consensus"] is not None
        else row["snap_ev_model"]
    )
    ev_delta = float(ev_raw) * eff_stake if ev_raw is not None else 0.0
    if row["clv"] is not None:
        return ev_delta, float(row["clv"]) * joint_odds * eff_stake, 1
    return ev_delta, 0.0, 0


def live_trading_and_attribution_face(
    conn: sqlite3.Connection,
) -> LiveTradingSummaryFace:
    """真金实盘纯交易净盈亏、回撤曲线与四步税后归因瀑布（WC-07 / Ex-A6）。"""
    rows = conn.execute(
        """
        SELECT b.id, b.status,
               ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.actual_stake_cents / 100.0, 2) AS actual_stake,
               ROUND(b.payout_cents / 100.0, 2) AS payout,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.settled_at, b.clv, b.snap_ev_consensus, b.snap_ev_model
        FROM bets b
        WHERE b.mode = 'live'
          AND b.cancelled_at IS NULL
          AND b.status != 'open'
          AND b.settled_at IS NOT NULL
          AND (b.purchased = 1 OR b.decision_stage = 'purchased_live')
        ORDER BY b.settled_at, b.id
        """
    ).fetchall()
    if not rows:
        return LiveTradingSummaryFace(
            trading_net_pnl=0.0,
            trading_max_drawdown=0.0,
            trading_current_drawdown=0.0,
            trading_curve=[],
            attribution=LiveAttributionFace(
                theoretical_ev=0.0,
                slippage_delta=0.0,
                clv_delta=0.0,
                tax_total=0.0,
                residual=0.0,
                realized_net_pnl=0.0,
            ),
        )

    bet_ids = [int(r["id"]) for r in rows]
    legs_by_bet, joint_by_bet, jc_dates = _load_live_bet_legs_meta(conn, bet_ids)

    pre_tax_entries: list[tuple[str, float]] = []
    prizes_by_group: dict[tuple[str, str], float] = {}
    group_day: dict[tuple[str, str], str] = {}
    theoretical_ev = 0.0
    clv_total = 0.0
    clv_bets_n = 0

    for row in rows:
        bid = int(row["id"])
        status = str(row["status"])
        eff_stake = float(
            row["actual_stake"] if row["actual_stake"] is not None else row["stake"]
        )
        profit = float(row["profit"] or 0.0)
        fids = legs_by_bet.get(bid, set())
        period = max((jc_dates[fid] for fid in fids if fid in jc_dates), default=None)
        s_day = period or beijing_business_date(
            datetime.fromisoformat(str(row["settled_at"]))
        )
        pre_tax_entries.append((s_day, profit))
        gkey = ("jc", period or f"bet:{bid}")
        prev_gday = group_day.get(gkey)
        if prev_gday is None or s_day > prev_gday:
            group_day[gkey] = s_day

        if status == "won":
            prizes_by_group[gkey] = prizes_by_group.get(gkey, 0.0) + float(
                row["payout"] or 0.0
            )
        if status in ("won", "lost"):
            ev_d, clv_d_row, clv_inc = _row_ev_and_clv_delta(
                row, eff_stake, joint_by_bet.get(bid, 1.0)
            )
            theoretical_ev += ev_d
            clv_total += clv_d_row
            clv_bets_n += clv_inc

    tax_by_day: dict[str, float] = {}
    for gkey, prize in prizes_by_group.items():
        tax_val = tax_on_prize(prize)[0]
        if tax_val > 0 and gkey in group_day:
            gday = group_day[gkey]
            tax_by_day[gday] = tax_by_day.get(gday, 0.0) + tax_val

    after_tax_entries: list[tuple[str, float]] = list(pre_tax_entries)
    for gday, tax_ded in tax_by_day.items():
        after_tax_entries.append((gday, -tax_ded))

    slippage_total, receipts_n = _live_slippage_summary(conn, bet_ids)
    curve, pre_tax_net, _, _ = compute_trading_pnl_curve(pre_tax_entries)
    after_curve, after_tax_net, max_dd, cur_dd = compute_trading_pnl_curve(
        after_tax_entries
    )
    tax_total = round(
        sum(tax_on_prize(prize)[0] for prize in prizes_by_group.values()), 2
    )
    realized_net_pnl = round(pre_tax_net - tax_total, 2) + 0.0
    t_ev = round(theoretical_ev, 2) + 0.0
    slip_d = round(slippage_total, 2) + 0.0
    clv_d = round(clv_total, 2) + 0.0
    residual = round(realized_net_pnl - (t_ev + slip_d + clv_d - tax_total), 2) + 0.0

    return LiveTradingSummaryFace(
        trading_net_pnl=after_tax_net,
        trading_max_drawdown=max_dd,
        trading_current_drawdown=cur_dd,
        trading_curve=curve,
        trading_after_tax_curve=after_curve,
        attribution=LiveAttributionFace(
            theoretical_ev=t_ev,
            slippage_delta=slip_d,
            clv_delta=clv_d,
            tax_total=tax_total,
            residual=residual,
            realized_net_pnl=realized_net_pnl,
            settled_n=len(rows),
            receipts_n=receipts_n,
            clv_bets_n=clv_bets_n,
        ),
    )


def _slippage_and_clv_totals(
    conn: sqlite3.Connection,
) -> tuple[float, int, float, int]:
    """Compute realized shop slippage and closing-line value CNY deltas."""
    slippage_total = 0.0
    receipts_n = 0
    if table_exists(conn, "bet_execution_receipts"):
        rows = conn.execute(
            """
            SELECT ROUND(b.stake_cents / 100.0, 2) AS stake,
                   r.decision_joint_odds, r.terminal_odds,
                   r.slippage_ev_delta
            FROM bets b
            JOIN bet_execution_receipts r ON r.bet_id = b.id
            WHERE b.mode = 'paper'
              AND b.status IN ('won', 'lost')
              AND r.outcome = 'purchased'
            """
        ).fetchall()
        for row in rows:
            stake = float(row["stake"] or 0.0)
            ev_d = row["slippage_ev_delta"]
            if ev_d is not None:
                slippage_total += float(ev_d) * stake
            else:
                dec_odds = float(row["decision_joint_odds"] or 0.0)
                term_odds = float(row["terminal_odds"] or 0.0)
                if dec_odds > 0.0:
                    slippage_total += ((term_odds - dec_odds) / dec_odds) * stake
            receipts_n += 1

    clv_total = 0.0
    clv_bets_n = 0
    clv_rows = conn.execute(
        """
        SELECT b.id, ROUND(b.stake_cents / 100.0, 2) AS stake, b.clv
        FROM bets b
        WHERE b.mode = 'paper'
          AND b.status IN ('won', 'lost')
          AND b.clv IS NOT NULL
        """
    ).fetchall()
    if clv_rows:
        bet_ids = [int(r["id"]) for r in clv_rows]
        placeholders = ",".join("?" for _ in bet_ids)
        joint_by_bet: dict[int, float] = {}
        for leg in conn.execute(
            f"SELECT bet_id, locked_odds FROM bet_legs "  # noqa: S608
            f"WHERE bet_id IN ({placeholders})",
            bet_ids,
        ).fetchall():
            bid = int(leg["bet_id"])
            joint_by_bet[bid] = joint_by_bet.get(bid, 1.0) * float(leg["locked_odds"])
        for row in clv_rows:
            bid = int(row["id"])
            stake = float(row["stake"] or 0.0)
            clv_val = float(row["clv"])
            joint_odds = joint_by_bet.get(bid, 1.0)
            clv_total += clv_val * joint_odds * stake
            clv_bets_n += 1

    return (
        round(slippage_total, 2),
        receipts_n,
        round(clv_total, 2),
        clv_bets_n,
    )


def paper_account_face(conn: sqlite3.Connection) -> PaperAccountFace:
    """全账视图（票 04 交付 1 的读面单源）。"""
    faces = [strategy_face(conn, AUTO_V1), strategy_face(conn, MANUAL)]
    # correctness F1：开放策略集——非 auto-v1 的具名策略（未来 auto-v2/exp-*）
    # 显式成面，不静默从账户消失（prereg 账户=初始+Σ已结算 P&L 不漏项）
    named = {
        str(row["strategy_version"])
        for row in conn.execute(
            """
            SELECT DISTINCT strategy_version FROM bets
            WHERE mode = "paper" AND cancelled_at IS NULL
              AND strategy_version IS NOT NULL
              AND price_source IS NOT 'manual_research'
            """
        )
    }
    faces.extend(strategy_face(conn, name) for name in sorted(named - {AUTO_V1}))
    total_bets = sum(f.bets_n for f in faces)
    pool_pre_tax_profit = sum(
        p_profit for _, _, _, _, p_profit, _, _, _ in _settled_paper_pool_slips(conn)
    )
    total_profit = round(sum(f.profit_settled for f in faces) + pool_pre_tax_profit, 2)
    floating_fixed, floating_pool = _floating(conn)
    settled_ctx = _settled_bet_context(conn)
    tax_total, after_tax = _after_tax(settled_ctx)
    daily_equity = _build_daily_equity(settled_ctx)
    # 分母收窄（票 13）：已结算、合格（非 void 退款）、按场独立的暴露数——
    # 未结注与同场多锚不虚增「样本充足」（prereg 判读规则的独立暴露语义）。
    # partial（赛果更正回待开，correctness F1）非最终结算，不入分母
    exposures = len(
        {
            fid
            for bet in settled_ctx.values()
            if bet.status in ("won", "lost")
            for fid in bet.fixtures
        }
    )
    slippage_total, receipts_n, clv_total, clv_bets_n = _slippage_and_clv_totals(conn)
    return PaperAccountFace(
        initial_bankroll=INITIAL_BANKROLL,
        strategies=faces,
        total_bets_n=total_bets,
        total_profit_settled=total_profit,
        bankroll_now=round(INITIAL_BANKROLL + total_profit, 2),
        sample_sufficient=exposures >= SAMPLE_FLOOR,
        independent_exposures_n=exposures,
        floating_stake_fixed=floating_fixed,
        floating_stake_pool=floating_pool,
        per_market=_per_market(conn),
        per_edge_source=edge_source_faces(conn),
        tax_total=tax_total,
        profit_after_tax=after_tax,
        slippage_delta_total=slippage_total,
        receipts_n=receipts_n,
        clv_delta_total=clv_total,
        clv_bets_n=clv_bets_n,
        daily_equity=daily_equity,
    )


@dataclass(frozen=True)
class EdgeSourceFace:
    """
    一个边缘来源的账户行（edge-program 票 01：分来源 P&L + CLV 滚动）。

    clv_* 只统计已结算且 clv 非空行；clv_n=注行数。均值与标准误按场簇
    并一（edge-audit 票 13）：同场多锚先并成场均值，再跨场平均——按行
    独立会把同场复制行当独立证据，精度虚增。last50=按结算序最近
    CLV_ROLLING_WINDOW 注行（回滚触发器 A 窗）并一后统计；se=跨场样本
    标准误（<2 场 None）——持续正值=六步门第③步证据。
    """

    source: str
    bets_n: int
    settled_n: int
    stake_settled: float
    profit_settled: float
    clv_n: int
    clv_mean: float | None
    clv_mean_last50: float | None
    clv_se_last50: float | None


@dataclass
class _SourceAcc:
    """来源级累计器（可变）；EdgeSourceFace 的字段由此归约。"""

    bets_n: int = 0
    settled_n: int = 0
    stake: float = 0.0
    profit: float = 0.0
    # (场簇键, clv)：注=其票内场次集（单场注=该场；同场次集的串关注彼此
    # 相关故共簇）；无腿注自成簇（bet id）
    clvs: list[tuple[tuple[int, ...], float]] = field(default_factory=list)


def _clustered_clv_stats(
    clvs: list[tuple[tuple[int, ...], float]],
) -> tuple[float | None, float | None]:
    """
    CLV 按场簇并一统计：同簇均值→跨簇（场）均值与跨场标准误。

    依赖结构口径（票 13）：一场=一个独立证据单位。不足两场无标准误
    （诚实 None，不退化为按行独立）。
    """
    if not clvs:
        return None, None
    by_cluster: dict[tuple[int, ...], list[float]] = {}
    for cluster_key, value in clvs:
        by_cluster.setdefault(cluster_key, []).append(value)
    cluster_means = [sum(values) / len(values) for values in by_cluster.values()]
    mean = sum(cluster_means) / len(cluster_means)
    if len(cluster_means) > 1:
        var = sum((m - mean) ** 2 for m in cluster_means) / (len(cluster_means) - 1)
        se = (var / len(cluster_means)) ** 0.5
    else:
        se = None
    return mean, se


def edge_source_faces(conn: sqlite3.Connection) -> list[EdgeSourceFace]:
    """分来源聚合（只读派生）：edge_source 非空的纸面注按来源成行。"""
    rows = conn.execute(
        """
        SELECT b.id, b.edge_source AS source, b.status,
               ROUND(b.stake_cents / 100.0, 2) AS stake,
               ROUND(b.profit_cents / 100.0, 2) AS profit,
               b.clv,
               (SELECT GROUP_CONCAT(DISTINCT l.fixture_id) FROM bet_legs l
                WHERE l.bet_id = b.id) AS fixtures
        FROM bets b
        WHERE b.mode = 'paper' AND b.cancelled_at IS NULL AND b.edge_source IS NOT NULL
        ORDER BY b.settled_at, b.id
        """
    ).fetchall()
    acc: dict[str, _SourceAcc] = {}
    for row in rows:
        entry = acc.setdefault(str(row["source"]), _SourceAcc())
        entry.bets_n += 1
        status = str(row["status"])
        if status == "open":
            continue
        entry.settled_n += 1
        if status != "void":  # void 退款非投注结果，不入 stake 分母（同账户面口径）
            entry.stake = round(entry.stake + float(row["stake"]), 2)
        entry.profit = round(entry.profit + float(row["profit"] or 0.0), 2)
        if row["clv"] is not None:
            raw = row["fixtures"]
            # shortcut: 聚类键=票内场次集合精确相等，非按场归属（单关(A)与
            # 串关(A,B)共享 A 仍算两簇）；当前唯一写入方 auto-v2 探针=单腿+
            # 每场至多一注（修订①），前提成立。当探针下串关或 v1 注打
            # edge_source 标签时升级为按场归属聚类（correctness F2）
            cluster_key = (
                (int(row["id"]),)
                if raw is None
                else tuple(sorted(int(part) for part in str(raw).split(",")))
            )
            entry.clvs.append((cluster_key, float(row["clv"])))
    faces: list[EdgeSourceFace] = []
    for source, entry in sorted(acc.items()):
        mean, _ = _clustered_clv_stats(entry.clvs)
        mean50, se50 = _clustered_clv_stats(entry.clvs[-CLV_ROLLING_WINDOW:])
        faces.append(
            EdgeSourceFace(
                source=source,
                bets_n=entry.bets_n,
                settled_n=entry.settled_n,
                stake_settled=entry.stake,
                profit_settled=entry.profit,
                clv_n=len(entry.clvs),
                clv_mean=round(mean, 6) if mean is not None else None,
                clv_mean_last50=round(mean50, 6) if mean50 is not None else None,
                clv_se_last50=round(se50, 6) if se50 is not None else None,
            )
        )
    return faces


@dataclass(frozen=True)
class ClvBeatFace:
    """
    D-1 一面（全仪器或一来源）的缩数 beat 读数（method-audit 票 10）。

    beat=票级 CLV>0（概率域，与 edge_source_faces 均值 z 同读数族）；
    beat_rate=beats/n（n=clv 非空已结算行，含恰零平局）；ties=恰零平局
    数（sign 检验分母=n−ties，(beats,n,sign_p) 由公开面可复算）；
    sign_p=对 50/50 的两侧精确符号检验（平局剔除教科书口径；全平局
    n−ties=0 → None 渲染 n/a）——对少数大 CLV 注不敏感，26 注级小样本
    即可判读（Buchdahl 惯例）。描述性读数，非门。
    """

    source: str
    n: int
    beats: int
    ties: int
    beat_rate: float | None
    sign_p: float | None


@dataclass(frozen=True)
class RetentionFace:
    """
    D-2 一月的 EV retention 仪表（全距读数=reading.retention_overall）。

    retention=Σclv/Σev（比率估计，非逐注比率均值）；分母≤0=None（账面
    EV 全非正时不造无意义比率）。n=clv 与 snap_ev_model 双全行——缺 EV
    快照的行不入 retention 面（mean_ev/mean_clv 同分母）。
    """

    month: str
    n: int
    mean_ev: float | None
    mean_clv: float | None
    retention: float | None


@dataclass(frozen=True)
class ClvStratumFace:
    """
    D-3 一层（赔率带/时距桶）的描述性读数。

    无检验统计量——分层×检验=新增多重比较面，读数面不开（S2 先例：
    只留观测不进发现门）。n=该层 CLV 读数行；retention 仅时距层带（D-2
    分层口径），其分母（clv+EV 双全行）可能小于 n——retention_n 显式
    暴露分母（correctness F2：分母不可见=巨大比率不可判读）；赔率带
    retention 恒 None（D-3 只报 CLV 面）。
    """

    label: str
    n: int
    beats: int
    beat_rate: float | None
    mean_clv: float | None
    retention: float | None
    retention_n: int | None = None


@dataclass(frozen=True)
class ProbeClvReading:
    """
    E-37 探针 CLV 读数面（method-audit 票 10：判读级增强，不动 E-30 门）。

    人口=已结算 auto 纸面固定注（mode=paper ∧ strategy_version 非空 ∧
    status!='open'，与 backfill_bet_clv/edge_source_faces 同族口径；彩池
    探针无 CLV 仪器面不入）。探针量小期纪律：全部只描述不判（E-37 定论
    权=历史回放），措辞红线见 RETENTION_CAVEAT/BAND_CAVEAT。
    """

    probe_n: int
    anchored_n: int
    all_face: ClvBeatFace
    sources: list[ClvBeatFace]
    monthly_retention: list[RetentionFace]
    by_odds_band: list[ClvStratumFace]
    by_kickoff_lag: list[ClvStratumFace]
    retention_overall: float | None
    #: retention 全距分母（clv+EV 双全行数；correctness F2 分母可见）
    retention_n: int
    trigger_note: str
    retention_caveat: str = RETENTION_CAVEAT
    band_caveat: str = BAND_CAVEAT


def sign_test_p(beats: int, n: int) -> float | None:
    """
    对 50/50 的两侧精确二项符号检验（n=beats+misses，恰零平局先行剔除）。

    p=2·P(X≤min(beats, n−beats))，X~Bin(n,½)，封顶 1.0；n=0 无读数=None。
    精确法（math.comb 组合数直和）——26 注级小样本即有效，无正态近似。
    """
    if n <= 0:
        return None
    tail = sum(math.comb(n, k) for k in range(min(beats, n - beats) + 1))
    return round(min(1.0, 2.0 * tail / 2.0**n), 6)


def _beat_face(source: str, clvs: list[float]) -> ClvBeatFace:
    """一面的 beat 缩数聚合（纯派生；clvs=该面全部非空票级 CLV）。"""
    beats = sum(1 for value in clvs if value > 0.0)
    ties = sum(1 for value in clvs if value == 0.0)
    return ClvBeatFace(
        source=source,
        n=len(clvs),
        beats=beats,
        ties=ties,
        beat_rate=round(beats / len(clvs), 4) if clvs else None,
        sign_p=sign_test_p(beats, len(clvs) - ties),
    )


def _kickoff_lag_bucket(minutes: float | None) -> str:
    """时距分钟→桶标签；None/负值（PIT 破损）→unknown 诚实桶。"""
    if minutes is None or minutes < 0:
        return KICKOFF_LAG_UNKNOWN
    for low, high, label in KICKOFF_LAG_BUCKETS_MINUTES:
        if low <= minutes < high:
            return label
    return KICKOFF_LAG_UNKNOWN


def _odds_band(joint_odds: float) -> str:
    """联合赔率→带标签（半开区间 [下界,上界)，沿 BUCKET_EDGES 分桶惯例）。"""
    for upper, label in ODDS_BAND_EDGES:
        if joint_odds < upper:
            return label
    return ODDS_BAND_EDGES[-1][1]


def _parse_ts(raw: str | None) -> datetime | None:
    """ISO 时刻解析；空/坏串 None（同 evaluation.clv._minutes_to_kickoff 口径）。"""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(str(raw))
    except ValueError:
        return None


def _retention(pairs: list[tuple[float, float]]) -> float | None:
    """
    Σclv/Σev（比率估计）；空/Σev≤0=None——不造无意义比率。

    近零正分母（如单注 Σev=0.001）会给巨大比率——判读须看同面暴露的
    retention 分母 n（渲染带 (n…)/den…），不设任意截断阈值。
    """
    sum_ev = sum(ev for _, ev in pairs)
    if not pairs or sum_ev <= 0:
        return None
    return round(sum(clv for clv, _ in pairs) / sum_ev, 4)


def _stratum(
    label: str,
    clvs: list[float],
    *,
    pairs: list[tuple[float, float]] | None,
) -> ClvStratumFace:
    """一层（赔率带/时距桶）描述性聚合；pairs 非 None 才带 retention。"""
    beats = sum(1 for value in clvs if value > 0.0)
    return ClvStratumFace(
        label=label,
        n=len(clvs),
        beats=beats,
        beat_rate=round(beats / len(clvs), 4) if clvs else None,
        mean_clv=round(sum(clvs) / len(clvs), 6) if clvs else None,
        retention=_retention(pairs) if pairs is not None else None,
        retention_n=len(pairs) if pairs is not None else None,
    )


def _lag_minutes(
    bet_rows: list[sqlite3.Row],
    placed: datetime | None,
    kickoff_of: Callable[[int], datetime | None],
) -> float | None:
    """拍点-开球时距（分钟）：串关取最早腿开球（下注必先于全部开球）。"""
    if placed is None:
        return None
    kickoffs = [
        kickoff
        for kickoff in (kickoff_of(int(leg["fixture_id"])) for leg in bet_rows)
        if kickoff is not None
    ]
    if not kickoffs:
        return None
    try:
        # aware/naive 混串（历史脏行）差运算抛 TypeError——降级 unknown
        # 桶不炸晨检（同 evaluation.clv._minutes_to_kickoff 容错口径）
        return (min(kickoffs) - placed).total_seconds() / 60.0
    except TypeError:
        return None


def probe_clv_reading(conn: sqlite3.Connection) -> ProbeClvReading:
    """
    探针 CLV 读数聚合（只读派生；晨检项 15 消费面，供周报/月读复用零重算）。

    D-1 beat 双统计量 + D-2 EV retention（逐月+时距分层）+ D-3 赔率带/
    时距分层 + 探针 ≥200 触发钩子（与 σ_CLV 同批重跑 E-30 的提示行——
    重跑本身不在读数面）。数据源=bets.clv（backfill_bet_clv 源T 收盘锚
    回填）：clv_records 表只收 reconcile 的 purchased 人口，探针注
    （purchased=0）不在其中——时距由拍点（placed_at 缺省回落 created_at）
    与 fixtures.kickoff_utc 连接派生（先例=monthly_read 双锚节）。
    """
    rows = conn.execute(
        """
        SELECT b.id, b.edge_source AS source, b.clv, b.snap_ev_model,
               b.placed_at, b.created_at,
               l.fixture_id, l.locked_odds
        FROM bets b JOIN bet_legs l ON l.bet_id = b.id
        WHERE b.mode = 'paper' AND b.cancelled_at IS NULL
          AND b.strategy_version IS NOT NULL
          AND b.price_source IS NOT 'manual_research'
          AND b.status != 'open'
        ORDER BY b.settled_at, b.id, l.id
        """
    ).fetchall()
    legs_by_bet: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        legs_by_bet.setdefault(int(row["id"]), []).append(row)
    kickoffs: dict[int, datetime | None] = {}

    def _kickoff(fixture_id: int) -> datetime | None:
        # 双模读口（correctness F4）：v2 行 aware 原样、v1 legacy 北京墙钟
        # naive 真转换——单写 _parse_ts 会把 legacy 行系统性落 unknown 桶
        if fixture_id not in kickoffs:
            fixture = get_fixture(conn, fixture_id)
            kickoffs[fixture_id] = (
                kickoff_to_utc(str(fixture["kickoff_utc"]))
                if fixture is not None
                else None
            )
        return kickoffs[fixture_id]

    all_clvs: list[float] = []
    clvs_by_source: dict[str, list[float]] = {}
    band_clvs: dict[str, list[float]] = {}
    lag_clvs: dict[str, list[float]] = {}
    lag_pairs: dict[str, list[tuple[float, float]]] = {}  # 双全行（retention 分母）
    monthly: dict[str, list[tuple[float, float]]] = {}
    overall_pairs: list[tuple[float, float]] = []
    for bet_rows in legs_by_bet.values():
        head = bet_rows[0]
        clv = head["clv"]
        if clv is None:
            continue  # 未锚定行不进任何 CLV 读数（人口数在 probe_n 里可见）
        clv = float(clv)
        all_clvs.append(clv)
        if head["source"] is not None:
            clvs_by_source.setdefault(str(head["source"]), []).append(clv)
        band = _odds_band(math.prod(float(leg["locked_odds"]) for leg in bet_rows))
        band_clvs.setdefault(band, []).append(clv)
        stamp = str(head["placed_at"] or head["created_at"])
        minutes = _lag_minutes(bet_rows, _parse_ts(stamp), _kickoff)
        lag = _kickoff_lag_bucket(minutes)
        lag_clvs.setdefault(lag, []).append(clv)
        ev = head["snap_ev_model"]
        if ev is not None:
            pair = (clv, float(ev))
            lag_pairs.setdefault(lag, []).append(pair)
            monthly.setdefault(stamp[:7], []).append(pair)
            overall_pairs.append(pair)

    monthly_faces = [
        RetentionFace(
            month=month,
            n=len(pairs),
            mean_ev=round(sum(ev for _, ev in pairs) / len(pairs), 6),
            mean_clv=round(sum(clv for clv, _ in pairs) / len(pairs), 6),
            retention=_retention(pairs),
        )
        for month, pairs in sorted(monthly.items())
    ]
    lag_order = [item[2] for item in KICKOFF_LAG_BUCKETS_MINUTES] + [
        KICKOFF_LAG_UNKNOWN
    ]
    lag_faces = [
        _stratum(label, lag_clvs[label], pairs=lag_pairs.get(label))
        for label in lag_order
        if label in lag_clvs
    ]
    band_faces = [
        _stratum(label, band_clvs[label], pairs=None)
        for _, label in ODDS_BAND_EDGES
        if label in band_clvs
    ]
    probe_n = len(legs_by_bet)
    return ProbeClvReading(
        probe_n=probe_n,
        anchored_n=len(all_clvs),
        all_face=_beat_face("all", all_clvs),
        sources=[
            _beat_face(source, clvs) for source, clvs in sorted(clvs_by_source.items())
        ],
        monthly_retention=monthly_faces,
        by_odds_band=band_faces,
        by_kickoff_lag=lag_faces,
        retention_overall=_retention(overall_pairs),
        retention_n=len(overall_pairs),
        trigger_note=(
            f"探针 {probe_n}/{SAMPLE_FLOOR}"
            "（≥200 触发：届时与 σ_CLV 同批重跑 E-30；本面只提示不执行）"
        ),
    )


def auto_v1_pulse(conn: sqlite3.Connection) -> tuple[int, sqlite3.Row | None]:
    """
    Auto 引擎今日新注数与最近锚行（晨检第 15 项；表归 betting 故在此）。

    auto-v2 接管槽位后按版本集聚合（v1 史行+v2 新注），台账行本身
    版本无关。shortcut: created_at 为 UTC，substr 日切与北京业务日在
    00-08 点窗错归（观察项口径），升级=落注行带业务日列。
    """
    today = beijing_business_date()
    new_today = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM bets
            WHERE strategy_version IN (?, ?) AND substr(created_at, 1, 10) = ?
            """,
            (AUTO_V1, AUTO_V2, today),
        ).fetchone()[0]
    )
    anchor = conn.execute(
        """
        SELECT business_date, anchor_label, bets, zero_note
        FROM auto_paper_runs ORDER BY ran_at DESC LIMIT 1
        """
    ).fetchone()
    return new_today, anchor
