"""多重检验共享助手测试（method-audit-20261114 票 09，E-32 修订 E）。

被测面=goalx_backend.evaluation.multiple_testing 纯函数接缝：BH 调整 p+
预注册供给过滤（p 无关红线 fail-loud）+全分母/过滤分母双口径+剔除留痕。

黄金数字真源（闭式，票 04 报告在案）：
- E-48 轮级单家族 m=41 含 14 个 p=1.0 占位 → 过滤后 m=27；
- 最小调整后 p 0.917（m=41，机器账 0.916）→ 0.604（m=27）——占位膨胀
  ×(41/27)≈1.52 消除（BH adj 对家族尺寸齐次缩放，占位排序垫底不改实
  候选秩次）；
- 前瞻例（research/04 §三 T-1）：p=0.0018 信号 m=27 adj≈0.049 存活、
  m=41 adj≈0.074 死。
"""

from __future__ import annotations

import math

import pytest

from goalx_backend.evaluation.multiple_testing import (
    Candidate,
    bh_adjusted_p,
    bh_with_supply_filter,
)

FLOOR = 200.0  # 预注册供给门槛（EM-1 协议 §4 验证窗 n 地板；E-48 形态同构）


def _supply_ok(c: Candidate) -> bool:
    """合法供给谓词：只看供给指标，与 p 无关。"""
    return c.supply >= FLOOR


# ---- 红线：任何依赖 p 的过滤条件必须 fail-loud（修订 E 铁则） ----


class TestPIndependenceRedLine:
    def test_p_dependent_predicate_raises(self):
        # 直接按 p 筛（按 p 筛=违约，修订 C 红线在修订 E 下不放松）
        cands = [
            Candidate(f"c{i}", p=0.1 * i, supply=100.0 + 10 * i) for i in range(1, 6)
        ]
        with pytest.raises(ValueError, match=r"依赖 p 值"):
            bh_with_supply_filter(cands, supply_ok=lambda c: c.p < 0.3)

    def test_mixed_predicate_with_p_term_raises(self):
        # 混入 p 项的谓词（供给达标 OR p 极小）同样违约——供给不足的候选在
        # p 改写探针下 keep 决策翻转（p=0 时被 p 项捞回），当场炸
        cands = [
            Candidate("low", p=0.5, supply=90.0),
            Candidate("ok", p=0.2, supply=250.0),
        ]
        with pytest.raises(ValueError, match=r"依赖 p 值"):
            bh_with_supply_filter(
                cands, supply_ok=lambda c: c.supply >= FLOOR or c.p <= 0.001
            )

    def test_legit_supply_predicate_passes_probe(self):
        # 合法谓词（含 0/空家族边界）不误伤
        cands = [
            Candidate("ok", p=0.02, supply=250.0),
            Candidate("cut", p=1.0, supply=30.0),
        ]
        result = bh_with_supply_filter(cands, supply_ok=_supply_ok)
        assert result.m_full == 2
        assert result.m_filtered == 1

    def test_empty_family_degrades_to_empty(self):
        result = bh_with_supply_filter([], supply_ok=_supply_ok)
        assert result.m_full == 0
        assert result.m_filtered == 0
        assert not result.survivors
        assert not result.removed


class TestInputValidation:
    def test_p_out_of_unit_interval_raises(self):
        with pytest.raises(ValueError, match="p"):
            bh_with_supply_filter(
                [Candidate("x", p=1.2, supply=250.0)], supply_ok=_supply_ok
            )

    def test_p_nan_raises(self):
        with pytest.raises(ValueError, match="p"):
            bh_with_supply_filter(
                [Candidate("x", p=math.nan, supply=250.0)], supply_ok=_supply_ok
            )


# ---- BH 调整 p 本体（独立算路：单调化 step-up） ----


def test_bh_adjusted_p_closed_form():
    # m=3、p=(a=0.01, b=0.04, c=0.03)：秩 a(1)/c(2)/b(3)；后缀 min 单调化
    # adj(b)=0.04·3/3=0.04；adj(c)=min(0.04, 0.03·3/2=0.045)=0.04；
    # adj(a)=min(0.03, 0.045, 0.04)=0.03——a/c 两口径均 ≤0.05 过 BH
    adj = bh_adjusted_p([("a", 0.01), ("b", 0.04), ("c", 0.03)])
    assert adj["a"] == pytest.approx(0.03)
    assert adj["b"] == pytest.approx(0.04)
    assert adj["c"] == pytest.approx(0.04)
    assert bh_adjusted_p([]) == {}


# ---- 黄金样例：E-48 形态（m=41 含 14 占位 → 过滤后 m=27） ----


def _e48_family() -> list[Candidate]:
    """E-48 同构族：27 真实候选（供给达标）+ 14 断供/未达门槛占位（p=1.0）。

    真实 p 取 p_(j)=0.604·j/27（j=1..27）：秩 1 名义 p=0.604/27，
    BH 调整后 p 全体恒 0.604（m=27）——闭式 p_j·m/j 不随 j 变，恰好
    钉死「全体 ×(41/27) 均匀膨胀」的机械效应（票 04 T-1 复算形态）。
    """
    real = [
        Candidate(f"real{j:02d}", p=0.604 * j / 27.0, supply=250.0)
        for j in range(1, 28)
    ]
    placeholders = [
        Candidate(f"cut{i:02d}", p=1.0, supply=100.0 + i) for i in range(14)
    ]
    return real + placeholders


