"""
Settlement 引擎：按官方规则兑付（纯函数，无存储依赖）。

规则来源（研究 01 / 票 06 边界裁决）：
- 赛果口径：全场 90 分钟（含补时），不含加时/点球。
- 无效场次（取消/延期/腰斩未重赛）：单关退款；串关该腿赔率按 1 计算、
  其余腿正常结算；全部无效才整单退款。
- 竞彩串关奖金 = 各腿赔率连乘 × 注金；禁止同场串关（写入侧校验）。
- 传统足彩（任9/14场）：无效场次以官方摇奖公告为准——M1 以「任意选择算
  命中」近似并在 detail 标注，等官方公告数值接入后替换。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any, cast

from goalx_backend.markets import (
    BASE_TICKET_YUAN,
    CRS_EXACT_SCORES,
    GOALS4_CODES,
    single_ticket_payout_cap,
)

CRS_EXACT_SET = frozenset(CRS_EXACT_SCORES)
_POOL_WDL = {"h": "3", "d": "1", "a": "0"}


@dataclass(frozen=True, kw_only=True)
class ResultFacts:
    """一场比赛结算所需的事实（DrawResult 的结算投影）。"""

    home_goals: int
    away_goals: int
    half_home_goals: int | None = None
    half_away_goals: int | None = None
    void: bool = False
    void_reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class LegSpec:
    """一腿：市场、选项与下注时锁定信息。"""

    fixture_id: int
    market_code: str
    selection_code: str
    locked_odds: float
    goal_line: float | None = None


@dataclass(kw_only=True)
class LegOutcome:
    """单腿判定结果。"""

    fixture_id: int
    selection_code: str
    hit: bool | None  # None = 开赛果未出/无法判定
    void: bool = False
    note: str | None = None


@dataclass(kw_only=True)
class SettlementOutcome:
    """一注/一张票的结算结果。"""

    status: str  # open | won | lost | void | partial
    stake: float
    payout: float
    profit: float
    legs: list[LegOutcome] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def settled(self) -> bool:
        """Whether the outcome is final (not awaiting results)."""
        return self.status != "open"


def _full_time_code(home: float, away: float) -> str:
    """胜平负字母编码：h/d/a（接受小数以支持让球线比较）。"""
    if home > away:
        return "h"
    if home < away:
        return "a"
    return "d"


def _crs_code(home: int, away: int) -> str:
    """比分选项编码（超出精确网格落入「其他」档）。"""
    if (home, away) in CRS_EXACT_SET:
        return f"{home}:{away}"
    return f"{_full_time_code(home, away)}_other"


def _ttg_code(home: int, away: int) -> str:
    """总进球选项编码（7+ 档封顶）。"""
    return str(min(home + away, 7))


def _hafu_code(result: ResultFacts) -> str | None:
    """半全场选项编码；缺半场比分时无法判定。"""
    if result.half_home_goals is None or result.half_away_goals is None:
        return None
    half = _full_time_code(result.half_home_goals, result.half_away_goals)
    full = _full_time_code(result.home_goals, result.away_goals)
    return f"{half}{full}"


def _actual_selection(
    leg: LegSpec, result: ResultFacts
) -> tuple[str | None, str | None]:
    """计算该腿市场的实际选项编码；返回 (code, 不可判定原因)，二者互斥。"""
    code: str | None = None
    note: str | None = None
    full = _full_time_code(result.home_goals, result.away_goals)
    market = leg.market_code
    if market == "had":
        code = full
    elif market == "hhad":
        if leg.goal_line is None:
            note = "missing_goal_line"
        else:
            code = _full_time_code(result.home_goals + leg.goal_line, result.away_goals)
    elif market == "crs":
        code = _crs_code(result.home_goals, result.away_goals)
    elif market == "ttg":
        code = _ttg_code(result.home_goals, result.away_goals)
    elif market == "hafu":
        code = _hafu_code(result)
        note = None if code else "missing_half_score"
    elif market in ("ttt14", "pick9"):
        code = _POOL_WDL[full]
    elif market == "goals4":
        code, note = _goals4_band_code(leg, result)
    elif market == "htft6":
        code = _hafu_code(result)
        note = None if code else "missing_half_score"
    else:
        # 新市场接入时同步 markets.LEG_MARKETS/LEG_SELECTIONS（API 载荷闭集）
        note = f"unsupported_market:{market}"
    return code, note


def _goals4_band_code(
    leg: LegSpec, result: ResultFacts
) -> tuple[str | None, str | None]:
    """
    goals4 池票档位码判定（票 10，correctness W4）。

    池票存档位码（每场主/客各一行）——按所选侧取该侧进球档（3+ 聚尾）；
    与 crs 精确比分码不同空间（crs 口径会对档位腿恒 miss）。闭集外码
    不可判定不误判（构票侧已拒）。
    """
    sel = str(leg.selection_code)
    if sel not in GOALS4_CODES:
        return None, f"unsupported_selection:{sel}"
    side = sel[0]
    goals = result.home_goals if side == "h" else result.away_goals
    return f"{side}{min(goals, 3)}", None


def judge_leg(leg: LegSpec, result: ResultFacts) -> LegOutcome:
    """判定一腿：返回命中/无效/待开（不抛异常，状态由上层聚合）。"""
    if result.void:
        return LegOutcome(
            fixture_id=leg.fixture_id,
            selection_code=leg.selection_code,
            hit=None,
            void=True,
            note="invalid_fixture",
        )
    actual, note = _actual_selection(leg, result)
    if actual is None:
        return LegOutcome(
            fixture_id=leg.fixture_id,
            selection_code=leg.selection_code,
            hit=None,
            note=note,
        )
    return LegOutcome(
        fixture_id=leg.fixture_id,
        selection_code=leg.selection_code,
        hit=actual == leg.selection_code,
    )


def judge_leg_with_results(
    leg: LegSpec, results: Mapping[int, ResultFacts]
) -> LegOutcome:
    """判定一腿；赛果未导入时返回待开而非误判。"""
    result = results.get(leg.fixture_id)
    if result is None:
        return LegOutcome(
            fixture_id=leg.fixture_id,
            selection_code=leg.selection_code,
            hit=None,
            note="awaiting_result",
        )
    return judge_leg(leg, result)


def settle_fixed_bet(
    stake: float, legs: list[LegSpec], results: Mapping[int, ResultFacts]
) -> SettlementOutcome:
    """
    结算一注竞彩（单关或串关）。

    - 任一腿没有对应赛果 → 整注 open（等待开奖）。
    - 单关或串关全部场次无效 → 退款；剩一腿仍按其结果及赔率计奖。
    - 串关无效腿赔率按 1；其余腿全中按有效腿连乘兑付，任一未中则输。
    """
    if not legs:
        return SettlementOutcome(
            status="void",
            stake=stake,
            payout=round(stake, 2),  # 与流水 delta 同口径（审计批B #5）
            profit=0.0,
            notes=["empty_bet_refund"],
        )
    judged = [(leg, judge_leg_with_results(leg, results)) for leg in legs]
    leg_outcomes = [outcome for _, outcome in judged]
    if any(outcome.hit is None and not outcome.void for outcome in leg_outcomes):
        return SettlementOutcome(
            status="open",
            stake=stake,
            payout=0.0,
            profit=0.0,
            legs=leg_outcomes,
            notes=["awaiting_results"],
        )
    void_legs = [leg for leg, outcome in judged if outcome.void]
    live_legs = [(leg, outcome) for leg, outcome in judged if not outcome.void]

    single_void = len(legs) == 1 and bool(void_legs)
    if not live_legs:
        note = "single_void_refund" if single_void else "all_void_refund"
        return SettlementOutcome(
            status="void",
            stake=stake,
            payout=round(stake, 2),  # 退款与流水 round 同口径（审计批B #5）
            profit=0.0,
            legs=leg_outcomes,
            notes=[note],
        )

    if any(outcome.hit is None for _, outcome in live_legs):
        raise ValueError("open 检查后仍出现未判定腿")

    if any(outcome.hit is False for _, outcome in live_legs):
        return SettlementOutcome(
            status="lost",
            stake=stake,
            payout=0.0,
            profit=round(-stake, 2),  # 与流水 delta 同口径（审计批B #5）
            legs=leg_outcomes,
            notes=["leg_missed"],
        )

    notes = [f"void_legs_odds_1:{len(void_legs)}"] if void_legs else []
    payout = _fixed_win_payout(stake, [leg for leg, _ in live_legs], notes)
    return SettlementOutcome(
        status="won",
        stake=stake,
        payout=payout,
        profit=round(payout - stake, 2),
        legs=leg_outcomes,
        notes=notes,
    )


def base_ticket_win_payout(odds_list: Sequence[float]) -> tuple[Decimal, list[str]]:
    """
    计算单注 ¥2 基础票的官方舍入与封顶兑付（settlement 与 tax_cliff 共用单源）。

    按 ``Decimal("2") * Π(Decimal(str(odds)))`` 计算，``ROUND_HALF_EVEN`` 舍入到分，
    下限 ``¥2.00``，再按有效过关腿数封顶（2–3 场 ¥200k / 4–5 场 ¥500k / ≥6 场 ¥1M）。
    """
    if not odds_list:
        raise ValueError("odds_list 不能为空")
    notes: list[str] = []
    raw_base = Decimal(str(BASE_TICKET_YUAN))
    for odds in odds_list:
        raw_base *= Decimal(str(odds))
    base_prize = raw_base.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    floor_prize = Decimal("2.00")
    if base_prize < floor_prize:
        base_prize = floor_prize
        notes.append("min_base_payout_floor_2")
    cap = single_ticket_payout_cap(len(odds_list))
    if cap is not None and base_prize > Decimal(cap):
        base_prize = Decimal(cap)
        notes.append(f"single_ticket_cap:{cap}")
    return base_prize, notes


def _fixed_win_payout(
    stake: float, live_legs: list[LegSpec], notes: list[str]
) -> float:
    """
    竞彩固定赔率中奖兑付计算（W0-3 Bug 4）。

    - 符合 ``¥2 × 倍数`` 偶数整数元物理域的新/标准票：按 **单注 ¥2** 计算
      ``base_ticket_win_payout`` 后再 ``× multiplier``。
    - 仅当 ``stake`` 是历史非偶数浮点存量行（如 10.005）时保留旧
      ``round(stake * product, 2)`` 回退以兼容既有史行/单测。
    """
    is_even_ticket = (
        stake >= BASE_TICKET_YUAN
        and float(stake).is_integer()
        and int(stake) % BASE_TICKET_YUAN == 0
    )
    if not is_even_ticket:
        product = 1.0
        for leg in live_legs:
            product *= leg.locked_odds
        return round(stake * product, 2)
    multiplier = int(stake) // BASE_TICKET_YUAN
    base_prize, base_notes = base_ticket_win_payout(
        [leg.locked_odds for leg in live_legs]
    )
    notes.extend(base_notes)
    return float(base_prize * multiplier)


# ---- 传统足彩多奖级精确 DP 结算（W0-3 Bug 4） ----

_POOL_GAME_FACE: dict[str, str] = {
    "ttt14": "sfc",
    "pick9": "rj",
    "goals4": "jqc",
    "htft6": "bqc",
}
_POOL_REQUIRED_SLOTS: dict[str, int] = {
    "ttt14": 14,
    "pick9": 9,
    "goals4": 4,
    "htft6": 6,
}
_POOL_TAX_THRESHOLD = Decimal("10000")
_POOL_TAX_RATE = Decimal("0.20")


@dataclass(frozen=True)
class PoolPrizeTier:
    """传统足彩单奖级官方单注（¥2）奖金。"""

    level: int  # 1=一等奖, 2=二等奖
    unit_prize: Decimal


@dataclass(frozen=True)
class PoolSettlementOutcome:
    """一张传统足彩复式票的多奖级结算结果（精确 DP，无需枚举组合）。"""

    status: str  # open | won | lost
    stake: float
    payout: float  # 税后实发总额
    gross_payout: float  # 税前总额
    tax_withheld: float
    profit: float
    combination_count: int
    tier_hits: dict[int, int] = field(default_factory=dict)  # level -> 命中注数
    notes: list[str] = field(default_factory=list)

    @property
    def settled(self) -> bool:
        """Whether the pool slip settlement is final."""
        return self.status != "open"


_POOL_TIER_FIRST = 1
_POOL_TIER_SECOND = 2


def _parse_tier_level(raw: object) -> int | None:
    text = str(raw or "").strip()
    if text in ("1", "一等奖"):
        return _POOL_TIER_FIRST
    if text in ("2", "二等奖"):
        return _POOL_TIER_SECOND
    return None


def _parse_tier_amount(raw: object) -> Decimal | None:
    if raw is None:
        return None
    try:
        amount = Decimal(str(raw))
    except InvalidOperation:
        return None
    return amount if amount >= 0 else None


def extract_pool_tier_prizes(
    market_code: str, prize_tiers: Mapping[str, Any] | None
) -> dict[int, Decimal] | None:
    """
    从 ``pool_states.prize_tiers`` 解析玩法单注奖金（元）；未发布返回 ``None``。

    支持官方多面 JSON（``{"sfc": {"tiers": [...]}, "rj": ...}``）与
    扁平测试 JSON（``{"tiers": [...]}``）。缺额/未发布绝不按 0 结算。
    """
    if not prize_tiers:
        return None
    face_key = _POOL_GAME_FACE.get(market_code)
    face: Any = prize_tiers.get(face_key) if face_key else None
    if face is None and "tiers" in prize_tiers:
        face = prize_tiers
    raw_tiers = (
        cast("Mapping[str, Any]", face).get("tiers")
        if isinstance(face, Mapping)
        else None
    )
    if not isinstance(raw_tiers, list) or not raw_tiers:
        return None
    prizes: dict[int, Decimal] = {}
    for item in cast("list[object]", raw_tiers):
        if not isinstance(item, Mapping):
            continue
        item_map = cast("Mapping[str, Any]", item)
        level = _parse_tier_level(item_map.get("level"))
        amount = _parse_tier_amount(item_map.get("stake_amount"))
        if amount is None and item_map.get("stake_count") == 0:
            amount = Decimal("0")  # 官方 0 注中奖（如 14 场无人中头奖）不卡死二等奖结算
        if level is not None and amount is not None:
            prizes[level] = amount
    if _POOL_TIER_FIRST not in prizes:
        return None
    if market_code == "ttt14" and _POOL_TIER_SECOND not in prizes:
        return None
    return prizes


def _goals4_hit_miss(picks: list[str], result: ResultFacts) -> tuple[int, int] | None:
    actual_h = f"h{min(result.home_goals, 3)}"
    actual_a = f"a{min(result.away_goals, 3)}"
    h_picks = [s for s in picks if s.startswith("h")]
    a_picks = [s for s in picks if s.startswith("a")]
    if not h_picks or not a_picks:
        return None
    hit = (1 if actual_h in h_picks else 0) * (1 if actual_a in a_picks else 0)
    total = len(h_picks) * len(a_picks)
    return hit, total - hit


def _slot_hit_miss(
    market_code: str, selections: Sequence[str], result: ResultFacts
) -> tuple[int, int] | None:
    """
    单场在复式票上 ``(命中选项数, 未中选项数)``；赛果缺关键值返回 ``None``。

    无效场次（``void=True``）按官方规则作通配符 ``*``（全部所选皆命中）。
    """
    picks = list(dict.fromkeys(selections))
    if not picks:
        return 0, 0
    if result.void:
        return len(picks), 0
    if market_code == "goals4":
        return _goals4_hit_miss(picks, result)
    actual: str | None = None
    if market_code in ("ttt14", "pick9"):
        actual = _POOL_WDL[_full_time_code(result.home_goals, result.away_goals)]
    elif market_code == "htft6":
        actual = _hafu_code(result)
    if actual is None:
        return None
    hit = sum(1 for s in picks if s == actual)
    return hit, len(picks) - hit


def _dp_exact_hits(
    slot_counts: Sequence[tuple[int, int]], choose_k: int | None = None
) -> list[int]:
    """
    多项式 DP：``dp[h]`` = 恰命中 ``h`` 场的组合数。

    ``choose_k=None`` 表示全部槽位必选（ttt14/goals4/htft6）；
    ``choose_k=9`` 表示任 9 场子集（pick9），状态为 ``(已选场数, 命中数)``。
    """
    if choose_k is None:
        dp = [1]
        for hit, miss in slot_counts:
            nxt = [0] * (len(dp) + 1)
            for k, count in enumerate(dp):
                if count == 0:
                    continue
                nxt[k] += count * miss
                nxt[k + 1] += count * hit
            dp = nxt
        return dp
    dp2 = [[0] * (choose_k + 1) for _ in range(choose_k + 1)]
    dp2[0][0] = 1
    for hit, miss in slot_counts:
        nxt2 = [[0] * (choose_k + 1) for _ in range(choose_k + 1)]
        for c in range(choose_k + 1):
            for h in range(c + 1):
                count = dp2[c][h]
                if count == 0:
                    continue
                # 不选该场
                nxt2[c][h] += count
                if c + 1 <= choose_k:
                    # 选该场
                    nxt2[c + 1][h] += count * miss
                    nxt2[c + 1][h + 1] += count * hit
        dp2 = nxt2
    return dp2[choose_k]


def _open_pool_outcome(note: str) -> PoolSettlementOutcome:
    return PoolSettlementOutcome(
        status="open",
        stake=0.0,
        payout=0.0,
        gross_payout=0.0,
        tax_withheld=0.0,
        profit=0.0,
        combination_count=0,
        notes=[note],
    )


_MAX_PICK9_BANKERS = 8


def _compute_pool_slot_counts(
    market_code: str,
    by_slot: Mapping[int, Sequence[str]],
    results_by_slot: Mapping[int, ResultFacts],
) -> tuple[dict[int, tuple[int, int]], int] | str:
    """校验逐槽赛果并返回 (slot -> 命中/未中计数, 无效通配场数)；缺席返回原因串。"""
    slot_counts: dict[int, tuple[int, int]] = {}
    void_count = 0
    for slot in sorted(by_slot):
        res = results_by_slot.get(slot)
        if res is None:
            return f"awaiting_result_slot:{slot}"
        if res.void:
            void_count += 1
        hm = _slot_hit_miss(market_code, by_slot[slot], res)
        if hm is None:
            return f"incomplete_result_slot:{slot}"
        slot_counts[slot] = hm
    return slot_counts, void_count


def _convolve_hits(
    dp_a: Sequence[int], dp_b: Sequence[int], max_hits: int
) -> list[int]:
    """必选胆码 DP 与任选拖码 DP 的命中场次数卷积。"""
    out = [0] * (max_hits + 1)
    for ha, ca in enumerate(dp_a):
        if ca == 0:
            continue
        for hb, cb in enumerate(dp_b):
            if cb == 0 or ha + hb > max_hits:
                continue
            out[ha + hb] += ca * cb
    return out


def _pool_hits_distribution(
    market_code: str,
    hm_by_slot: Mapping[int, tuple[int, int]],
    banker_set: set[int],
) -> list[int]:
    ordered_slots = sorted(hm_by_slot)
    if market_code != "pick9":
        return _dp_exact_hits([hm_by_slot[s] for s in ordered_slots], choose_k=None)
    if not banker_set:
        return _dp_exact_hits([hm_by_slot[s] for s in ordered_slots], choose_k=9)
    b_counts = [hm_by_slot[s] for s in ordered_slots if s in banker_set]
    f_counts = [hm_by_slot[s] for s in ordered_slots if s not in banker_set]
    dp_b = _dp_exact_hits(b_counts, choose_k=None)
    dp_f = _dp_exact_hits(f_counts, choose_k=9 - len(banker_set))
    return _convolve_hits(dp_b, dp_f, max_hits=9)


def _pool_group_tax_adjustment(
    gross: Decimal, prior_gross: float
) -> tuple[Decimal, Decimal]:
    prior_d = Decimal(str(round(max(0.0, prior_gross), 2)))
    combined_d = prior_d + gross
    combined_tax = (
        (combined_d * _POOL_TAX_RATE).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_EVEN
        )
        if combined_d > _POOL_TAX_THRESHOLD
        else Decimal("0.00")
    )
    prior_tax = (
        (prior_d * _POOL_TAX_RATE).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if prior_d > _POOL_TAX_THRESHOLD
        else Decimal("0.00")
    )
    tax = max(Decimal("0.00"), combined_tax - prior_tax)
    return tax, gross - tax


def _tally_pool_tier_prizes(
    market_code: str,
    required: int,
    dp: Sequence[int],
    tier_prizes: Mapping[int, Decimal],
    multiplier: int,
    *,
    tax_group_prior_gross: float | None,
) -> tuple[dict[int, int], Decimal, Decimal, Decimal, list[str]]:
    tier_hits: dict[int, int] = {}
    gross = Decimal("0.00")
    net = Decimal("0.00")
    tax = Decimal("0.00")
    notes: list[str] = []
    tier_targets = ((1, 14), (2, 13)) if market_code == "ttt14" else ((1, required),)
    for level, target_hits in tier_targets:
        hits = dp[target_hits] if target_hits < len(dp) else 0
        if hits <= 0:
            continue
        tier_hits[level] = hits
        unit_gross = tier_prizes[level]
        gross += unit_gross * hits * multiplier
        if tax_group_prior_gross is None:
            unit_tax = (
                (unit_gross * _POOL_TAX_RATE).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_EVEN
                )
                if unit_gross > _POOL_TAX_THRESHOLD
                else Decimal("0.00")
            )
            tax += unit_tax * hits * multiplier
            net += (unit_gross - unit_tax) * hits * multiplier
            if unit_tax > 0:
                notes.append(f"tier_{level}_tax_20pct")
    if tax_group_prior_gross is not None:
        tax, net = _pool_group_tax_adjustment(gross, tax_group_prior_gross)
        if tax > 0:
            notes.append("tax_group_20pct")
    return tier_hits, gross, tax, net, notes


def settle_pool_slip(  # noqa: PLR0911
    market_code: str,
    by_slot: Mapping[int, Sequence[str]],
    results_by_slot: Mapping[int, ResultFacts],
    prize_tiers: Mapping[str, Any] | None,
    *,
    stake_per_combination: float = 2.0,
    bankers: Collection[int] = (),
    tax_group_prior_gross: float | None = None,
) -> PoolSettlementOutcome:
    """
    精确 DP 结算传统足彩复式/胆拖票（ttt14/pick9/goals4/htft6）。

    - 任一场次赛果缺席（或 htft6 缺半场）→ ``open``；
    - 官方 ``prize_tiers`` 未发布或缺该玩法奖级 → ``open``（严禁按 0 结算）；
    - 无效场次作通配符 ``*``（全部选项计命中）；
    - 支持 ``pick9`` 胆拖（0..8 胆必选 + 其余场次任选 9-b 场）；
    - ``tax_group_prior_gross`` 传入时按同 ``(池游戏, 期号)`` 计税组（2024年第12号公告）
      归集全额 20% 偶然所得税；未传时保持单注奖级计税口径。
    """
    required = _POOL_REQUIRED_SLOTS.get(market_code)
    if required is None:
        return _open_pool_outcome(f"unsupported_pool_market:{market_code}")
    if len(by_slot) < required:
        return _open_pool_outcome("incomplete_pool_slots")
    banker_set = {int(s) for s in bankers}
    if banker_set and (
        market_code != "pick9"
        or len(banker_set) > _MAX_PICK9_BANKERS
        or not banker_set.issubset(by_slot)
    ):
        return _open_pool_outcome("invalid_pool_bankers")
    prepared = _compute_pool_slot_counts(market_code, by_slot, results_by_slot)
    if isinstance(prepared, str):
        return _open_pool_outcome(prepared)
    tier_prizes = extract_pool_tier_prizes(market_code, prize_tiers)
    if tier_prizes is None:
        return _open_pool_outcome("awaiting_prize_tiers")
    hm_by_slot, void_count = prepared
    dp = _pool_hits_distribution(market_code, hm_by_slot, banker_set)
    comb_count = sum(dp)
    if (
        stake_per_combination < BASE_TICKET_YUAN
        or not float(stake_per_combination).is_integer()
        or int(stake_per_combination) % BASE_TICKET_YUAN != 0
    ):
        return _open_pool_outcome("invalid_pool_stake")
    multiplier = int(stake_per_combination) // BASE_TICKET_YUAN
    total_stake = float(Decimal(comb_count) * Decimal(str(stake_per_combination)))
    notes: list[str] = [f"void_wildcard_slots:{void_count}"] if void_count else []
    tier_hits, gross, tax, net, tier_notes = _tally_pool_tier_prizes(
        market_code,
        required,
        dp,
        tier_prizes,
        multiplier,
        tax_group_prior_gross=tax_group_prior_gross,
    )
    notes.extend(tier_notes)
    status = "won" if any(tier_hits.values()) else "lost"
    payout_f = float(net.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
    gross_f = float(gross.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
    tax_f = float(tax.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN))
    return PoolSettlementOutcome(
        status=status,
        stake=round(total_stake, 2),
        payout=payout_f,
        gross_payout=gross_f,
        tax_withheld=tax_f,
        profit=round(payout_f - total_stake, 2),
        combination_count=comb_count,
        tier_hits=tier_hits,
        notes=notes,
    )


def detail_payload(outcome: SettlementOutcome) -> dict[str, Any]:
    """Serialize a settlement outcome for the settlements.detail column."""
    return {
        "status": outcome.status,
        "stake": outcome.stake,
        "payout": outcome.payout,
        "profit": outcome.profit,
        "notes": outcome.notes,
        "legs": [
            {
                "fixture_id": leg.fixture_id,
                "selection_code": leg.selection_code,
                "hit": leg.hit,
                "void": leg.void,
                "note": leg.note,
            }
            for leg in outcome.legs
        ],
    }
