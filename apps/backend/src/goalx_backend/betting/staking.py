"""
建议仓位（票 wb-06）：只读注额建议——纸面一律 flat，真金 ¼ fractional Kelly。

归属（ADR-0008）：注额建议服务于建注决策（选注篮/组合头部），归 betting 域；
纯函数、无表、无 SQL（建议留痕随注单落库是后续项，见调研 §5.3）。

规则（调研定稿 ``research/staking-plans.md`` §5；倍投/斐波那契等 progression
系已否决——不改变 EV 只重排破产路径，且污染 CLV/skill 统计）：

- EV≤0 → 建议 ¥0 并显式说明（防"系统推荐了我再自己加码"）；
- paper 一律 flat（红线）：验证期不引入任何变注额机制，flat 档 = bankroll×2%
  截断到 1–5% 区间、下限竞彩最低注 ¥2——与组合引擎 ``StakeProfile``
  （票 wb-03/05 两玩法页共用）同口径；
- live = ¼ fractional Kelly：f* = EV/(odds−1) 取 1/4，截断到单注
  cap% 上限（默认 5%；票 wb-07 三档额度复用 cap 参数分档）；比例建议
  不足 1% 下限 → 竞彩最低注 ¥2 参与或跳过（人裁决，measure-09——
  不再抬到 1% 比例，抬底会放大微小优势至数倍满 Kelly）；
- 串关由调用方传**联合赔率/联合 EV**（腿间独立性假设在前），本函数按
  "整注"口径计算——注额=单关口径（单注一个 Kelly，不分腿）。

票 12 加税感知单票注额帽（``tax_free_stake_cap``）：单票奖金 ≤¥1 万永处
免税桶——引擎 sizing 的确定性规则（现役宿主=probes 落注的
``min(stake, tax_free_stake_cap(odds))`` 守卫；auto-v1 宿主随引擎
2026-11-11 退役），引擎注码在预算帽之外再压免税帽；``suggest_stake``
是人选注篮的只读建议（人裁决收口），不加帽。
"""

from __future__ import annotations

import math
from enum import StrEnum

from pydantic import BaseModel

from goalx_backend.betting.tax import TAX_FREE_THRESHOLD
from goalx_backend.modelling.pricing_kernel import DEFAULT_K_CONSERVATIVE
from goalx_backend.models import BetMode
from goalx_backend.settlement import base_ticket_win_payout

FLAT_FRACTION = 0.02  # flat 档目标比例（组合引擎 StakeProfile.flatFraction 同值）
MIN_BET_FRACTION = 0.01  # 单注占 bankroll 下限（map 定稿 1–5% 硬区间）
MAX_BET_FRACTION = 0.05  # 单注占 bankroll 上限（默认档；live 可经 cap_fraction 收紧）
KELLY_FRACTION = 0.25  # fractional Kelly 系数（调研推荐 1/4 起步）
MIN_STAKE_CNY = 2.0  # 竞彩最小注（比例区间无法表达的最小面额）


class StakeTier(StrEnum):
    """建议档位（前端按档位渲染理由）。"""

    FLAT = "flat"
    QUARTER_KELLY = "quarter_kelly"
    EV_NON_POSITIVE = "ev_non_positive"
    UNFUNDED = "unfunded"


class StakeSuggestion(BaseModel):
    """建议输出：注额 + 档位 + 税阶硬帽 + 理由（只读，不自动改单）。"""

    stake: float
    tier: StakeTier
    fraction: float | None = None
    full_kelly_fraction: float | None = None
    capped: bool = False
    tax_free_cap: float | None = None
    tax_zone: str | None = None
    same_group_existing_prize: float = 0.0
    shrinkage_factor: float = 1.0
    reason: str


