"""
策略版本状态机 + 回滚三触发器（vision-build-20261110 票 01：回路心脏地基）。

版本=三元组（estimator/calibration/params，来源挂 modelling 实现版本与
auto_strategy 参数指纹，内容寻址字符串——逻辑外键，目标侧是模块产出的
版本标识而非库表）。状态集六梯两出：

    registered→shadow→probe→candidate→live-paper→live-real
    demoted（可再升，唯一回梯口=重新注册，走 L2 人审）
    retired（人归档终态，trial 计数照记）

不变量（票 01）：
- transitions append-only（库层触发器拒绝 UPDATE/DELETE，trial ledger
  同构）；自动降级也落 transitions（actor=trigger:A/B/C 可审计）。
- 永无自动晋升：自动路径只写降级/出梯目标，人审晋升只经 CLI。
- 回滚触发器=确定性代码读指标（非 agent），数字=配置常量；月读可调，
  调整=版本变更走 L2（改常数=改代码=PR 人审）。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, fields, is_dataclass
from enum import StrEnum
from hashlib import sha256
from statistics import fmean, pstdev
from typing import Literal

from goalx_backend.data.pit import utc_time
from goalx_backend.data.sale_clock import BEIJING
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.errors import GoalxError


class StrategyState(StrEnum):
    """策略版本状态（六梯 + demoted/retired 两个出梯态）。"""

    REGISTERED = "registered"
    SHADOW = "shadow"
    PROBE = "probe"
    CANDIDATE = "candidate"
    LIVE_PAPER = "live-paper"
    LIVE_REAL = "live-real"
    DEMOTED = "demoted"
    RETIRED = "retired"


# 晋升梯（序=级别）：升/降只走相邻一级，跳级恒拒
LADDER: tuple[StrategyState, ...] = (
    StrategyState.REGISTERED,
    StrategyState.SHADOW,
    StrategyState.PROBE,
    StrategyState.CANDIDATE,
    StrategyState.LIVE_PAPER,
    StrategyState.LIVE_REAL,
)

# 消费端闸（auto_strategy 只对这两个态下纸面注）
LIVE_STATES: frozenset[StrategyState] = frozenset(
    {StrategyState.LIVE_PAPER, StrategyState.LIVE_REAL}
)

# 回滚触发器配置常量（票 01 初始默认；月读可调——调整=版本变更走 L2：
# 改常数=改代码=PR 人审，代码永不自改）。
TRIGGER_A_WINDOW = 50  # A：滚动 CLV 窗（注）
TRIGGER_A_SE_GATE = 2.0  # A：显著性门（SE 倍数）
TRIGGER_B_DRAWDOWN = 0.10  # B：账户自高点回撤阈值（比例）
TRIGGER_C_SE_GATE = 2.0  # C：注册校准指标越界门（SE 倍数）

_ALLOWED_TRANSITIONS: frozenset[tuple[StrategyState, StrategyState]] = frozenset(
    # 梯上/梯下相邻一步
    {(LADDER[i], LADDER[i + 1]) for i in range(len(LADDER) - 1)}
    | {(LADDER[i + 1], LADDER[i]) for i in range(len(LADDER) - 1)}
    # demoted 回梯唯一口=重新注册（L2 人审后从底爬）
    | {(StrategyState.DEMOTED, StrategyState.REGISTERED)}
    # 出梯：任意梯态→demoted（人降 / 触发器 B 冻结 live-real）；
    # 任意非 retired 态→retired（人归档终态）
    | {(state, StrategyState.DEMOTED) for state in LADDER}
    | {(state, StrategyState.RETIRED) for state in (*LADDER, StrategyState.DEMOTED)}
)


def transition_allowed(from_state: StrategyState, to_state: StrategyState) -> bool:
    """转移谓词：非法转移拒绝（全表单测钉死，跳级/回梯越口/终态复出皆拒）。"""
    return (from_state, to_state) in _ALLOWED_TRANSITIONS


class VersionInvalidTransitionError(GoalxError, ValueError):
    """非法状态转移（谓词拒绝；转移零写入）。"""


InvalidTransition = VersionInvalidTransitionError


class UnknownVersion(GoalxError, LookupError):
    """操作不存在的版本 id。"""

    default_error_code = "UNKNOWN_VERSION"
    default_http_status = 404


def register_version(
    conn: sqlite3.Connection,
    *,
    estimator_version: str,
    calibration_version: str,
    params_version: str,
    label: str,
    initial_state: StrategyState = StrategyState.REGISTERED,
    actor: str = "human:cli",
) -> int:
    """
    注册一个策略版本（幂等：同三元组返回既有 id，不落新行）。

    新注册才写 genesis 转移行（from_state NULL → initial_state）——现态恒有
    定义（current_state 不必兜底「无转移=registered」分支）。initial_state
    缺省 registered（人 CLI 语义）；票 07 challenger 自动注册传 shadow
    （注册≠晋升：genesis 行非转移，不触晋升哨；后续一切梯上移动仍只能
    人审 transition_version）。actor 落 genesis 行审计账：缺省 human:cli
    （人注册）；自动路径传 trigger:* 前缀（票 07 beat=trigger:shadow-retrain，
    审计账不冒充人审——correctness F1）。
    """
    with atomic(conn):
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO strategy_versions
                (estimator_version, calibration_version, params_version, label,
                 created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                estimator_version,
                calibration_version,
                params_version,
                label,
                utc_now_iso(),
            ),
        )
        row = conn.execute(
            """
            SELECT id, label FROM strategy_versions
            WHERE estimator_version = ? AND calibration_version = ?
              AND params_version = ?
            """,
            (estimator_version, calibration_version, params_version),
        ).fetchone()
        if row is None:  # pragma: no cover - INSERT OR IGNORE 后必命中
            raise UnknownVersion("注册后读不到版本行")
        if cursor.rowcount == 1:
            conn.execute(
                """
                INSERT INTO version_transitions
                    (version_id, from_state, to_state, reason, actor, ts)
                VALUES (?, NULL, ?, ?, ?, ?)
                """,
                (
                    int(row["id"]),
                    initial_state.value,
                    "注册",
                    actor,
                    utc_now_iso(),
                ),
            )
    return int(row["id"])


def current_state(conn: sqlite3.Connection, version_id: int) -> StrategyState | None:
    """版本现态=最新转移行的 to_state（无版本= None）。"""
    row = conn.execute(
        """
        SELECT to_state FROM version_transitions WHERE version_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (version_id,),
    ).fetchone()
    if row is None:
        return None
    return StrategyState(str(row["to_state"]))


