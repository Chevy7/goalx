"""彩池票级估值数值锚（报告审计票 08）。

返奖率整票只扣一次（既定模型）：ticketEV = ∏p × R/∏s − 1。
报告二数值判别样例钉死：四场各 p/s=1.25 → +58.69%（前端把含 R 的
场级"赔率"送进串关连乘会得 −56.42%，正负判反）。前端镜像
poolTicketAdvice 的同输入一致由 web 侧 lib/组件测试对同一组数字断言。
"""

from __future__ import annotations

import pytest

from goalx_backend.betting.pool_strategy import cold_candidates, ticket_view
from goalx_backend.data.pool import PoolMatchView, PoolSelectionView, parimutuel_ev


def _match(seq: int, prob: float, share: float) -> PoolMatchView:
    return PoolMatchView(
        match_seq=seq,
        league="测试",
        kickoff_utc="2026-11-06T10:00:00+00:00",
        home_team=f"主{seq}",
        away_team=f"客{seq}",
        selections=[
            PoolSelectionView(
                code="h", label="胜", prob=prob, prob_source="model", share=share
            ),
            PoolSelectionView(
                code="d", label="平", prob=0.2, prob_source="model", share=0.3
            ),
            PoolSelectionView(
                code="a", label="负", prob=0.3, prob_source="model", share=0.3
            ),
        ],
    )


def test_ticket_view_return_rate_applied_once() -> None:
    """报告二验收样例：四场各 p/s=1.25 → +58.69%（R 只扣一次）。"""
    views = [_match(seq, prob=0.5, share=0.4) for seq in range(1, 5)]  # p/s=1.25
    ticket = ticket_view(dict.fromkeys(range(1, 5), "h"), views)
    assert ticket.ev == pytest.approx(0.65 * 1.25**4 - 1, abs=1e-4)
    assert ticket.ev == pytest.approx(0.5869, abs=1e-4)


def test_ticket_view_nine_singles_mirror_frontend_fixture() -> None:
    """恰九场每场单选：与前端任9 页同输入一致（msw fixture 形态镜像）。

    前端 fixture 预选前 9 场：7 场 p/s=0.45/0.5、2 场（场 2/5）p/s=
    0.48/0.34 → EV = 0.65×∏(p/s) − 1 ≈ −0.3805。web 侧组件测试捕获
    stake-advice 请求体断言同一数值——两侧同输入同输出即验收②。
    """
    # 预选前 9 场：场 2/5 为冷门样本（p/s=0.48/0.34），其余 7 场 0.45/0.5
    cold = 0.48 / 0.34
    ratios = [0.9, cold, 0.9, 0.9, cold, 0.9, 0.9, 0.9, 0.9]
    views = [
        _match(seq, prob=ratio * 0.5, share=0.5) for seq, ratio in enumerate(ratios, 1)
    ]
    picks = dict.fromkeys(range(1, 10), "h")
    ticket = ticket_view(picks, views)
    expected = 0.65
    for ratio in ratios:
        expected *= ratio
    # ticket_view 输出按 4 位小数舍入：真值 −0.380366 → −0.3804
    assert ticket.ev == pytest.approx(expected - 1, abs=1e-4)
    assert ticket.ev == pytest.approx(-0.3804, abs=5e-5)


def _leg(seq: int, selections: list[tuple[str, float, float]]) -> PoolMatchView:
    """按 (code, prob, share) 显式构造一场；单腿 EV 按数据域公式随构随算。"""
    return PoolMatchView(
        match_seq=seq,
        league="测试",
        kickoff_utc="2026-11-06T10:00:00+00:00",
        home_team=f"主{seq}",
        away_team=f"客{seq}",
        selections=[
            PoolSelectionView(
                code=code,
                label={"h": "胜", "d": "平", "a": "负"}[code],
                prob=prob,
                prob_source="model",
                share=share,
                ev=parimutuel_ev(prob, share),
            )
            for code, prob, share in selections
        ],
    )


