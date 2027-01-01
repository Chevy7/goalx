"""Bet 生命周期用例：建注（同场串关校验）、资格判定与购买回录（票级，live 扣款）。"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from goalx_backend.betting import approval
from goalx_backend.betting import store as bt_store
from goalx_backend.betting.snapshot import build_ev_snapshot
from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import quote_evidence
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.errors import GoalxError
from goalx_backend.markets import max_parlay_legs_for_markets
from goalx_backend.modelling import calibrated
from goalx_backend.models import (
    EDGE_SOURCES,
    PRICE_SOURCE_MANUAL_RESEARCH,
    PRICE_SOURCE_SYSTEM_PAPER,
    PRICE_SOURCES,
    BetMode,
    DecisionStage,
    EvenTicketYuan,
    LegInput,
    MarketKind,
)

# 价格来源三分类词表在 models.py（store 与本用例层共用，ADR-0008 归属）；
# 语义注释见彼处。OFFICIAL_PAPER 语义：
# - system_paper 系统纸面决策：服务器重取报价验证，腿级证据身份落
#   bet_legs.snapshot_id——正式纸面成绩面的完整成员；
# - manual_research 手工研究假设：明确排除出正式可执行性验证/成绩面；
# - 历史 NULL（人裁决 2026-11-02 不回溯打标）：维持既有面不追溯排除
#   （"仅新记录生效"），只排除显式 manual_research。
# 客户端价与服务器价相等容差（同一十进制字面量解析，只防浮点尾差）
_ODDS_EPSILON = 1e-9


def _legacy_reads(conn: sqlite3.Connection) -> quote_evidence.QuoteReads:
    """缺省 reader（恒 legacy）——票 07 迁移期保持测试缺省调用方语义不变。"""
    return quote_evidence.QuoteReads.legacy(conn)


def is_official_paper(row: sqlite3.Row) -> bool:
    """
    该注是否进正式纸面成绩面（消费侧判据：paper 且非 manual_research）。

    历史 NULL 注不回溯排除（裁决③"仅新记录生效"）；system_paper 完整
    成员、NULL 维持既有面。manual_research 由 review_views 与
    settled_purchased_bets 两处消费点强制排除。
    """
    return str(row["mode"]) == "paper" and (
        row["price_source"] != PRICE_SOURCE_MANUAL_RESEARCH
    )


class SameFixtureParlayError(GoalxError, ValueError):
    """竞彩禁止同场串关（研究 01）。"""

    default_error_code = "SAME_FIXTURE_PARLAY"
    default_http_status = 400


class BetEligibilityError(GoalxError, ValueError):
    """had 选择/锁定不满足服务端共享证据资格（票 36；界面禁用不替代本判定）。"""

    default_error_code = "BET_ELIGIBILITY_ERROR"
    default_http_status = 400


class ReceiptConflictError(GoalxError, ValueError):
    """执行回执冲突：重复回录、已购注弃单或已结注回录（HTTP 409）。"""

    default_error_code = "RECEIPT_CONFLICT"
    default_http_status = 409


class IntentConflictError(GoalxError):
    """
    同 client_request_id 已绑定不同提交意图（票 09）。

    域层重放判定（预检与 UNIQUE 竞态两路）发现既有注指纹与本次提交指纹
    不符时抛出；HTTP 层映射 409 并以 detail() 附原注摘要。
    """

    default_error_code = "INTENT_CONFLICT"
    default_http_status = 409

    def __init__(self, bet_id: int, mode: str, stake: float) -> None:
        self.bet_id = bet_id
        self.mode = mode
        self.stake = stake
        super().__init__(
            f"client_request_id 已绑定另一提交意图：原注 #{bet_id}（{mode} ¥{stake}）"
            + "已建立，本次新意图未建注——换新键另建或按原意图重提"
        )

    def detail(self) -> dict[str, object]:
        """409 载荷（消息 + 原注摘要，恢复原结果用）。"""
        return {
            "message": str(self),
            "existing_bet": {
                "id": self.bet_id,
                "mode": self.mode,
                "stake": self.stake,
            },
        }


class LegQuoteView(BaseModel):
    """一腿的服务器当前报价（价变 409 载荷）。"""

    fixture_id: int
    selection_code: str
    server_odds: float
    snapshot_id: int
    observed_at: str


class BetDraft(BaseModel):
    """一注建议/回录的输入（API 反序列化后）。"""

    mode: BetMode
    stake: EvenTicketYuan
    legs: list[LegInput] = Field(min_length=1)
    strategy_version: str | None = None
    # 边缘来源标签（edge-program 票 01）：auto-v2 探针注声明；None=不落
    edge_source: str | None = None
    # 客户端建注幂等键（票 06）：同键重复提交不落双行（撞唯一索引回带）
    client_request_id: str | None = Field(default=None, max_length=200)
    # 提交意图指纹（票 09）：键带则随行落库，重放比对防同键吞改
    intent_fingerprint: str | None = None


def intent_fingerprint(mode: BetMode, stake: float, legs: list[LegInput]) -> str:
    """
    提交意图规范化指纹（票 09，人裁决 2026-11-04）。

    业务字段规范形（mode/stake + 逐腿 fixture/selection/market，含
    goal_line 市场线）排序后哈希——腿序无关、不含 locked_odds（价随确认
    重绑，非意图）与 note 等自由文本。建注时由提交载荷计算一次落库；
    重放时重算比对，不读回绑后的行（比较对象=不可变原始提交快照）。
    stake 归一 float（int/float 同值同哈希）；goal_line 排序键 None 在前
    （None 与 float 不可比，correctness F1）。
    """
    canon = {
        "mode": mode.value,
        "stake": float(stake),
        "legs": sorted(
            (
                {
                    "fixture_id": leg.fixture_id,
                    "market_code": leg.market_code,
                    "selection_code": leg.selection_code,
                    "goal_line": leg.goal_line,
                }
                for leg in legs
            ),
            key=lambda item: (
                item["fixture_id"],
                item["market_code"],
                item["selection_code"],
                item["goal_line"] is None,
                item["goal_line"] or 0.0,
            ),
        ),
    }
    payload = json.dumps(canon, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ActualLegOdds(BaseModel):
    """真实回录时一腿的实际赔率（按 fixture 定位；一注内 fixture 不重复）。"""

    fixture_id: int
    odds: float = Field(gt=0, allow_inf_nan=False)


class ActualTerms(BaseModel):
    """一注的实际执行条款；结算按实际条款，原建议快照保留可追溯。"""

    # 金额约束收敛到域模型（审计批C 附录⑦；W0-3 Bug 4 强制偶数整数元）
    stake: EvenTicketYuan
    leg_odds: list[ActualLegOdds] = Field(default_factory=list)


class PriceMismatchError(GoalxError, ValueError):
    """
    纸面价与服务器当前有效报价不一致（票 04 裁决①：返回新价要求确认）。

    current_quotes=价变腿的服务器现价——调用方（HTTP 层）以 409 呈现，
    客户端确认后按 server_odds 重提（或显式 allow_manual_price 走研究
    假设类）。
    """

    default_error_code = "PRICE_MISMATCH"
    default_http_status = 409

    def __init__(self, current_quotes: list[LegQuoteView]) -> None:
        self.current_quotes = current_quotes

        parts = ", ".join(
            f"{q.fixture_id} {q.selection_code}: {q.server_odds}"
            for q in current_quotes
        )  # 快照身份在结构化 current_quotes 里，消息只给人读
        super().__init__(f"报价已变: {parts}")


def resolve_paper_price(
    conn: sqlite3.Connection, legs: list[LegInput]
) -> tuple[list[LegInput], str, list[LegQuoteView]]:
    """
    纸面建注价绑定（票 04 + 全五玩法内容寻址扩展）：按共享证据面重取当前有效官方报价。

    返回 ``(腿(绑定后), price_source, 价变腿)``：

    - ``had`` 腿维持三向齐全约束，非 ``had`` 腿（``hhad / crs / ttg / hafu``）按
      ``selection_quote_binding`` 精确绑定（``hhad`` 对齐 ``goal_line``）；
    - 同价腿固化 ``snapshot_id`` 与 ``observation_sha256`` 等内容寻址凭证；
    - 价变腿记入 ``mismatches``（未显式 ``allow_manual_price`` 时 409），且在
      手工异价假设通道下绝不伪造绑定异价快照哈希；
    - ``system_paper`` vs ``manual_research`` 分类规则维持既有口径不变。
    """
    moment = utc_now_iso()
    bound: list[LegInput] = []
    mismatches: list[LegQuoteView] = []
    all_bound = True
    for leg in legs:
        row = _leg_binding(conn, leg, moment)
        if row is None:
            all_bound = False
            bound.append(leg)
            continue
        if math.isclose(leg.locked_odds, row.odds, rel_tol=_ODDS_EPSILON):
            bound.append(
                leg.model_copy(
                    update={
                        "snapshot_id": row.snapshot_id,
                        "observation_sha256": row.observation_sha256,
                        "quote_source": row.quote_source,
                        "quote_observed_at": row.quote_observed_at,
                    }
                )
            )
        else:
            mismatches.append(
                LegQuoteView(
                    fixture_id=leg.fixture_id,
                    selection_code=leg.selection_code,
                    server_odds=row.odds,
                    snapshot_id=row.snapshot_id,
                    observed_at=row.observed_at,
                )
            )
            bound.append(leg)
    if all_bound and not mismatches and all(leg.valuation_id is None for leg in legs):
        # Same-price manual records keep drift protection without entering validation.
        bound = [leg.model_copy(update={"recheck_price": True}) for leg in bound]
    all_had = all(leg.market_code == "had" for leg in legs)
    source = (
        PRICE_SOURCE_SYSTEM_PAPER
        if all_bound
        and all_had
        and not mismatches
        and all(leg.valuation_id for leg in legs)
        else PRICE_SOURCE_MANUAL_RESEARCH
    )
    return bound, source, mismatches


def rebind_paper_price(
    conn: sqlite3.Connection,
    legs: list[LegInput],
    *,
    allow_update: bool,
    moment: str | None = None,
) -> list[LegInput]:
    """
    纸面锁定（票级回录）时的价重验（票 04 范围①"确认时"，覆盖全五种固定赔率玩法）。

    锁定即正式赛前决策：与建注间隔内报价可能已动。价变且未确认更新 →
    raise PriceMismatchError（409 返回新价）；allow_update=True = 客户端
    已确认按服务器价落库——locked_odds 刷新为当前有效价并重绑快照及内容寻址身份。
    不可绑腿维持原样（锁定时点资格校验另由 validate_selections 把关）。
    moment=决策时刻（票 09 五价记录传入同刻，保证 decision 阶段价与重绑
    同一 PIT 面；缺省取当下）。
    """
    moment = moment or utc_now_iso()
    mismatches: list[LegQuoteView] = []
    rebound: list[LegInput] = []
    for leg in legs:
        row = _leg_binding(conn, leg, moment)
        if row is None:
            rebound.append(leg)
            continue
        if math.isclose(leg.locked_odds, row.odds, rel_tol=_ODDS_EPSILON):
            rebound.append(
                leg.model_copy(
                    update={
                        "snapshot_id": row.snapshot_id,
                        "observation_sha256": row.observation_sha256,
                        "quote_source": row.quote_source,
                        "quote_observed_at": row.quote_observed_at,
                    }
                )
            )
        else:
            mismatches.append(
                LegQuoteView(
                    fixture_id=leg.fixture_id,
                    selection_code=leg.selection_code,
                    server_odds=row.odds,
                    snapshot_id=row.snapshot_id,
                    observed_at=row.observed_at,
                )
            )
            rebound.append(
                leg.model_copy(
                    update={
                        "locked_odds": row.odds,
                        "snapshot_id": row.snapshot_id,
                        "observation_sha256": row.observation_sha256,
                        "quote_source": row.quote_source,
                        "quote_observed_at": row.quote_observed_at,
                    }
                )
            )
    if mismatches and not allow_update:
        raise PriceMismatchError(mismatches)
    return rebound


def _validate_labels(price_source: str | None, edge_source: str | None) -> None:
    """建注标签词表守卫：price_source 三分类 + edge_source 五枚举。"""
    if price_source is not None and price_source not in PRICE_SOURCES:
        raise ValueError(f"未知 price_source: {price_source}")
    if edge_source is not None and edge_source not in EDGE_SOURCES:
        raise ValueError(f"未知 edge_source: {edge_source}")


def check_parlay_legs(legs: list[LegInput]) -> None:
    """校验无同场串关且未超分玩法腿数上限（W0-3 Bug 4）。"""
    seen: set[int] = set()
    for leg in legs:
        if leg.fixture_id in seen:
            raise SameFixtureParlayError(f"fixture {leg.fixture_id} 重复出现在串关中")
        seen.add(leg.fixture_id)
    if len(legs) > 1:
        cap = max_parlay_legs_for_markets(leg.market_code for leg in legs)
        if len(legs) > cap:
            raise BetEligibilityError(f"串关腿数 {len(legs)} 超出玩法上限 {cap}")


def _record_auto_confirm_stages(
    conn: sqlite3.Connection,
    bet_id: int,
    legs: list[LegInput],
    *,
    recorded_at: str,
) -> None:
    """auto-v2 自动锁单纸面注落 confirm 价阶段（打通 official_paper_decision_legs）。"""
    for leg in legs:
        bt_store.record_price_stage(
            conn,
            bet_id,
            leg.fixture_id,
            leg.selection_code,
            "confirm",
            odds=leg.locked_odds,
            snapshot_id=leg.snapshot_id,
            recorded_at=recorded_at,
            observation_sha256=leg.observation_sha256,
            quote_source=leg.quote_source,
            quote_observed_at=leg.quote_observed_at,
        )


def _bind_matching_live_legs(
    conn: sqlite3.Connection,
    legs: list[LegInput],
    moment: str,
) -> list[LegInput]:
    """
    真金建注同价内容寻址补齐：当腿未附带哈希且盘上存在同价有效官方快照时绑定凭证。

    人工异价回录（无匹配服务器同价快照）保持 ``observation_sha256 = None``，绝不伪造。
    """
    out: list[LegInput] = []
    for leg in legs:
        if leg.observation_sha256 is not None:
            out.append(leg)
            continue
        row = _leg_binding(conn, leg, moment)
        if row is not None and math.isclose(
            leg.locked_odds, row.odds, rel_tol=_ODDS_EPSILON
        ):
            out.append(
                leg.model_copy(
                    update={
                        "snapshot_id": (
                            leg.snapshot_id
                            if leg.snapshot_id is not None
                            else row.snapshot_id
                        ),
                        "observation_sha256": row.observation_sha256,
                        "quote_source": row.quote_source,
                        "quote_observed_at": row.quote_observed_at,
                    }
                )
            )
        else:
            out.append(leg)
    return out


def create_bet_with_legs(
    conn: sqlite3.Connection,
    draft: BetDraft,
    *,
    reads: quote_evidence.QuoteReads | None = None,
    price_source: str | None = None,
    decision_stage: DecisionStage | None = None,
    placed_at: str | None = None,
) -> int:
    """
    建注（含校验：竞彩禁止同场串关）；返回 bet id。

    建注即落注级 EV 快照（票 41）：锁定时刻的欧共识/模型双口径概率与
    EV——口径不可得存 None，事后不倒填。price_source 由 API 层经
    resolve_paper_price 裁定（live=live_backfill；缺省不落标签=旧行为，
    仅供既有内部调用）。

    幂等（票 06/09）：draft.client_request_id 带键且已有同键注 → 意图
    相符直接回带既有注 id（不落双行）；指纹不符（改金额/模式/选注）
    抛 IntentConflictError——预检与撞唯一索引的并发竞态两路同比对，
    竞态窗内不静默回旧。
    """
    _validate_labels(price_source, draft.edge_source)
    if draft.client_request_id is not None:
        existing = replay_bet_id(
            conn, draft.client_request_id, draft.intent_fingerprint
        )
        if existing is not None:
            return existing
    check_parlay_legs(draft.legs)
    with atomic(conn):
        discovery_at = utc_now_iso()
        legs_to_store = (
            _bind_matching_live_legs(conn, draft.legs, discovery_at)
            if draft.mode is BetMode.LIVE
            else draft.legs
        )
        snapshot = build_ev_snapshot(
            conn,
            legs_to_store,
            as_of=discovery_at,
            reads=reads if reads is not None else _legacy_reads(conn),
        )
        try:
            bet = bt_store.create_bet(
                conn,
                draft.mode,
                MarketKind.FIXED,
                draft.stake,
                decision_stage=decision_stage,
                placed_at=placed_at,
                strategy_version=draft.strategy_version,
                edge_source=draft.edge_source,
                ev_snapshot=snapshot,
                price_source=price_source,
                client_request_id=draft.client_request_id,
                intent_fingerprint=draft.intent_fingerprint,
            )
        except sqlite3.IntegrityError as exc:
            existing = _existing_for_request_race(conn, exc, draft)
            if existing is None:
                raise
            return existing
        for leg in legs_to_store:
            if fx_store.get_fixture(conn, leg.fixture_id) is None:
                raise sqlite3.IntegrityError(
                    f"FOREIGN KEY constraint failed: fixture_id={leg.fixture_id}"
                )
            bt_store.add_leg(conn, bet, leg)
        if draft.mode is BetMode.PAPER:
            _record_discovery_stages(conn, bet, legs_to_store, recorded_at=discovery_at)
            if decision_stage is DecisionStage.LOCKED_PAPER:
                _record_auto_confirm_stages(
                    conn, bet, legs_to_store, recorded_at=placed_at or discovery_at
                )
    return bet


def replay_bet_id(
    conn: sqlite3.Connection,
    client_request_id: str | None,
    fingerprint: str | None,
) -> int | None:
    """
    同键重放判定（票 06/09 单源；审计批C 附录⑦ 收敛）。

    API 预检与域层建注/竞态两路共用：既有注同意图（或任一侧无指纹可比对
    →降级旧回带）→ 回带 id；异意图 → IntentConflictError（不静默回旧）；
    无既有注 → None。
    """
    if not client_request_id:  # None/"" 不入幂等查询——历史 "" 键行不被新注误撞
        return None
    existing_id = bt_store.bet_id_for_request(conn, client_request_id)
    if existing_id is None:
        return None
    row = bt_store.get_bet(conn, existing_id)
    if row is None:
        return None
    stored = row["intent_fingerprint"]
    if stored is not None and fingerprint is not None and stored != fingerprint:
        raise IntentConflictError(int(row["id"]), str(row["mode"]), float(row["stake"]))
    return int(row["id"])


def _existing_for_request_race(
    conn: sqlite3.Connection, exc: sqlite3.IntegrityError, draft: BetDraft
) -> int | None:
    """
    并发竞态判别（票 06/09）：同 client_request_id 唯一冲突 → 回带既有注 id。

    判别 = UNIQUE 错误码 + 列名；非同键竞态（或键未带、回查落空）返回
    None 由调用方重抛——任何其他唯一冲突照常冒出。同键竞态与预检同一
    指纹比对（票 09）：并发窗内异意图同样抛 IntentConflictError，不静默回旧。
    """
    request_id = draft.client_request_id
    same_key_race = (
        request_id is not None
        and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_CONSTRAINT_UNIQUE
        and "client_request_id" in str(exc)
    )
    if not same_key_race or request_id is None:
        return None
    return replay_bet_id(conn, request_id, draft.intent_fingerprint)


def _record_discovery_stages(
    conn: sqlite3.Connection,
    bet_id: int,
    legs: list[LegInput],
    *,
    recorded_at: str,
) -> None:
    """
    五价·发现价（票 09 预注册 §3）落行。

    候选入篮提交时刻的承载价与建注绑定身份；manual/system 同记（记录
    无偏，读数侧分母过滤）。live 不记。
    """
    for leg in legs:
        bt_store.record_price_stage(
            conn,
            bet_id,
            leg.fixture_id,
            leg.selection_code,
            "discovery",
            odds=leg.locked_odds,
            snapshot_id=leg.snapshot_id,
            recorded_at=recorded_at,
            observation_sha256=leg.observation_sha256,
            quote_source=leg.quote_source,
            quote_observed_at=leg.quote_observed_at,
        )


def market_eligibility_problem(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    as_of: str,
    *,
    requires_single: bool,
) -> str | None:
    """
    玩法级销售资格单源判定（edge-audit-20261109 票 14）。

    返回 None=该玩法该场在 as_of 时点可投；否则返回拒绝理由（词表与
    had 深链一致：sale_status_unknown / sale_stopped / sale_not_on_sale /
    sale_window_closed / sale_status_unknown_value / single_ineligible /
    single_unknown）。预筛（auto_strategy.anchor_candidates）与下游建注
    资格链（validate_selections 非 had 腿）两处引用、一处定义。

    语义以官方规则为准，此处为仪器可达的近似口径（docstring 随口径同步）：
    - 在售状态 = latest_sale_status_asof 共享读（市场级行优先于比赛级
      行、observed_at≤as_of）——市场行缺失的玩法退化为比赛级行；比赛级
      停售（探测行）晚于玩法行时不被读为停售，这是共享读的既有取舍
      （had 深链同口径），本票不另造语义。玩法停售（单池下架）在采集
      面只表现为市场块消失，仪器不可分辨——近似为「沿用玩法行最后态」。
    - 单关资格 = 命中行 single_eligible（poolList 池级单固，ingest 票
      wb-04/38 链）；未知即拒（票 35 验收 4 同纪律）。串关腿
      （requires_single=False）不看单关资格。
    - 开球/报价新鲜度不在本谓词：had 腿深链 adjudicate_had_quote 司其
      职，非 had 腿的深链验证不在本票范围。

    仅前向生效：资格未齐的历史记录不追溯改判——既有已建/已结注不回扫
    重判，本谓词只在新建注/锁定动作时点消费。
    """
    sale = fx_store.latest_sale_status_asof(conn, fixture_id, market_code, as_of)
    problem: str | None
    if sale is None:
        problem = "sale_status_unknown"
    elif (state := str(sale["sale_state"])) == "stopped":
        problem = "sale_stopped"
    elif state == "not_on_sale":
        phase = fx_store.sale_window_phase(
            as_of, anchor=fx_store.sale_window_anchor_for(conn, as_of)
        )
        problem = fx_store.not_on_sale_reject_reason(phase)
    elif state != "on_sale":
        problem = "sale_status_unknown_value"
    elif requires_single and sale["single_eligible"] is None:
        problem = "single_unknown"
    elif requires_single and not bool(sale["single_eligible"]):
        problem = "single_ineligible"
    else:
        problem = None
    return problem


def validate_selections(
    conn: sqlite3.Connection,
    legs: list[LegInput],
    *,
    as_of: str | None = None,
    reads: quote_evidence.QuoteReads | None = None,
) -> None:
    """
    选择资格链（票 36 入口/锁定再校验；edge-audit 票 14 补玩法级验证）。

    - 任一 had 腿判定 rejected（停售/已开赛/三向不全/源过期/场次不存在）→ 拒绝；
    - 单关（仅一腿且为 had）须 single_eligible 为 True，未知按拒绝；
    - 串关在同一 as_of 判定全部腿，即共同可购买时点；
    - 非 had 腿（hhad/ttg/crs/hafu…）走 market_eligibility_problem 玩法级
      判定（在售 + 单腿时单关资格）——外部审计缺陷 5 的下游半边：此前非
      had 腿完全跳过验证，had 在售即可携 ttg 停售腿过闸。仅前向生效，
      历史已建注不追溯改判。

    票 07：reads=域内下传 reader；缺省 legacy（无 corpus 链解析）。
    """
    moment = as_of or utc_now_iso()
    reader = reads if reads is not None else _legacy_reads(conn)
    had_legs = [leg for leg in legs if leg.market_code == "had"]
    problems: list[str] = []
    for leg in had_legs:
        verdict = reader.adjudicate_had_quote(leg.fixture_id, moment)
        if verdict.status == "rejected":
            problems.append(
                f"fixture {leg.fixture_id} 不可投: {', '.join(verdict.reasons)}"
            )
        elif (
            len(had_legs) == 1
            and len(legs) == 1
            and verdict.single_eligible is not True
        ):
            problems.append(
                f"fixture {leg.fixture_id} 非单固(单关须 single_eligible=true)"
            )
    for leg in legs:
        if leg.market_code == "had":
            continue  # 深链已判
        problem = market_eligibility_problem(
            conn,
            leg.fixture_id,
            leg.market_code,
            moment,
            requires_single=len(legs) == 1,
        )
        if problem is not None:
            problems.append(
                f"fixture {leg.fixture_id} {leg.market_code} 玩法资格不符: {problem}"
            )
    if problems:
        raise BetEligibilityError("; ".join(problems))


def _apply_actual_terms(
    conn: sqlite3.Connection, bet: sqlite3.Row, actual: ActualTerms
) -> float:
    """记录一注的实际执行条款并返回有效注金（建议快照不动）。"""
    leg_fixtures = {int(leg["fixture_id"]) for leg in json.loads(bet["legs"])}
    unknown_legs = {o.fixture_id for o in actual.leg_odds} - leg_fixtures
    if unknown_legs:
        raise ValueError(
            f"bet {bet['id']} actuals 引用了不存在的腿 fixture: {sorted(unknown_legs)}"
        )
    if len({o.fixture_id for o in actual.leg_odds}) != len(actual.leg_odds):
        # correctness F1：重复 fixture 两处落库口径分裂（actual_odds 后写
        # 覆盖、时间线首写吸收）——同事件两份矛盾的账，fail-loud 拒收
        raise ValueError(f"bet {bet['id']} actuals 存在重复腿 fixture，拒绝回录")
    bt_store.set_actual_terms(
        conn,
        int(bet["id"]),
        actual.stake,
        {o.fixture_id: o.odds for o in actual.leg_odds},
    )
    for o in actual.leg_odds:
        # 五价·票面价（票 09 预注册 §3）：实际条款是人工录入，无快照身份
        # （snapshot_id 恒 NULL——诚实记缺，不虚构绑定）；recorded_at 恒
        # 服务器时钟——placed_at 是客户端可回填字段，不作阶段时刻
        # （correctness F3）
        bt_store.record_price_stage(
            conn,
            int(bet["id"]),
            o.fixture_id,
            _selection_for_fixture(bet, o.fixture_id),
            "ticket",
            odds=o.odds,
            snapshot_id=None,
            recorded_at=utc_now_iso(),
        )
    return actual.stake


def _selection_for_fixture(bet: sqlite3.Row, fixture_id: int) -> str:
    """一注内某 fixture 腿的 selection（actuals 校验已保证存在且唯一）。"""
    for leg in json.loads(bet["legs"]):
        if int(leg["fixture_id"]) == fixture_id:
            return str(leg["selection_code"])
    raise ValueError(f"bet {bet['id']} 无 fixture {fixture_id} 腿")


def _load_purchasable_bets(
    conn: sqlite3.Connection, bet_ids: list[int]
) -> list[sqlite3.Row]:
    """取回可回录的建议注（存在、未购、未结、无资金/结算记录、固定奖金）。"""
    bets: list[sqlite3.Row] = []
    for bet_id in bet_ids:
        bet = bt_store.get_bet(conn, bet_id)
        if bet is None:
            raise LookupError(f"bet {bet_id} 不存在")
        if (
            bet["purchased"]
            or str(bet["decision_stage"]) != DecisionStage.DRAFT.value
            or bet["slip_id"] is not None
            or bet["status"] != "open"
        ):
            raise ValueError(f"bet {bet_id} 已购、已绑定或已结, 不能再次回录")
        if bt_store.has_settlement_or_bankroll_event(conn, bet_id):
            raise ValueError(f"bet {bet_id} 已有结算或资金记录, 请人工核查")
        if bet["market_kind"] != "fixed":
            raise ValueError("奖池奖金尚未支持, 不能回录")
        bets.append(bet)
    return bets


def _leg_binding(
    conn: sqlite3.Connection, leg: LegInput, moment: str
) -> quote_evidence.QuoteBinding | None:
    """该腿有效报价绑定（had 三向齐；非 had 单选绑定，hhad 对齐 goal_line）。"""
    if leg.market_code == "had":
        binding = quote_evidence.had_quote_binding(conn, leg.fixture_id, moment)
        return binding.get(leg.selection_code) if binding is not None else None
    return quote_evidence.selection_quote_binding(
        conn,
        leg.fixture_id,
        leg.market_code,
        leg.selection_code,
        moment,
        goal_line=leg.goal_line,
    )


def _bet_legs(bet: sqlite3.Row) -> list[LegInput]:
    """注行 legs JSON → LegInput 列表（回录路径重建腿输入）。"""
    return [
        LegInput(
            fixture_id=int(leg["fixture_id"]),
            market_code=str(leg["market_code"]),
            selection_code=str(leg["selection_code"]),
            locked_odds=float(leg["locked_odds"]),
            snapshot_id=leg.get("snapshot_id"),
            observation_sha256=leg.get("observation_sha256"),
            quote_source=leg.get("quote_source"),
            quote_observed_at=leg.get("quote_observed_at"),
            goal_line=leg["goal_line"],
            valuation_id=leg.get("valuation_id"),
            recheck_price=leg.get("recheck_price"),
        )
        for leg in json.loads(bet["legs"])
    ]


def _rebind_paper_legs(
    conn: sqlite3.Connection, bets: list[sqlite3.Row], allow_price_update: bool
) -> None:
    """
    锁定时价重验落库（票 04；调用方已在同票事务内）。

    系统估值与跟价研究注均重验，价变未确认 raise PriceMismatchError（整票
    回滚）；确认则 locked_odds/snapshot_id 刷新为决策时点服务器价；
    价格一致也刷新快照身份（锁定时点才是决策时点）。手工研究假设/
    历史未分类自定价，不重验不改写。

    票 09：重验同刻落 decision 阶段行（服务器重绑有效价；绑不上记
    NULL 价——事件发生价缺）。409 未确认路径整票回滚不留时间线行
    （未确认=未决策，预注册 §8）。
    """
    for bet in bets:
        legs = _bet_legs(bet)
        if bet["price_source"] != PRICE_SOURCE_SYSTEM_PAPER and not all(
            leg.recheck_price for leg in legs
        ):
            continue
        decision_at = utc_now_iso()
        rebound = rebind_paper_price(
            conn, legs, allow_update=allow_price_update, moment=decision_at
        )
        bet_id = int(bet["id"])
        for leg, new in zip(legs, rebound, strict=True):
            binding = _leg_binding(conn, leg, decision_at)
            bt_store.record_price_stage(
                conn,
                bet_id,
                leg.fixture_id,
                leg.selection_code,
                "decision",
                odds=binding.odds if binding is not None else None,
                snapshot_id=binding.snapshot_id if binding is not None else None,
                recorded_at=decision_at,
                observation_sha256=(
                    binding.observation_sha256 if binding is not None else None
                ),
                quote_source=binding.quote_source if binding is not None else None,
                quote_observed_at=(
                    binding.quote_observed_at if binding is not None else None
                ),
            )
            if leg != new:
                bt_store.update_leg_price_binding(
                    conn,
                    bet_id,
                    new.fixture_id,
                    new.locked_odds,
                    new.snapshot_id,
                    observation_sha256=new.observation_sha256,
                    quote_source=new.quote_source,
                    quote_observed_at=new.quote_observed_at,
                )


def _record_confirm_stages(
    conn: sqlite3.Connection, bets: list[sqlite3.Row], confirm_at: str
) -> None:
    """
    五价·确认价（票 09 预注册 §3）：锁票落库后按 bet_legs 终态记录。

    system_paper 与重验同刻同取价，恒等是设计事实（可审计证明确认价=
    服务器决策价）；manual/历史 NULL 承载客户端价（其 decision 行缺）。
    须在 _rebind_paper_legs 之后调用（bet_legs 已刷新为终态）。
    """
    for bet in bets:
        bet_id = int(bet["id"])
        for leg in bt_store.legs_for_bet(conn, bet_id):
            bt_store.record_price_stage(
                conn,
                bet_id,
                int(leg["fixture_id"]),
                str(leg["selection_code"]),
                "confirm",
                odds=float(leg["locked_odds"]),
                snapshot_id=leg["snapshot_id"],
                recorded_at=confirm_at,
                observation_sha256=leg["observation_sha256"],
                quote_source=leg["quote_source"],
                quote_observed_at=leg["quote_observed_at"],
            )


def _check_lock(
    conn: sqlite3.Connection,
    bets: list[sqlite3.Row],
    verified: dict[int, approval.Approval],
    allow_price_update: bool,
) -> None:
    for bet in bets:
        checked = verified[int(bet["id"])]
        if checked.revision is None and allow_price_update:
            current = bt_store.get_bet(conn, int(bet["id"]))
            if current is None:
                raise ValueError("bet disappeared")
            checked = approval.Approval(_bet_legs(current), None)
        approval.check_menu(
            conn,
            checked,
            manual_price=bet["price_source"] == PRICE_SOURCE_MANUAL_RESEARCH,
        )


def record_purchase(
    conn: sqlite3.Connection,
    bet_ids: list[int],
    placed_at: str | None = None,
    actuals: dict[int, ActualTerms] | None = None,
    *,
    allow_price_update: bool = False,
    reads: quote_evidence.QuoteReads | None = None,
    loaded_calibration: calibrated.LoadedCalibration | None = None,
) -> int:
    """
    票级回录：勾选实际购买子集，生成一张票；live 注按实际条款扣减 bankroll。

    paper 锁定即正式赛前决策（票 04）：同事务内重验服务器当前有效报价——
    价变且未确认（allow_price_update=False）raise PriceMismatchError 整票
    回滚；确认更新则 locked_odds/snapshot_id 刷新为决策时点服务器价。

    had 资格校验在本事务内执行（票 36 锁定再校验；审计批C 附录④ 自 API
    层挪入）：校验与落库之间不再有 TOCTOU 窗，非 API 调用者同样受校验。
    """
    if not bet_ids or len(set(bet_ids)) != len(bet_ids):
        raise ValueError("bet_ids 必须非空且不能重复")
    terms = actuals or {}
    initial = _load_purchasable_bets(conn, bet_ids)
    verified = {
        int(bet["id"]): approval.revalue(
            conn,
            _bet_legs(bet),
            float(bet["stake"]),
            datetime.now(UTC),
            loaded_calibration=loaded_calibration,
        )
        for bet in initial
        if bet["mode"] == "paper" and not terms
    }
    with atomic(conn):
        at = placed_at or utc_now_iso()
        bets = _load_purchasable_bets(conn, bet_ids)
        modes = {str(bet["mode"]) for bet in bets}
        if len(modes) != 1:
            raise ValueError("一张票内 mode 必须一致")
        mode = BetMode(modes.pop())
        unknown = set(terms) - set(bet_ids)
        if unknown:
            raise ValueError(f"actuals 引用了不在本票内的 bet: {sorted(unknown)}")
        if mode is BetMode.PAPER:
            # 票 01：paper 价格链单一真相=服务器绑定价，实际条款只属于 live
            # 回录；手工情景价走 manual_research 分类建注，不经 actuals 旁路。
            # 在产生时间线/绑定票据之前拒绝，事务回滚保证零部分写入。
            if terms:
                raise ValueError(
                    "paper 注不接受实际条款(actuals); 手工情景走 manual_research 分类"
                )
            for bet in bets:
                validate_selections(
                    conn,
                    _bet_legs(bet),
                    reads=reads if reads is not None else _legacy_reads(conn),
                )
            _rebind_paper_legs(conn, bets, allow_price_update)
            _check_lock(conn, bets, verified, allow_price_update)
            _record_confirm_stages(conn, bets, confirm_at=utc_now_iso())
        slip = bt_store.create_slip(conn, mode, placed_at=at)
        bt_store.attach_bets_to_slip(conn, slip, bet_ids, at)
        for bet in bets:
            bet_id = int(bet["id"])
            actual = terms.get(bet_id)
            effective_stake = (
                _apply_actual_terms(conn, bet, actual)
                if actual is not None
                else float(bet["stake"])
            )
            if mode is BetMode.LIVE:
                bt_store.record_bankroll_event(
                    conn,
                    "bet_stake",
                    -effective_stake,
                    bet_id=bet_id,
                    slip_id=slip,
                    note=f"slip {slip}",
                )
    return slip


class ExecutionReceiptDraft(BaseModel):
    """线下体彩店执行回执输入（``purchased`` 或 ``aborted_below_floor``）。"""

    outcome: str
    terminal_odds: float
    walk_away_floor: float | None = None
    printed_stake: EvenTicketYuan | None = None
    printed_at: str | None = None
    leg_actual_odds: dict[int, float] | None = None
    note: str | None = None


def _resolve_receipt_leg_odds(
    bet_id: int,
    raw_legs: list[dict[str, object]],
    terminal_odds: float,
    leg_actual_odds: dict[int, float] | None,
) -> dict[int, float]:
    """校验并映射实票单腿赔率。"""
    leg_fixtures = {int(str(leg["fixture_id"])) for leg in raw_legs}
    odds_by_fixture: dict[int, float] = {}
    if leg_actual_odds:
        unknown = set(leg_actual_odds) - leg_fixtures
        if unknown:
            raise ValueError(
                f"bet {bet_id} leg_actual_odds 引用了不存在的腿 fixture: "
                f"{sorted(unknown)}"
            )
        for fid, odds in leg_actual_odds.items():
            if not math.isfinite(odds) or odds <= 1.0:
                raise ValueError(f"实票单腿赔率须 > 1.0，收到 {odds}")
            odds_by_fixture[int(fid)] = round(float(odds), 4)
    elif len(raw_legs) == 1:
        odds_by_fixture[int(str(raw_legs[0]["fixture_id"]))] = round(
            float(terminal_odds), 4
        )
    return odds_by_fixture


def _commit_live_shop_purchase(
    conn: sqlite3.Connection,
    bet: sqlite3.Row,
    raw_legs: list[dict[str, object]],
    draft: ExecutionReceiptDraft,
    *,
    effective_stake: float,
    at: str,
    recorded_at: str,
) -> tuple[int, float]:
    """真金注实票原子建票、记条款并扣减 Bankroll。"""
    bet_id = int(bet["id"])
    if (
        bool(bet["purchased"])
        or bet["slip_id"] is not None
        or bt_store.has_settlement_or_bankroll_event(conn, bet_id)
    ):
        raise ReceiptConflictError(f"bet {bet_id} 已购或已有资金记录，禁止重复扣款")
    odds_by_fixture = _resolve_receipt_leg_odds(
        bet_id, raw_legs, draft.terminal_odds, draft.leg_actual_odds
    )
    slip_id = bt_store.create_slip(conn, BetMode.LIVE, placed_at=at, note=draft.note)
    bt_store.attach_bets_to_slip(conn, slip_id, [bet_id], at)
    bt_store.set_actual_terms(conn, bet_id, effective_stake, odds_by_fixture)
    for fid, odds in odds_by_fixture.items():
        bt_store.record_price_stage(
            conn,
            bet_id,
            fid,
            _selection_for_fixture(bet, fid),
            "ticket",
            odds=odds,
            snapshot_id=None,
            recorded_at=recorded_at,
        )
    bt_store.record_bankroll_event(
        conn,
        "bet_stake",
        -effective_stake,
        bet_id=bet_id,
        slip_id=slip_id,
        note=f"shop receipt slip {slip_id}",
    )
    return slip_id, -effective_stake


def _receipt_ev_delta(
    bet: sqlite3.Row,
    terminal_odds: float,
    decision_joint_odds: float,
) -> float | None:
    """按建注快照参考概率折算实票赔率滑点对应的 EV 变化。"""
    p_ref_raw = bet["snap_prob_model"]
    if p_ref_raw is None:
        p_ref_raw = bet["snap_prob_consensus"]
    if p_ref_raw is None:
        return None
    return round(float(p_ref_raw) * (terminal_odds - decision_joint_odds), 4)


def _load_bet_for_receipt(
    conn: sqlite3.Connection, bet_id: int
) -> tuple[sqlite3.Row, list[dict[str, object]], float]:
    """读取待回录注单并校验未重复回录及玩法边界。"""
    bet = bt_store.get_bet(conn, bet_id)
    if bet is None:
        raise LookupError(f"bet {bet_id} 不存在")
    if bt_store.get_execution_receipt(conn, bet_id) is not None:
        raise ReceiptConflictError(f"bet {bet_id} 已存在执行回执，禁止重复覆盖")
    if str(bet["market_kind"]) != "fixed":
        raise ValueError("奖池票暂不支持线下赔率红线回执")
    raw_legs: list[dict[str, object]] = json.loads(bet["legs"])
    if not raw_legs:
        raise ValueError(f"bet {bet_id} 缺少腿记录")
    decision_joint_odds = math.prod(float(str(leg["locked_odds"])) for leg in raw_legs)
    return bet, raw_legs, decision_joint_odds


def record_execution_receipt(
    conn: sqlite3.Connection,
    bet_id: int,
    draft: ExecutionReceiptDraft,
) -> sqlite3.Row:
    """
    记录线下体彩店执行回执（Ticket 11 / Rule U4，append-only）。

    - ``aborted_below_floor``：仅允许未购未结草稿注，置 ``void`` 且零 Bankroll；
    - ``purchased``：``live`` 扣减 Bankroll，``paper`` 仅记影子滑点。
    """
    if draft.outcome not in ("purchased", "aborted_below_floor"):
        raise ValueError(f"不支持的执行回执结果：{draft.outcome}")
    if not math.isfinite(draft.terminal_odds) or draft.terminal_odds <= 1.0:
        raise ValueError(f"terminal_odds 须 > 1.0，收到 {draft.terminal_odds}")

    # DDL 放在显式写事务外，幂等建表。
    bt_store.ensure_bet_execution_receipts(conn)

    with atomic(conn):
        bet, raw_legs, decision_joint_odds = _load_bet_for_receipt(conn, bet_id)
        slippage_odds = round(draft.terminal_odds - decision_joint_odds, 4)
        slippage_ev_delta = _receipt_ev_delta(
            bet, draft.terminal_odds, decision_joint_odds
        )
        recorded_at = utc_now_iso()
        at = draft.printed_at or recorded_at

        if draft.outcome == "aborted_below_floor":
            if not bt_store.mark_bet_aborted_below_floor(conn, bet_id, recorded_at):
                raise ReceiptConflictError(
                    f"bet {bet_id} 已购、已锁定或已结，无法标记为跌破红线弃单"
                )
            return bt_store.insert_execution_receipt(
                conn,
                bt_store.ExecutionReceiptRecord(
                    bet_id=bet_id,
                    slip_id=None,
                    outcome=draft.outcome,
                    decision_joint_odds=round(decision_joint_odds, 4),
                    walk_away_floor=draft.walk_away_floor,
                    terminal_odds=round(draft.terminal_odds, 4),
                    slippage_odds=slippage_odds,
                    slippage_ev_delta=slippage_ev_delta,
                    printed_stake=None,
                    printed_at=draft.printed_at,
                    bankroll_delta=0.0,
                    note=draft.note,
                    recorded_at=recorded_at,
                ),
            )

        if str(bet["status"]) != "open":
            raise ReceiptConflictError(f"bet {bet_id} 已结算，无法记录出票回执")

        mode = BetMode(str(bet["mode"]))
        effective_stake = (
            float(draft.printed_stake)
            if draft.printed_stake is not None
            else float(bet["stake"])
        )
        slip_id = int(bet["slip_id"]) if bet["slip_id"] is not None else None
        bankroll_delta = 0.0
        if mode is BetMode.LIVE:
            slip_id, bankroll_delta = _commit_live_shop_purchase(
                conn,
                bet,
                raw_legs,
                draft,
                effective_stake=effective_stake,
                at=at,
                recorded_at=recorded_at,
            )

        return bt_store.insert_execution_receipt(
            conn,
            bt_store.ExecutionReceiptRecord(
                bet_id=bet_id,
                slip_id=slip_id,
                outcome=draft.outcome,
                decision_joint_odds=round(decision_joint_odds, 4),
                walk_away_floor=draft.walk_away_floor,
                terminal_odds=round(draft.terminal_odds, 4),
                slippage_odds=slippage_odds,
                slippage_ev_delta=slippage_ev_delta,
                printed_stake=(
                    effective_stake if mode is BetMode.LIVE else draft.printed_stake
                ),
                printed_at=at,
                bankroll_delta=bankroll_delta,
                note=draft.note,
                recorded_at=recorded_at,
            ),
        )