def find_version_id(
    conn: sqlite3.Connection,
    *,
    estimator_version: str,
    calibration_version: str,
    params_version: str,
) -> int | None:
    """三元组已注册版本 id（无=None）——票 07 影子重训 no_change 判据。"""
    row = conn.execute(
        """
        SELECT id FROM strategy_versions
        WHERE estimator_version = ? AND calibration_version = ? AND params_version = ?
        """,
        (estimator_version, calibration_version, params_version),
    ).fetchone()
    return int(row["id"]) if row is not None else None


def live_version_id(conn: sqlite3.Connection) -> int | None:
    """
    最早注册的 live 态版本 id（无 live 态→None）。

    票 07 影子重训的 champion 在场面：live-paper/live-real 任一即 champion
    （消费端闸同 LIVE_STATES）；无 live 态=champion 未定义。
    """
    row = conn.execute(
        """
        SELECT v.id FROM strategy_versions v
        JOIN version_transitions t ON t.version_id = v.id
        WHERE t.to_state IN ('live-paper', 'live-real')
          AND t.id = (SELECT MAX(t2.id) FROM version_transitions t2
                      WHERE t2.version_id = v.id)
        ORDER BY v.id
        LIMIT 1
        """
    ).fetchone()
    return int(row["id"]) if row is not None else None


def version_label(conn: sqlite3.Connection, version_id: int) -> str | None:
    """版本的库内 label（幂等注册命中时回显首注册 label；无版本=None）。"""
    row = conn.execute(
        "SELECT label FROM strategy_versions WHERE id = ?", (version_id,)
    ).fetchone()
    return str(row["label"]) if row is not None else None


