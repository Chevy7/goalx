"""
只读计税视图（measure-integrity 票 08：净到账口径）。

2024-09-01 起施行的彩票个税口径：同一人、同一期、同一游戏的中奖收入
**归集计税**——一次中奖收入不超过 1 万元暂免征收，超过则按全额 20%
（偶然所得）。

研究假设边界（report-audit-20261027 票 06，2026-10-28 核验落档）：
"business_date ≡ 官方期次"在当前冻结面**结构性成立**——would_bet 行是
逐场 flat 1 元/注（每行=单腿票），"票内最晚比赛编号日期"归集规则退化为
该场自身编号日期；主库 396 个期次编号（周六026 格式）星期与
business_date 零错配、159 行冻结账零跨期次组。两个已知边界：
(1) 若引入多腿过关票，分组键必须换成票内 max(编号日期)，届时本视图
分组口径需重核；(2) "同一人"假设在实盘多账户下需真实分组，纸面面以
系统自身为单一纳税人假设测算。

纯读面：不写表、不改结算（毛奖口径不动）；只做"若按此组归集"的
假设税测算，供日终报告并列税前/税后。完整引擎 park（裁决⑦：等真金
闭环）。

规则版本化：:class:`TaxRule` 带版本串与生效日；:func:`tax_rule_for`
按期次取规则——早于 2024-09-01 的期次仍按现行规则重放，但标
``counterfactual``（规格：反事实口径必须显式可见）。
:func:`after_tax_totals` 是 (game, period) 计税组的税后净额单源，
整票回放（evaluation/ticket_funnel）与已购票面（after_tax_report）共用。
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

TAX_FREE_THRESHOLD = 10_000.0  # 单次中奖收入免征线（元）
INCIDENTAL_TAX_RATE = 0.20  # 超限全额计税（偶然所得）
#: 竞彩固定赔率（单关/串关）在计税归集里的游戏键（account._after_tax 同字面）
JC_GAME = "jc"


@dataclass(frozen=True)
class TaxRule:
    """一条计税规则：免征线、超限税率、版本串与生效日。"""

    version: str
    effective_from: date
    threshold: float
    rate: float
    #: 该规则对此期次是反事实的（期次早于生效日、仍按现行规则重放）
    counterfactual: bool = False


#: 现行规则（2024 年第 12 号公告，2024-09-01 起施行）：一次中奖收入 ≤1 万
#: 暂免，超过按全额 20%
CURRENT_TAX_RULE = TaxRule(
    version="jc-incidental-v1",
    effective_from=date(2024, 9, 1),
    threshold=TAX_FREE_THRESHOLD,
    rate=INCIDENTAL_TAX_RATE,
)


def tax_rule_for(business_date: date) -> TaxRule:
    """
    期次适用的计税规则。

    现行规则自 2024-09-01 施行；早于该日的期次返回同一规则但
    ``counterfactual=True``——按现行规则重放旧期次是反事实口径。
    """
    if business_date < CURRENT_TAX_RULE.effective_from:
        return replace(CURRENT_TAX_RULE, counterfactual=True)
    return CURRENT_TAX_RULE


def tax_under_rule(total_prize: float, rule: TaxRule) -> tuple[float, float]:
    """按给定规则计税：计税组奖金合计 → (应扣税, 税后收入)。"""
    if total_prize <= rule.threshold:
        return 0.0, total_prize
    tax = round(total_prize * rule.rate, 2)
    return tax, round(total_prize - tax, 2)


def tax_on_prize(total_prize: float) -> tuple[float, float]:
    """
    计税组奖金合计 → (应扣税, 净到账)；≤1 万免、超限全额 20%。

    恒按现行规则、不带反事实语义（既有调用方口径不变）；要按期次
    取规则走 :func:`tax_rule_for` + :func:`tax_under_rule`。
    """
    return tax_under_rule(total_prize, CURRENT_TAX_RULE)


@dataclass(frozen=True)
class TaxedBet:
    """一注票的计税投影：(game, period) 同组归集，净额按整票算。"""

    game: str
    #: 竞彩=票内最晚比赛编号日期；池=期号；缺=None（自成一组，不与他注合并）
    period: str | None
    status: str
    stake: float
    prize: float
    #: 规则生效日判定用的期次日期；缺=None（按现行规则计、不计入反事实）
    period_date: date | None = None


@dataclass(frozen=True)
class AfterTaxTotals:
    """一批票的税后账（一个分母内：纸面或真实各算各的）。"""

    bets_n: int
    settled_n: int
    open_n: int
    won_n: int
    lost_n: int
    void_n: int
    #: 已结算且非退款票的本金合计（won/lost）
    stake: float
    #: won 票奖金合计（含本金，税前）
    prize_gross: float
    tax: float
    #: void 票退款合计（不进成本也不进收入）
    refund: float
    fees: float
    #: 净额 = 税后收入 − 本金 − 手续费
    net_after_tax: float
    groups_n: int
    #: 本批适用的规则版本（现行规则家族；反事实组也是它，只是期次早于生效日）
    rule_version: str
    counterfactual_groups_n: int
    #: 期次无日期、无法判定生效日的组数（按现行规则计、未标反事实）
    undated_groups_n: int


@dataclass
class _Group:
    """一个计税组：won 票奖金合计 + 判规则生效日用的期次日期。"""

    prize: float = 0.0
    period_date: date | None = None


def _tax_group_key(bet: TaxedBet, index: int) -> tuple[str, str]:
    """计税组键：有期次按 (game, period)；无期次各自成组（绝不与他注合并）。"""
    if bet.period is None:
        return (bet.game, f"bet:{index}")
    return (bet.game, bet.period)


def after_tax_totals(bets: Iterable[TaxedBet], *, fees: float = 0.0) -> AfterTaxTotals:
    """
    (game, period) 计税组的税后账：净额 = 税后收入 − 本金 − 手续费。

    - 组内 won 票的奖金（含本金）合并为一次中奖收入再计税：≤免征线免、
      超限按全额税率；组适用规则由 ``period_date`` 取（缺=现行规则）。
    - 本金只计已结算且非退款的票（won/lost）；void 是退款，不进成本也不
      进收入；open/partial 未结，只计数。
    - 手续费不逐票摊（票表无逐票费用列）：整批一个数，直接从净额里减。
    """
    groups: dict[tuple[str, str], _Group] = {}
    counts: Counter[str] = Counter()
    stake = prize = refund = 0.0
    for index, bet in enumerate(bets):
        counts[bet.status] += 1
        if bet.status == "won":
            group = groups.setdefault(
                _tax_group_key(bet, index), _Group(period_date=bet.period_date)
            )
            group.prize += bet.prize
            prize += bet.prize
            stake += bet.stake
        elif bet.status == "lost":
            stake += bet.stake
        elif bet.status == "void":
            refund += bet.stake
    tax_total = 0.0
    counterfactual = undated = 0
    for group in groups.values():
        rule = (
            CURRENT_TAX_RULE
            if group.period_date is None
            else tax_rule_for(group.period_date)
        )
        tax_total += tax_under_rule(group.prize, rule)[0]
        counterfactual += int(rule.counterfactual)
        undated += int(group.period_date is None)
    settled_n = counts["won"] + counts["lost"] + counts["void"]
    return AfterTaxTotals(
        bets_n=sum(counts.values()),
        settled_n=settled_n,
        open_n=sum(counts.values()) - settled_n,
        won_n=counts["won"],
        lost_n=counts["lost"],
        void_n=counts["void"],
        stake=round(stake, 2),
        prize_gross=round(prize, 2),
        tax=round(tax_total, 2),
        refund=round(refund, 2),
        fees=fees,
        net_after_tax=round(prize - tax_total - stake - fees, 2),
        groups_n=len(groups),
        rule_version=CURRENT_TAX_RULE.version,
        counterfactual_groups_n=counterfactual,
        undated_groups_n=undated,
    )


#: AfterTaxTotals 里可以跨批相加的计数与金额——计税组按期次（销售日）划分，
#: 逐期次分批算出的账相加就是整批的账（期次互不相交，组内没有跨批合并）
_SUMMABLE_FIELDS = (
    "bets_n",
    "settled_n",
    "open_n",
    "won_n",
    "lost_n",
    "void_n",
    "stake",
    "prize_gross",
    "tax",
    "refund",
    "fees",
    "net_after_tax",
    "groups_n",
    "counterfactual_groups_n",
    "undated_groups_n",
)


def merge_totals(parts: Iterable[AfterTaxTotals]) -> AfterTaxTotals:
    """
    分批（逐期次）算出的税后账相加（全历史审计逐日归集用，内存有界）。

    每批各自四舍五入到分，相加与整批一次算可能差几分——期次内不拆批就没有
    这个差。
    """
    merged = after_tax_totals([])
    for part in parts:
        merged = replace(
            merged,
            **{
                name: getattr(merged, name) + getattr(part, name)
                for name in _SUMMABLE_FIELDS
            },
        )
    return merged


def frozen_tax_face(conn: sqlite3.Connection, business_date: str) -> dict[str, Any]:
    """
    冻结 would_bet 面的计税组测算（同业务日=同期同游戏同人的假设组）。

    奖金口径：命中注的平注毛奖（flat stake=1 元/注 → 毛奖=odds 元，
    含本金——公告口径按中奖收入全额计）。未结算/未命中注不进奖金；
    净利=净到账−注数（本金）。标注为假设测算，非结算事实。
    """
    row = conn.execute(
        " ".join(
            (
                "SELECT COUNT(*) n, SUM(CASE WHEN settled_outcome = 'won'",
                "THEN odds ELSE 0 END) prize,",
                "SUM(CASE WHEN settled_outcome IN ('won', 'lost')",
                "THEN 1 ELSE 0 END) settled_n",
                "FROM frozen_decisions",
                "WHERE business_date = ? AND decision = 'would_bet'",
            )
        ),
        (business_date,),
    ).fetchone()
    n_would = int(row[0] or 0)
    settled_n = int(row[2] or 0)
    prize_gross = float(row[1] or 0.0)
    tax, net = tax_on_prize(prize_gross)
    return {
        "note": (
            "假设测算：同业务日 would_bet 命中注按计税组归集（≤1 万免、"
            "超限全额 20%，2024-09-01 口径）；毛奖含本金（flat 1 元/注）"
        ),
        "would_bet_cards": n_would,
        "settled_cards": settled_n,
        "prize_gross": round(prize_gross, 2),
        "tax": tax,
        "net_after_tax": net,
        "net_profit_flat": round(net - settled_n, 2),
    }