class TestE48GoldenShape:
    def test_dual_denominators_and_min_adj_recovery(self):
        result = bh_with_supply_filter(_e48_family(), supply_ok=_supply_ok)
        assert result.m_full == 41  # E-48 机器账分母
        assert result.m_filtered == 27  # 剔 14 占位后的分母
        # 最小 adj：m=27 → 0.604（票 04 复算）；m=41 → 0.917（机器账 0.916）
        assert result.adj_p_filtered["real01"] == pytest.approx(0.604, abs=2e-3)
        assert result.adj_p_full["real01"] == pytest.approx(0.917, abs=2e-3)
        # ×1.52 均匀膨胀消除：占位垫底不改真实候选秩次，adj 按分母齐次缩放
        for cand in _e48_family():
            if cand.p < 1.0:
                expected = min(1.0, result.adj_p_filtered[cand.key] * 41 / 27)
                assert result.adj_p_full[cand.key] == pytest.approx(expected, abs=1e-9)
        # 两口径都无存活（GATE=FAIL 与 E-48 落账一致，零翻案）
        assert not result.survivors
        assert not result.survivors_full

    def test_removal_audit_rows(self):
        result = bh_with_supply_filter(_e48_family(), supply_ok=_supply_ok)
        assert len(result.removed) == 14
        removed_keys = {row.key for row in result.removed}
        assert removed_keys == {f"cut{i:02d}" for i in range(14)}
        for row in result.removed:
            assert row.supply < FLOOR  # 剔除原因可复原（供给读数随行留痕）


class TestForwardSurvivalRecovery:
    def test_p_0018_signal_survives_filtered_denominator_only(self):
        # 票 04 前瞻例：p=0.0018 信号 m=27 adj≈0.049 存活、m=41 adj≈0.074 死
        cands = [Candidate("signal", p=0.0018, supply=250.0)]
        cands += [Candidate(f"weak{i:02d}", p=0.5, supply=250.0) for i in range(26)]
        cands += [Candidate(f"cut{i:02d}", p=1.0, supply=90.0) for i in range(14)]
        result = bh_with_supply_filter(cands, supply_ok=_supply_ok)
        assert result.m_filtered == 27
        assert result.m_full == 41
        assert result.adj_p_filtered["signal"] == pytest.approx(0.0018 * 27, abs=2e-4)
        assert result.adj_p_full["signal"] == pytest.approx(0.0018 * 41, abs=2e-4)
        assert result.survivors == frozenset({"signal"})
        assert not result.survivors_full  # 全分母口径死——分母选择改变存活的敏感性面

    def test_strong_signal_survives_both_denominators(self):
        cands = [Candidate("strong", p=0.0001, supply=250.0)]
        cands += [Candidate(f"weak{i:02d}", p=0.5, supply=90.0) for i in range(26)]
        result = bh_with_supply_filter(cands, supply_ok=_supply_ok)
        assert result.survivors == frozenset({"strong"})
        assert result.survivors_full == frozenset({"strong"})  # 占位不封死真强信号


class TestFullDenominatorSubsetClaimIsConditional:
    def test_small_p_removed_candidate_reverses_subset_relation(self):
        """correctness F1 回归：「survivors_full ⊆ survivors」一般不成立。

        反例（审查者实证）：kept p=0.02 + kept p=0.9 + removed p=0.0001
        （supply=90<200），α=0.035——被剔除候选带小 p 时占全分母顶部秩，
        把保留候选秩下推（0.02 落秩 2：0.02·3/2=0.03≤α 通过）而过滤口径
        下它是秩 1（0.02·2=0.04>α 死）：全分母通过集反而更大。全分母
        「保守上界」仅在被剔除者 p 垫底（E-48 p=1.0 占位形态）时成立。
        """
        cands = [
            Candidate("kept1", p=0.02, supply=250.0),
            Candidate("kept2", p=0.9, supply=250.0),
            Candidate("removed1", p=0.0001, supply=90.0),
        ]
        result = bh_with_supply_filter(cands, supply_ok=_supply_ok, alpha=0.035)
        assert result.m_filtered == 2
        assert result.m_full == 3
        # 过滤口径（操作面）：kept1 adj=0.02×2=0.04>α → 无通过者
        assert result.adj_p_filtered["kept1"] == pytest.approx(0.04)
        assert result.survivors == frozenset()
        # 全分母口径：removed1 占秩 1（adj=0.0003）、kept1 落秩 2（adj=0.03）
        # → 双双通过——包含关系反向（survivors ⊊ survivors_full）
        assert result.adj_p_full["removed1"] == pytest.approx(0.0003)
        assert result.adj_p_full["kept1"] == pytest.approx(0.03)
        assert result.survivors_full == frozenset({"kept1", "removed1"})
        assert result.survivors < result.survivors_full  # 反向包含钉死
        # 操作面不受影响：晋升门只读过滤口径（removed1 已剔除不可能晋升）
        assert "removed1" not in result.adj_p_filtered