def baker_mchale_shrinkage(p_hat: float, sigma_p: float) -> float:
    """
    Baker-McHale (2013) parameter-uncertainty Kelly shrinkage factor in ``(0, 1]``.

    ``1 / (1 + sigma_p^2 / (p_hat * (1 - p_hat)))``; zero uncertainty yields ``1.0``.
    """
    if isinstance(p_hat, bool) or not math.isfinite(p_hat) or not (0.0 < p_hat < 1.0):
        raise ValueError(f"p_hat 须在 (0, 1) 内，得到 {p_hat}")
    if isinstance(sigma_p, bool) or not math.isfinite(sigma_p) or sigma_p < 0.0:
        raise ValueError(f"sigma_p 须 >= 0，得到 {sigma_p}")
    if sigma_p == 0.0:
        return 1.0
    denom = max(p_hat * (1.0 - p_hat), 1e-6)
    return 1.0 / (1.0 + (sigma_p * sigma_p) / denom)


def _floor_even_yuan(value: float) -> float:
    """向下取整到 ¥2 的整数倍（不足 ¥2 返回 0.0）。"""
    if not math.isfinite(value) or value < MIN_STAKE_CNY:
        return 0.0
    return float((math.floor(value) // 2) * 2)


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _expected_log_growth(
    bankroll: float, stake: float, win_prob: float, net_payout: float
) -> float:
    """Expected log-wealth growth ``p * ln(1 + (net - s)/B) + (1-p) * ln(1 - s/B)``."""
    if bankroll <= 0.0 or stake <= 0.0:
        return 0.0
    if stake >= bankroll:
        return -math.inf
    win_term = 1.0 + (net_payout - stake) / bankroll
    loss_term = 1.0 - stake / bankroll
    if win_term <= 0.0 or loss_term <= 0.0:
        return -math.inf
    p = max(0.0, min(1.0, win_prob))
    return p * math.log(win_term) + (1.0 - p) * math.log(loss_term)


def _apply_tax_cliff_guard(
    *,
    bankroll: float,
    candidate_stake: float,
    odds: float,
    same_group_existing_prize: float,
    reason: str,
    capped: bool,
    conservative_prob: float,
) -> tuple[float, bool, float, str, str]:
    """Clamp candidate stake via ``evaluate_tax_cliff`` avoiding 20% dead zone."""
    from goalx_backend.betting import tax_cliff as tc  # noqa: PLC0415

    eff_cons_prob = max(0.0, min(1.0, conservative_prob))
    ev_res = tc.evaluate_tax_cliff(
        [odds],
        candidate_stake,
        same_group_existing_prize=same_group_existing_prize,
        conservative_prob=eff_cons_prob,
    )
    cap_stake = ev_res.tax_free_stake_cap
    if ev_res.zone == "tax_free":
        return candidate_stake, capped, cap_stake, ev_res.zone, reason
    if ev_res.zone == "dead_zone":
        new_stake = max(0.0, min(candidate_stake, cap_stake))
        note = (
            "；已受免税硬帽约束（同计税组在途潜在派彩 "
            f"¥{same_group_existing_prize:.2f}，"
            f"免税注额上限 ¥{cap_stake:.0f}），避开 (¥10,000, ¥12,500] 20% 税死区"
        )
        return new_stake, True, cap_stake, "tax_free", reason + note
    # above_cliff: allow cross-cliff only if after-tax log-growth strictly beats cap.
    cap_eval = tc.evaluate_tax_cliff(
        [odds],
        cap_stake,
        same_group_existing_prize=same_group_existing_prize,
        conservative_prob=eff_cons_prob,
    )
    g_high = _expected_log_growth(
        bankroll, candidate_stake, eff_cons_prob, ev_res.net_payout_after_tax
    )
    g_cap = _expected_log_growth(
        bankroll, cap_stake, eff_cons_prob, cap_eval.net_payout_after_tax
    )
    if ev_res.allow_cross_cliff_override and g_high > g_cap:
        note = (
            f"；跨带涉税提示：税后对数增长率优于免税上限 ¥{cap_stake:.0f}"
            f"（预计代扣 20% 偶然所得税 ¥{ev_res.estimated_tax:.2f}）"
        )
        return candidate_stake, capped, cap_stake, "above_cliff", reason + note
    note = (
        f"；已受免税硬帽约束（同计税组在途潜在派彩 ¥{same_group_existing_prize:.2f}，"
        f"免税注额上限 ¥{cap_stake:.0f}），高带税后效用未占优"
    )
    clamped = max(0.0, min(candidate_stake, cap_stake))
    return clamped, True, cap_stake, "tax_free", reason + note


def _resolve_ev_and_shrinkage(
    *,
    mode: BetMode,
    odds: float,
    ev: float | None,
    p_hat: float | None,
    sigma_p: float | None,
    shrinkage_factor: float,
) -> tuple[float, float, float | None]:
    """Resolve conservative unit EV, Baker-McHale shrinkage, and p_lower."""
    conservative_prob: float | None = None
    if p_hat is not None:
        eff_sigma = 0.0 if sigma_p is None else sigma_p
        bm_shrink = baker_mchale_shrinkage(p_hat, eff_sigma)
        p_lower = max(0.0, min(1.0, p_hat - DEFAULT_K_CONSERVATIVE * eff_sigma))
        if sigma_p is not None and mode is BetMode.LIVE:
            conservative_prob = p_lower
    else:
        if sigma_p is not None:
            raise ValueError("提供 sigma_p 时须同时提供 p_hat")
        bm_shrink = 1.0
        p_lower = None

    if p_lower is not None and sigma_p is not None and mode is BetMode.LIVE:
        ev_lower = p_lower * odds - 1.0
        resolved_ev = min(ev, ev_lower) if ev is not None else ev_lower
    elif ev is not None:
        resolved_ev = ev
    elif p_lower is not None:
        resolved_ev = p_lower * odds - 1.0
    else:
        raise ValueError("suggest_stake 须提供 ev 或 p_hat")

    eff_shrink = max(0.0, min(1.0, shrinkage_factor * bm_shrink))
    return resolved_ev, eff_shrink, conservative_prob


def suggest_stake(  # noqa: PLR0913 - backward-compatible optional probability pair
    mode: BetMode,
    bankroll: float,
    ev: float | None,
    odds: float,
    cap_fraction: float = MAX_BET_FRACTION,
    *,
    same_group_existing_prize: float = 0.0,
    shrinkage_factor: float = 1.0,
    p_hat: float | None = None,
    sigma_p: float | None = None,
) -> StakeSuggestion:
    """
    建议注额（纯函数，收敛至 Baker-McHale 收缩凯利 + ``evaluate_tax_cliff`` 硬帽）。

    Args:
        mode: 纸面/真金——纸面一律 flat（红线），真金 ¼ fractional Kelly。
        bankroll: 资金池余额（真金账本；≤0 视为未入金，诚实降级不伪造比例）。
        ev: 单位 EV（如 0.05 = +5%；若为 None 则由 p_hat/sigma_p 推保守下界）。
        odds: decimal 赔率（串关传联合赔率；须 >1）。
        cap_fraction: live 单注上限占 bankroll 比例（≤5%，默认 5%）。
        same_group_existing_prize: 同计税组当日在途潜在最高奖金（元）。
        shrinkage_factor: 外部不确定度收缩系数（默认 1.0，范围 (0, 1]）。
        p_hat: 可选校准点概率（live 模式下自动叠乘 Baker-McHale 参数不确定度收缩）。
        sigma_p: 可选校准概率标准差（缺省 0.0）。

    """
    if odds <= 1:
        raise ValueError(f"odds 须 > 1（decimal 口径），得到 {odds}")
    if not 0 < cap_fraction <= MAX_BET_FRACTION:
        raise ValueError(
            f"cap_fraction 须在 (0, {MAX_BET_FRACTION}] 内，得到 {cap_fraction}"
        )
    resolved_ev, eff_shrink, conservative_prob = _resolve_ev_and_shrinkage(
        mode=mode,
        odds=odds,
        ev=ev,
        p_hat=p_hat,
        sigma_p=sigma_p,
        shrinkage_factor=shrinkage_factor,
    )
    if resolved_ev <= 0:
        return StakeSuggestion(
            stake=0.0,
            tier=StakeTier.EV_NON_POSITIVE,
            same_group_existing_prize=(
                same_group_existing_prize if mode is BetMode.LIVE else 0.0
            ),
            shrinkage_factor=eff_shrink if mode is BetMode.LIVE else 1.0,
            reason=(
                f"EV {_pct(resolved_ev)} ≤ 0——建议不投（¥0）。EV 是诊断量非机会信号："
                "无正期望时不给注额，防止“看系统有推荐再自己加码”。"
            ),
        )
    if mode is BetMode.PAPER:
        return _flat_stake(bankroll)
    return _quarter_kelly_stake(
        bankroll,
        resolved_ev,
        odds,
        cap_fraction,
        same_group_existing_prize=same_group_existing_prize,
        shrinkage_factor=eff_shrink,
        conservative_prob=conservative_prob,
    )


def _flat_stake(bankroll: float) -> StakeSuggestion:
    """纸面 flat（红线）：bankroll×2% 截断 1–5%，下限 ¥2；未入金按最低注诚实说明。"""
    if bankroll <= 0:
        return StakeSuggestion(
            stake=MIN_STAKE_CNY,
            tier=StakeTier.FLAT,
            reason=(
                "纸面期一律 flat（红线）：资金池未入金——暂按竞彩最低注"
                f" ¥{MIN_STAKE_CNY:.0f} 建议，入金后按 bankroll 1–5% 校准"
            ),
        )
    upper = bankroll * MAX_BET_FRACTION
    target = min(max(bankroll * FLAT_FRACTION, bankroll * MIN_BET_FRACTION), upper)
    stake = max(_floor_even_yuan(target), MIN_STAKE_CNY)
    fraction = stake / bankroll
    reason = (
        f"纸面期一律 flat（红线）：bankroll × {_pct(FLAT_FRACTION)} 截断到 1–5% 区间"
        f" → ¥{stake:.2f}（占比 {_pct(fraction)}）"
        "——比例策略（Kelly）在前瞻 skill 过线前不启用，保证验证指标无偏"
    )
    if stake > upper:
        reason += f"；bankroll ¥{bankroll:.2f} 较小"
        reason += (
            f"：最低注 ¥{MIN_STAKE_CNY:.0f} 已超出 5% 上限（¥{round(upper, 2):.2f}）"
        )
        reason += "——建议先入金再按比例投注"
    return StakeSuggestion(
        stake=stake, tier=StakeTier.FLAT, fraction=fraction, reason=reason
    )


def _quarter_kelly_stake(
    bankroll: float,
    ev: float,
    odds: float,
    cap_fraction: float,
    *,
    same_group_existing_prize: float = 0.0,
    shrinkage_factor: float = 1.0,
    conservative_prob: float | None = None,
) -> StakeSuggestion:
    """
    真金 ¼ fractional Kelly：f* = EV/(odds−1) 取 1/4，截断单注 cap% 上限。

    结合 Baker-McHale 收缩与 ``evaluate_tax_cliff`` 免税硬帽（Ex-C8），
    比例建议不足 1% 下限（measure-09 语义）→ 按竞彩最低注参与并明示人裁决。
    """
    if bankroll <= 0:
        return StakeSuggestion(
            stake=0.0,
            tier=StakeTier.UNFUNDED,
            same_group_existing_prize=same_group_existing_prize,
            shrinkage_factor=max(0.0, min(1.0, shrinkage_factor)),
            reason=(
                "真金建议 = ¼ fractional Kelly（f* = EV/(odds−1) 取 1/4，"
                "单注上限截断），但资金池未入金——暂无注额建议（入金后按比例校准）"
            ),
        )
    shrink = max(0.0, min(1.0, shrinkage_factor))
    full = ev / (odds - 1)
    quarter = full * KELLY_FRACTION * shrink
    shrink_clause = (
        f"，经 Baker-McHale 收缩（×{shrink:.4f}）取 1/4 = {_pct(quarter)}"
        if shrink < 1.0 - 1e-6
        else f"，取 1/4 = {_pct(quarter)}"
    )
    capped = quarter > cap_fraction
    if quarter < MIN_BET_FRACTION:
        stake = MIN_STAKE_CNY
        capped = False  # 下限路径无截断面（比例语义已让位最低注）
        reason = (
            f"真金 ¼ fractional Kelly：f* = EV/(odds−1) = {_pct(full)}"
            f"{shrink_clause}——低于单注比例下限 1%"
            f"，按竞彩最低注 ¥{stake:.0f} 参与（或跳过，由人裁决）"
        )
        if stake > bankroll * cap_fraction:
            reason += "；bankroll 较小：最低注已超出上限——建议先入金再按比例投注"
    else:
        fraction = min(quarter, cap_fraction)
        stake = max(_floor_even_yuan(bankroll * fraction), MIN_STAKE_CNY)
        reason = (
            f"真金 ¼ fractional Kelly：f* = EV/(odds−1) = {_pct(full)}{shrink_clause}"
        )
        if capped:
            reason += (
                f"，已按单注上限 {cap_fraction * 100:.0f}% 截断 → {_pct(fraction)}"
            )
        else:
            reason += f" → 占比 {_pct(fraction)}"
        reason += (
            f" → ¥{stake:.2f}；单注比例上限 {cap_fraction * 100:.0f}%"
            f"（不足下限场景按竞彩最低 ¥{MIN_STAKE_CNY:.0f} 人裁决）"
        )
        if stake > bankroll * cap_fraction:
            reason += "；bankroll 较小：最低注已超出上限——建议先入金再按比例投注"
    eff_cons_prob = (
        conservative_prob if conservative_prob is not None else (ev + 1.0) / odds
    )
    stake, capped, tax_free_cap, tax_zone, reason = _apply_tax_cliff_guard(
        bankroll=bankroll,
        candidate_stake=stake,
        odds=odds,
        same_group_existing_prize=same_group_existing_prize,
        reason=reason,
        capped=capped,
        conservative_prob=eff_cons_prob,
    )
    return StakeSuggestion(
        stake=stake,
        tier=StakeTier.QUARTER_KELLY,
        fraction=stake / bankroll,
        full_kelly_fraction=full,
        capped=capped,
        tax_free_cap=tax_free_cap,
        tax_zone=tax_zone,
        same_group_existing_prize=same_group_existing_prize,
        shrinkage_factor=shrink,
        reason=reason,
    )


def tax_free_stake_cap(odds: float, *, prize_cap: float = TAX_FREE_THRESHOLD) -> float:
    """
    税感知单票注额帽（vision-build 票 12）：``floor(prize_cap / odds)``。

    使单票奖金 = stake×odds ≤ ``prize_cap``（缺省 ¥1 万）永处免税桶——
    超限按**全额** 20% 计税（偶然所得，2024-09-01 口径，见 betting/tax.py），
    +2% EV 越线即净 -18.4%，故帽是确定性 sizing 规则非人裁量。

    取整规则=向下取整到元（票面两选一写死，勿改参数化）：竞彩注额为元
    的整数倍，且元位向下取整比分位（0.01）保守——高赔端不把奖金顶到
    桶沿（分位取整 10000/2.0001 会给出 4999.75，元位取整给 4999）。

    池面（H7）不适用：奖池奖金额由瓜分决定不由赔率决定，大奖越线口径
    =税后（tax 视图），见 tax.tax_on_prize。串关传联合赔率（整注口径，
    与 suggest_stake 同语义）。

    Args:
        odds: decimal 赔率（串关传联合赔率；须 >1）。
        prize_cap: 免税桶奖金上限（元）——调用方按策略参数透传
            （与 tax 视图同源常量）。

    """
    if odds <= 1:
        raise ValueError(f"odds 须 > 1（decimal 口径），得到 {odds}")
    # W0-3 Bug 4 + Ticket 11: 共用单注 ¥2 基础票舍入（防 1.998 -> ¥4.00 隐形死区）
    base_prize, _ = base_ticket_win_payout([odds])
    unit_odds = max(odds, float(base_prize) / MIN_STAKE_CNY)
    cap = float((math.floor(prize_cap / unit_odds) // 2) * 2)
    while cap >= MIN_STAKE_CNY:
        if (cap / MIN_STAKE_CNY) * float(base_prize) <= prize_cap + 1e-12:
            break
        cap -= MIN_STAKE_CNY
    return max(0.0, cap)