def test_cold_candidates_admit_weak_advantage_leg_with_ticket_gain() -> None:
    """票 06（E-22 修正）：弱优势单腿（自身 EV≤0）替换后整票增益为正 → 合法候选。

    旧口径「候选自身单腿 EV>0」下这类乘积票型候选恒为空集（E-22 撤回外推
    指出的盲区）；新口径门槛 = 整票增益 > 0 ⟺ p_to/s_to > p_from/s_from。
    """
    views = [
        _leg(1, [("h", 0.5, 0.55), ("d", 0.3, 0.2), ("a", 0.2, 0.25)]),
        _leg(2, [("h", 0.6, 0.5), ("d", 0.2, 0.3), ("a", 0.2, 0.2)]),
        _leg(3, [("h", 0.7, 0.6), ("d", 0.2, 0.2), ("a", 0.1, 0.2)]),
    ]
    base = {1: "h", 2: "h", 3: "h"}
    # 前提钉死：场 1 平局自身单腿 EV = 0.65×(0.3/0.2)−1 = −2.5% ≤ 0（弱优势），
    # 但 p/s = 1.5 > 基础向 h 的 0.5/0.55 ≈ 0.909 → 整票增益为正
    assert views[0].selections[1].ev == pytest.approx(-0.025, abs=1e-6)

    candidates = cold_candidates(views, base)

    assert [(seq, from_code, to_code) for _, seq, from_code, to_code in candidates] == [
        (1, "h", "d")
    ]
    # gain 语义 = 对基础票做该单处替换后的整票 EV 增益（与 ticket_view 同口径）：
    # 0.65×(0.3·0.6·0.7)/(0.2·0.5·0.6) − [0.65×(0.5·0.6·0.7)/(0.55·0.5·0.6)]
    # = 0.365 − (−0.172727…) ≈ 0.5377
    gain = candidates[0][0]
    base_ev = 0.65 * (0.5 * 0.6 * 0.7) / (0.55 * 0.5 * 0.6) - 1
    assert gain == pytest.approx(0.365 - base_ev, abs=1e-4)
    swapped = dict(base)
    swapped[1] = "d"
    assert gain == pytest.approx(
        ticket_view(swapped, views).ev - ticket_view(base, views).ev, abs=1e-3
    )


def test_cold_candidates_still_exclude_swaps_without_ticket_gain() -> None:
    """整票 EV 不增益的替换仍被排除：单腿自身 EV 为正（旧「正期望冷门」样本）
    也不豁免——门槛是整票增益，不是单腿正期望。"""
    views = [
        _leg(1, [("h", 0.6, 0.36), ("d", 0.34, 0.21), ("a", 0.06, 0.43)]),
        _leg(2, [("h", 0.5, 0.55), ("d", 0.3, 0.2), ("a", 0.2, 0.25)]),
    ]
    base = {1: "h", 2: "h"}
    # 前提钉死：场 1 平局自身单腿 EV = 0.65×(0.34/0.21)−1 ≈ +5.2% > 0（正期望
    # 冷门存在），但 p/s ≈ 1.619 < 基础向 h 的 0.6/0.36 ≈ 1.667 → 整票增益 ≤ 0
    assert views[0].selections[1].ev is not None
    assert views[0].selections[1].ev > 0

    candidates = cold_candidates(views, base)

    assert [(seq, from_code, to_code) for _, seq, from_code, to_code in candidates] == [
        (2, "h", "d")
    ]


def test_ticket_view_zero_share_degrades_to_none() -> None:
    """回归（三轴 review 2026-11-13）：份额 0.0 可流入基础腿（非 None）——
    与缺数据同路降级（picks 照返、估值为 None），否则 POOL_RETURN_RATE/
    ∏share 会 ZeroDivision；cold_candidates 已自护栏，本测试钉 ticket_view。"""
    views = [
        _leg(1, [("h", 0.5, 0.0), ("d", 0.3, 0.3), ("a", 0.2, 0.7)]),
        _leg(2, [("h", 0.5, 0.4), ("d", 0.3, 0.3), ("a", 0.2, 0.3)]),
    ]

    ticket = ticket_view({1: "h", 2: "h"}, views)

    assert ticket.picks == {"1": "h", "2": "h"}
    assert ticket.hit_prob is None
    assert ticket.est_odds is None
    assert ticket.ev is None