def transition_version(
    conn: sqlite3.Connection,
    version_id: int,
    to_state: StrategyState,
    *,
    actor: str,
    reason: str,
) -> None:
    """
    落一次状态转移（先验谓词，非法抛 InvalidTransition 且零写入）。

    检查（存在性/现态/谓词/晋升哨）与 INSERT 同在 BEGIN IMMEDIATE 事务
    内——check-then-act 竞态闭环（correctness F1）：现态在写锁内重读，
    并发写者被串行化，账本 from_state 链恒连续，等效跳级转移不可落账。

    晋升（梯上/回梯）只允许 actor 以 ``human`` 起头的调用方（人 CLI）；
    自动路径（actor=trigger:*）只可达降级/出梯目标——永无自动晋升在
    调用侧结构成立，此处再设哨（防未来接线误用）。
    """
    with atomic(conn):
        exists = conn.execute(
            "SELECT 1 FROM strategy_versions WHERE id = ?", (version_id,)
        ).fetchone()
        if exists is None:
            raise UnknownVersion(f"版本不存在: {version_id}")
        from_state = current_state(conn, version_id)
        if from_state is None:  # pragma: no cover - register 必写 genesis 行
            raise InvalidTransition(f"版本 {version_id} 无转移历史")
        if not transition_allowed(from_state, to_state):
            raise InvalidTransition(f"非法转移: {from_state.value} → {to_state.value}")
        if not actor.startswith("human") and _is_promotion(from_state, to_state):
            raise InvalidTransition(
                f"自动 actor 不得晋升（{from_state.value} → {to_state.value}）"
            )
        conn.execute(
            """
            INSERT INTO version_transitions
                (version_id, from_state, to_state, reason, actor, ts)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                from_state.value,
                to_state.value,
                reason,
                actor,
                utc_now_iso(),
            ),
        )


def is_promotion(from_state: StrategyState, to_state: StrategyState) -> bool:
    """梯上一步或 demoted 回梯注册=晋升（自动路径禁止的目标面）。"""
    if from_state is StrategyState.DEMOTED:
        return to_state is StrategyState.REGISTERED
    if from_state in LADDER and to_state in LADDER:
        return LADDER.index(to_state) > LADDER.index(from_state)
    return False


_is_promotion = is_promotion


# ---- 回滚触发器读数面（确定性代码读指标，非 agent）----


def rolling_clv_window(conn: sqlite3.Connection) -> list[float]:
    """
    最近 ``TRIGGER_A_WINDOW`` 注已结算 auto 纸面注的每注 CLV（时间升序）。

    读数面与 daily-wrap 回填的 ``bets.clv`` 同源（v46 列）：未结算/非
    auto/live 模式行不进窗；不足窗=如实返回短表（由谓词判不足）。
    """
    return [clv for _, clv in rolling_clv_window_rows(conn)]


def rolling_clv_window_rows(conn: sqlite3.Connection) -> list[tuple[str, float]]:
    """
    最近 ``TRIGGER_A_WINDOW`` 注已结算 auto 纸面注的 (settled_at, clv)（升序）。

    收缩 CLV 主钟活动窗读数面（2026-11-11 人裁 mining-loop 票 03：日历
    183 日腿废止，窗=注数活动量）——与 ``rolling_clv_window`` 同准入同窗
    （mode=paper ∧ strategy_version 非空 ∧ 已结算 ∧ clv 非空——daily-wrap
    回填面），另携 settled_at 供钟读数报真实数据跨度。
    """
    rows = conn.execute(
        """
        SELECT settled_at, clv FROM bets
        WHERE mode = 'paper' AND strategy_version IS NOT NULL
          AND price_source IS NOT 'manual_research'
          AND settled_at IS NOT NULL AND clv IS NOT NULL
          AND cancelled_at IS NULL
        ORDER BY settled_at DESC, id DESC
        LIMIT ?
        """,
        (TRIGGER_A_WINDOW,),
    ).fetchall()
    return [(str(row["settled_at"]), float(row["clv"])) for row in reversed(rows)]


def settled_live_clv_rows(
    conn: sqlite3.Connection,
) -> tuple[str | None, list[tuple[str, float]]]:
    """
    **现役引擎**已结算纸面注的 (settled_at, clv)（升序）——CLV 主钟累计流。

    method-audit 票 09（2026-11-14，E-36 修订；correctness F3）：主钟显著性腿
    （anytime-valid CS）的判定样本=**限定现役 strategy_version** 的累计流
    （钟守护的是现役引擎——全量池化会让退役引擎史行〔如 auto-v1 负史〕
    永久拖低累计均值=CS 下界永 ≤0=主钟假触发，G-1 假阴性从后门回归）。
    现役版本查本注册表现役行（``live_version_id``→``version_label``）；
    **无现役版本 → (None, [])**（调用方 fail-closed 走 insufficient 不触发；
    生产库 bets.strategy_version 当前 0 行=污染休眠，趁窗口修）。点估计腿
    （窗 50，``rolling_clv_window_rows``）不分版本不动（自愈性质）；触发器
    A 面（E-30 CLV 门）零改动。此「判定腿=现役版本流」参数待人裁追认。
    """
    live_id = live_version_id(conn)
    if live_id is None:
        return None, []
    label = version_label(conn, live_id)
    if label is None:  # pragma: no cover - live 行必有其版本行
        return None, []
    rows = conn.execute(
        """
        SELECT settled_at, clv FROM bets
        WHERE mode = 'paper' AND strategy_version = ?
          AND price_source IS NOT 'manual_research'
          AND settled_at IS NOT NULL AND clv IS NOT NULL
          AND cancelled_at IS NULL
        ORDER BY settled_at, id
        """,
        (label,),
    ).fetchall()
    return label, [(str(row["settled_at"]), float(row["clv"])) for row in rows]


def live_clv_batches(
    conn: sqlite3.Connection, label: str
) -> list[tuple[int, str, float]]:
    """
    Preassign locked decisions by placement day, removing retries and splits.

    Missing anchors or a shared result crossing two days invalidates this
    stream. Never infer order or independence from the surviving CLV rows.
    """
    rows = conn.execute(
        """
        SELECT b.id, b.placed_at, b.settled_at, b.clv, l.fixture_id,
               l.market_code,l.selection_code, l.meta
          FROM bets b LEFT JOIN bet_legs l ON l.bet_id=b.id
         WHERE b.mode='paper' AND b.strategy_version=?
           AND b.decision_stage='locked_paper' AND b.cancelled_at IS NULL
           AND b.price_source IS NOT 'manual_research'
         ORDER BY julianday(b.placed_at),b.id,l.fixture_id,
                  l.market_code,l.selection_code
    """,
        (label,),
    ).fetchall()
    by_fixture: dict[int, str] = {}
    by_id: dict[int, list[tuple[int, str, str]]] = {}
    batches: dict[str, int] = {}
    details: dict[int, tuple[str, float]] = {}
    for row in rows:
        if any(
            row[k] is None for k in ("fixture_id", "clv", "settled_at", "placed_at")
        ):
            return []
        at = utc_time(row["placed_at"])
        if at is None:
            return []
        day = at.astimezone(BEIJING).date().isoformat()
        fid = int(row["fixture_id"])
        if by_fixture.setdefault(fid, day) != day:
            return []
        batches.setdefault(day, len(batches) + 1)
        key = int(row["id"])
        details[key] = (day, float(row["clv"]))
        by_id.setdefault(key, []).append(
            (fid, str(row["market_code"]), str(row["selection_code"]))
        )
    return [
        (batches[day], f"{day}/{by_id[key]}", clv)
        for key, (day, clv) in details.items()
    ]


def settled_auto_bet_ids(
    conn: sqlite3.Connection, *, ts_from: str, ts_to: str
) -> list[int]:
    """
    窗内已结算 auto 纸面注 id（票 04 月读双锚审计人口面；只读）。

    准入=触发器 A 同语义（mode=paper ∧ strategy_version 非空 ∧ 已结算）；
    窗=[ts_from, ts_to)（settled_at 字符串界）。evaluation 侧再按属主
    面连 clv_records——本读口是 bets 表在月读②节的唯一取数处。
    """
    rows = conn.execute(
        """
        SELECT id FROM bets
        WHERE mode = 'paper' AND strategy_version IS NOT NULL
          AND price_source IS NOT 'manual_research'
          AND settled_at IS NOT NULL AND cancelled_at IS NULL
          AND settled_at >= ? AND settled_at < ?
        ORDER BY id
        """,
        (ts_from, ts_to),
    ).fetchall()
    return [int(row["id"]) for row in rows]


def clv_window_fired(clvs: Sequence[float]) -> bool:
    """
    触发器 A 谓词：滚动窗 CLV 均值为负且低出 0 达 2SE（严格不等）。

    「均值<0 且 2SE 下界<0」读作均值显著为负：mean + 2·SE < 0（等价
    mean < −2SE）——恰触边界（margin 恰为 0）不触发。窗不足
    ``TRIGGER_A_WINDOW`` 注恒不评估。
    """
    if len(clvs) < TRIGGER_A_WINDOW:
        return False
    mean = fmean(clvs)
    se = pstdev(clvs) / (len(clvs) ** 0.5)
    return mean < 0.0 and mean + TRIGGER_A_SE_GATE * se < 0.0


def bankroll_history(
    conn: sqlite3.Connection, *, initial_bankroll: float
) -> list[float]:
    """账户水位序列：初始资金 + 逐笔已结算 paper P&L 累计（升序）。"""
    rows = conn.execute(
        """
        SELECT ROUND(profit_cents / 100.0, 2) AS profit FROM bets
        WHERE mode = 'paper' AND profit_cents IS NOT NULL
          AND settled_at IS NOT NULL
          AND price_source IS NOT 'manual_research'
          AND cancelled_at IS NULL
        ORDER BY settled_at, id
        """
    ).fetchall()
    history = [initial_bankroll]
    running = initial_bankroll
    for row in rows:
        running += float(row["profit"])
        history.append(running)
    return history


def drawdown_fired(history: Sequence[float]) -> bool:
    """
    触发器 B 谓词：现值自序列高点回撤超阈（严格 >）。

    恰 ``TRIGGER_B_DRAWDOWN``（10%）不触发；高点 ≤0（退化面）不评估。
    """
    if not history:
        return False
    peak = max(history)
    if peak <= 0.0:
        return False
    drawdown = (peak - history[-1]) / peak
    return drawdown > TRIGGER_B_DRAWDOWN


def calibration_drift_fired(deviation: float, se: float) -> bool:
    """
    触发器 C 谓词：注册校准指标偏离越 2SE（严格 >，双向）。

    恰 2SE 不触发。deviation=观测指标与注册冻结口径之差；读数来源
    （校准回测/前瞻评分面）由调用方供给——票 07 challenger 质量门接
    线前的最小谓词面。
    """
    return abs(deviation) > TRIGGER_C_SE_GATE * se


# ---- 触发器编排：自动降级（永无自动晋升）----


@dataclass(frozen=True)
class Demotion:
    """一次已落账的自动降级（transitions 行的读数投影）。"""

    version_id: int
    label: str
    trigger: str
    from_state: StrategyState
    to_state: StrategyState
    reason: str


@dataclass(frozen=True)
class RollbackResult:
    """一轮触发器评估结果：fired=告警面（纸面态 B 仅告警），demotions=已落账降级。"""

    fired: dict[str, bool]
    demotions: list[Demotion]


def apply_rollback_triggers(
    conn: sqlite3.Connection,
    *,
    initial_bankroll: float,
    calibration_reading: tuple[float, float] | None = None,
) -> RollbackResult:
    """
    评估三触发器并落自动降级（A/C 降一级、B 冻结 live-real）。

    作用面（correctness F5）：A/C 只作用于 live-paper/live-real 态版本
    ——滚动 CLV 窗与校准读数是 live 版本下注产生的**全局窗**读数，未下注
    的 shadow/probe 版本被连坐降级是归因污染（reason 标 global-window
    口径）；B 本就只冻结 live-real。顺序=B→A→C：B 先冻结（live-real→
    demoted），被冻版本不再受 A/C 步降——「live-real 全冻结」按评估时点
    的原态生效。retired/demoted/registered 等非 live 态一律不动。晋升恒
    人审：本函数只写降级目标。
    """
    clvs = rolling_clv_window(conn)
    a_fired = clv_window_fired(clvs)
    b_fired = drawdown_fired(bankroll_history(conn, initial_bankroll=initial_bankroll))
    c_fired = (
        calibration_drift_fired(*calibration_reading)
        if calibration_reading is not None
        else False
    )
    reasons = {
        "A": (
            f"clv global-window mean={fmean(clvs):.6f} n={len(clvs)}"
            if clvs
            else "clv global-window empty"
        ),
        "B": f"account drawdown>{TRIGGER_B_DRAWDOWN:.0%}",
    }
    if calibration_reading is not None:
        deviation, se = calibration_reading
        reasons["C"] = (
            f"calibration global-reading deviation={deviation:.6f} se={se:.6f}"
        )
    demotions: list[Demotion] = []
    versions = conn.execute(
        "SELECT id, label FROM strategy_versions ORDER BY id"
    ).fetchall()
    for fired, actor in (
        (b_fired, "trigger:B"),
        (a_fired, "trigger:A"),
        (c_fired, "trigger:C"),
    ):
        if not fired:
            continue
        for row in versions:
            version_id = int(row["id"])
            state = current_state(conn, version_id)
            if state is None:  # pragma: no cover - register 必写 genesis 行
                continue
            if actor == "trigger:B":
                if state is not StrategyState.LIVE_REAL:
                    continue  # 纸面态仅告警（fired 面已记）
                target = StrategyState.DEMOTED
            else:  # A/C：只降 live 态（全局窗读数归因于 live 版本的下注）
                if state not in LIVE_STATES:
                    continue
                target = LADDER[LADDER.index(state) - 1]
            transition_version(
                conn,
                version_id,
                target,
                actor=actor,
                reason=reasons[actor[-1]],
            )
            demotions.append(
                Demotion(
                    version_id=version_id,
                    label=str(row["label"]),
                    trigger=actor[-1],
                    from_state=state,
                    to_state=target,
                    reason=reasons[actor[-1]],
                )
            )
    return RollbackResult(
        fired={"A": a_fired, "B": b_fired, "C": c_fired}, demotions=demotions
    )


# ---- 消费端最小接线（票 01 交付 5：下单前查状态，非 live 态跳过留痕）----


def params_fingerprint(params: object) -> str:
    """
    auto_strategy 参数指纹：冻结 dataclass 的规范序列化 sha256。

    同 dc_model._rows_fingerprint 的内容寻址先例——改参数=换指纹=升版本
    （prereg C 节纪律）。逐字段取值（键序钉死）；嵌套 dataclass 走 repr
    （frozen dataclass 的 repr 确定性成立）。
    """
    if not is_dataclass(params) or isinstance(params, type):  # pragma: no cover
        raise TypeError("params_fingerprint 只接受参数 dataclass 实例")
    values = {field.name: getattr(params, field.name) for field in fields(params)}
    canonical = json.dumps(
        values, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=repr
    )
    return sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class EngineGate:
    """消费端闸读数：allowed=可下纸面注；state/version_id=None=未注册。"""

    allowed: bool
    reason: str
    state: StrategyState | None = None
    version_id: int | None = None


def engine_gate(
    conn: sqlite3.Connection,
    *,
    estimator_version: str,
    calibration_version: str,
    params_version: str,
) -> EngineGate:
    """
    引擎下注闸：三元组全维匹配 + fail-closed。

    - 全维匹配（correctness F2）：同参数指纹不同估计器的版本不得互相
      借用 live 态；三元组 UNIQUE ⇒ 恰匹配至多一行（无「最新/最旧」
      歧义，现态口径与 current_state 一致）。
    - fail-closed（correctness F3）：无匹配版本也拒（version_unregistered
      ——票面「非 live 态跳过留痕」，未注册=非 live 态，回滚不得因换
      参数指纹重开 fail-open 缝）。
    """
    row = conn.execute(
        """
        SELECT v.id, t.to_state AS state FROM strategy_versions v
        JOIN version_transitions t ON t.version_id = v.id
        WHERE v.estimator_version = ? AND v.calibration_version = ?
          AND v.params_version = ?
          AND t.id = (SELECT MAX(t2.id) FROM version_transitions t2
                      WHERE t2.version_id = v.id)
        """,
        (estimator_version, calibration_version, params_version),
    ).fetchone()
    if row is None:
        return EngineGate(allowed=False, reason="version_unregistered")
    state = StrategyState(str(row["state"]))
    if state in LIVE_STATES:
        return EngineGate(
            allowed=True,
            reason="live",
            state=state,
            version_id=int(row["id"]),
        )
    return EngineGate(
        allowed=False,
        reason="version_not_live",
        state=state,
        version_id=int(row["id"]),
    )


# ---- 事件流回放读口（票 04 月读④节消费；只读） ----


@dataclass(frozen=True)
class TransitionEvent:
    """一条 transitions 行的事件投影（kind=分类，人读面）。"""

    version_id: int
    label: str
    from_state: str | None  # None=注册 genesis 行
    to_state: str
    reason: str
    actor: str
    ts: str
    kind: str


def classify_transition(
    from_state: StrategyState | None, to_state: StrategyState, actor: str
) -> str:
    """
    事件分类（月读④节计数面；状态机属主单处定义）。

    触发器命中（actor=trigger:*）单列——自动降级的 reason 分类计数是
    月读④的「触发器命中」读数；其余按转移目标分类（晋升/降级/出梯/
    回梯/归档/注册）。
    """
    if actor.startswith("trigger:"):
        return f"trigger:{actor.split(':', 2)[1].lower()}"
    if from_state is None:
        return "registration"
    if to_state in (StrategyState.RETIRED, StrategyState.DEMOTED):
        return "retired" if to_state is StrategyState.RETIRED else "exit_demoted"
    if from_state is StrategyState.DEMOTED:
        return "reentry"
    if from_state in LADDER and to_state in LADDER:
        return (
            "promotion"
            if LADDER.index(to_state) > LADDER.index(from_state)
            else "demotion"
        )
    return "other"  # pragma: no cover - 谓词外的组合不可达（全表转移已受限）


def has_live_version(conn: sqlite3.Connection) -> bool:
    """
    是否存在**现役** live-paper/live-real 版本（票 11 引导豁免判据）。

    属主读口：version_transitions 的 SQL 只能在本包（ADR-0008）——
    evaluation/quality_gate 经此消费。席位语义（2026-11-11 运维实录二修）：
    门保护的是现役 champion——席位空缺（初次上岗/回滚全降后重升）时无
    对照对象，人 CLI 全审；席位在场时一切 shadow→probe 恒过门。现行态
    =各版本 transitions 最新行（current_state 逐版本判）。
    """
    sql = (
        "SELECT 1 FROM version_transitions AS cur WHERE cur.to_state IN (?,?)"
        " AND cur.id = (SELECT MAX(id) FROM version_transitions t2"
        " WHERE t2.version_id = cur.version_id) LIMIT 1"
    )
    rows = conn.execute(sql, ("live-paper", "live-real")).fetchall()
    return bool(rows)


def transition_events(
    conn: sqlite3.Connection,
    *,
    ts_from: str | None = None,
    limit: int | None = None,
) -> list[TransitionEvent]:
    """
    Transitions 回放（时间倒序，label 随行；只读）。

    ts_from（ISO，闭端含）缺省=全量；limit=SQL LIMIT（最新 N 行，缺省
    None=全表——月读的窗内计数与全史总数需要全量回放，显示清单在调用
    侧截断；correctness F2：limit 必须真实落进 SQL，死参=签名谎言）。
    """
    sql = """
        SELECT t.version_id, v.label, t.from_state, t.to_state, t.reason,
               t.actor, t.ts
        FROM version_transitions t
        JOIN strategy_versions v ON v.id = t.version_id
    """
    params: list[str | int] = []
    if ts_from is not None:
        sql += " WHERE t.ts >= ?"
        params.append(ts_from)
    sql += " ORDER BY t.id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    events = [
        TransitionEvent(
            version_id=int(row["version_id"]),
            label=str(row["label"]),
            from_state=None if row["from_state"] is None else str(row["from_state"]),
            to_state=str(row["to_state"]),
            reason=str(row["reason"]),
            actor=str(row["actor"]),
            ts=str(row["ts"]),
            kind=classify_transition(
                None
                if row["from_state"] is None
                else StrategyState(str(row["from_state"])),
                StrategyState(str(row["to_state"])),
                str(row["actor"]),
            ),
        )
        for row in conn.execute(sql, params).fetchall()
    ]
    return events


@dataclass(frozen=True)
class StrategyVersionLifecycleRow:
    """一个注册策略版本的现态、最近转移审计与纸面实战统计（WC-08）。"""

    version_id: int
    label: str
    estimator_version: str
    calibration_version: str
    params_version: str
    state: StrategyState
    created_at: str
    last_transition_at: str
    last_actor: str
    last_reason: str
    bets_n: int
    settled_n: int
    profit_settled: float
    clv_n: int
    mean_clv: float | None


def list_strategy_lifecycles(
    conn: sqlite3.Connection,
) -> list[StrategyVersionLifecycleRow]:
    """列出全部已注册策略版本及其现态和纸面已结绩效（按 id 升序）。"""
    rows = conn.execute(
        """
        SELECT
            v.id AS version_id,
            v.label,
            v.estimator_version,
            v.calibration_version,
            v.params_version,
            v.created_at,
            cur.to_state AS state,
            cur.ts AS last_transition_at,
            cur.actor AS last_actor,
            cur.reason AS last_reason,
            COALESCE(b.bets_n, 0) AS bets_n,
            COALESCE(b.settled_n, 0) AS settled_n,
            COALESCE(b.profit_settled, 0.0) AS profit_settled,
            COALESCE(b.clv_n, 0) AS clv_n,
            b.mean_clv AS mean_clv
        FROM strategy_versions v
        JOIN version_transitions cur
          ON cur.version_id = v.id
         AND cur.id = (
             SELECT MAX(t2.id) FROM version_transitions t2
             WHERE t2.version_id = v.id
         )
        LEFT JOIN (
            SELECT
                strategy_version,
                COUNT(*) AS bets_n,
                SUM(
                    CASE WHEN settled_at IS NOT NULL THEN 1 ELSE 0 END
                ) AS settled_n,
                ROUND(
                    SUM(
                        CASE
                            WHEN settled_at IS NOT NULL
                            THEN COALESCE(profit_cents, 0)
                            ELSE 0
                        END
                    ) / 100.0,
                    2
                ) AS profit_settled,
                SUM(
                    CASE
                        WHEN settled_at IS NOT NULL AND clv IS NOT NULL THEN 1
                        ELSE 0
                    END
                ) AS clv_n,
                AVG(
                    CASE
                        WHEN settled_at IS NOT NULL AND clv IS NOT NULL THEN clv
                    END
                ) AS mean_clv
            FROM bets
            WHERE strategy_version IS NOT NULL
              AND cancelled_at IS NULL
              AND mode = 'paper'
              AND price_source IS NOT 'manual_research'
              AND (purchased = 1 OR decision_stage = 'locked_paper')
            GROUP BY strategy_version
        ) b ON b.strategy_version = v.label
        ORDER BY v.id ASC
        """
    ).fetchall()
    return [
        StrategyVersionLifecycleRow(
            version_id=int(row["version_id"]),
            label=str(row["label"]),
            estimator_version=str(row["estimator_version"]),
            calibration_version=str(row["calibration_version"]),
            params_version=str(row["params_version"]),
            state=StrategyState(str(row["state"])),
            created_at=str(row["created_at"]),
            last_transition_at=str(row["last_transition_at"]),
            last_actor=str(row["last_actor"]),
            last_reason=str(row["last_reason"]),
            bets_n=int(row["bets_n"]),
            settled_n=int(row["settled_n"]),
            profit_settled=round(float(row["profit_settled"]), 2),
            clv_n=int(row["clv_n"]),
            mean_clv=(
                round(float(row["mean_clv"]), 6)
                if row["mean_clv"] is not None
                else None
            ),
        )
        for row in rows
    ]


def count_independent_paper_exposures(
    conn: sqlite3.Connection,
    strategy_label: str | None = None,
) -> int:
    """已结算(won/lost)、非 void、已锁纸面注按场去重独立暴露数(CONTEXT.md)。"""
    sql = """
        SELECT COUNT(DISTINCT l.fixture_id) AS n
        FROM bets b
        JOIN bet_legs l ON l.bet_id = b.id
        WHERE b.mode = 'paper'
          AND b.price_source IS NOT 'manual_research'
          AND b.cancelled_at IS NULL
          AND b.status IN ('won', 'lost')
          AND (b.purchased = 1 OR b.decision_stage = 'locked_paper')
    """
    params: list[object] = []
    if strategy_label is not None:
        sql += " AND b.strategy_version = ?"
        params.append(strategy_label)
    row = conn.execute(sql, params).fetchone()
    return int(row["n"] or 0) if row is not None else 0


BreakerStatus = Literal["ok", "tripped", "monitoring"]


@dataclass(frozen=True)
class CircuitBreakerEvaluation:
    """回滚三熔断器的实时只读判定面（WC-08）。"""

    key: str
    label: str
    status: BreakerStatus
    detail: str


def evaluate_circuit_breakers(
    conn: sqlite3.Connection,
    *,
    initial_bankroll: float = 1000.0,
    sentinel_status: BreakerStatus = "monitoring",
    sentinel_detail: str = "",
) -> list[CircuitBreakerEvaluation]:
    """实时评估 CLV 衰减、最大回撤与断点哨兵三枚自动回滚熔断器。"""
    clvs = rolling_clv_window(conn)
    if len(clvs) < TRIGGER_A_WINDOW:
        clv_status: BreakerStatus = "monitoring"
        clv_detail = f"滚动窗样本累积中 ({len(clvs)}/{TRIGGER_A_WINDOW} 注)"
    else:
        mean_val = fmean(clvs)
        se_val = pstdev(clvs) / (len(clvs) ** 0.5)
        upper_2se = mean_val + TRIGGER_A_SE_GATE * se_val
        if clv_window_fired(clvs):
            clv_status = "tripped"
            clv_detail = (
                f"近 {TRIGGER_A_WINDOW} 注均值 {mean_val:+.4f}，"
                f"2SE 上界 {upper_2se:+.4f} < 0"
            )
        else:
            clv_status = "ok"
            clv_detail = (
                f"近 {TRIGGER_A_WINDOW} 注均值 {mean_val:+.4f}"
                f"（2SE 上界 {upper_2se:+.4f}）"
            )

    history = bankroll_history(conn, initial_bankroll=initial_bankroll)
    if len(history) <= 1:
        dd_status: BreakerStatus = "monitoring"
        dd_detail = "尚无已结算纸面盈亏样本"
    else:
        peak = max(history)
        dd = (peak - history[-1]) / peak if peak > 0.0 else 0.0
        if drawdown_fired(history):
            dd_status = "tripped"
            dd_detail = f"账户自高点回撤 {dd:.1%} > {TRIGGER_B_DRAWDOWN:.0%} 阈值"
        else:
            dd_status = "ok"
            dd_detail = f"账户自高点回撤 {dd:.1%} ≤ {TRIGGER_B_DRAWDOWN:.0%} 阈值"

    return [
        CircuitBreakerEvaluation(
            key="clv",
            label="CLV 显著衰减 (50 注窗)",
            status=clv_status,
            detail=clv_detail,
        ),
        CircuitBreakerEvaluation(
            key="drawdown",
            label="账户最大回撤 (>10%)",
            status=dd_status,
            detail=dd_detail,
        ),
        CircuitBreakerEvaluation(
            key="sentinel",
            label="断点哨兵与锚点健康",
            status=sentinel_status,
            detail=sentinel_detail or "周级断点哨兵观测中",
        ),
    ]
