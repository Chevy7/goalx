"""
多重检验共享助手：BH + 预注册供给过滤 + 双分母口径（method-audit-20261114 票 09）。

E-32 修订 E 的代码面（缝确认 2026-11-14，spec §票 09）：

- 输入=候选切片 ``(key, p, 预注册供给指标)``——供给指标如验证窗覆盖场数
  /供给读数，**与 p 值无关**；
- 输出=按预注册供给门槛过滤后的 BH 调整 p + 全分母/过滤分母**双口径** +
  剔除留痕行（每一被剔除候选携供给读数可复原）；
- 独立过滤合法性出处：Bourgon, Gentleman & Huber (2010), "Independent
  filtering increases detection power for high-throughput experiments",
  PNAS 107:9546–9551——与检验统计量（p）无关的过滤不破坏 FDR 控制，
  典型增益 ~50% 发现；供给门槛必须**预注册**（跑数后不得更换）；
- **红线（fail-loud）**：过滤条件依赖 p=违约（E-32 修订 C「任何先按门
  （或任何显隐性规则）筛减家族再校正的实现均属违约」在修订 E 下不放松）。
  本助手对传入谓词做 p 改写探针（p 分别置 0/0.5/1 与原值，keep 集必须
  逐候选一致），任何随 p 变化的过滤当场 ``ValueError``——按 p 筛的路径
  不可再现。

分母口径：过滤口径=操作面（消除断供 p=1.0 占位的 ×m_full/m_filtered 均匀
膨胀，E-48 实测 m=41 含 14 占位 → 过滤后 m=27，最小 adj 0.917→0.604）；
全分母口径=敏感性对照（审读者可见分母选择对存活的影响）。两口径并报，
不互吞。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any

__all__ = [
    "Candidate",
    "DualDenominatorBH",
    "SupplyRemoval",
    "bh_adjusted_p",
    "bh_with_supply_filter",
]


@dataclass(frozen=True)
class Candidate:
    """
    一个候选切片的多重检验输入面：p 值 + 预注册供给指标。

    p∈[0,1]（不可计算者按调用方约定折 1.0——占位语义由装载方声明）；
    supply=供给指标读数（无读数由装载方折 0.0=未达门槛，仍与 p 无关）。
    """

    key: str
    p: float
    supply: float


@dataclass(frozen=True)
class SupplyRemoval:
    """剔除留痕行：被供给门槛机械剔除的候选（供给读数随行，可复原可审计）。"""

    key: str
    supply: float
    note: str


@dataclass(frozen=True)
class DualDenominatorBH:
    """双口径 BH 结果（过滤口径=操作面；全分母=敏感性对照）。"""

    alpha: float
    m_full: int
    m_filtered: int
    adj_p_full: dict[str, float]
    adj_p_filtered: dict[str, float]
    removed: tuple[SupplyRemoval, ...]
    #: 过滤口径 adj ≤ α 的通过者（晋升门操作面）
    survivors: frozenset[str]
    #: 全分母口径 adj ≤ α 的通过者（敏感性对照，⊆ 过滤口径通过者的上界参照）
    survivors_full: frozenset[str]

    def as_report(self) -> dict[str, Any]:
        """报告面（周报/轮裁定 stdout 消费的双口径摘要）。"""
        return {
            "alpha": self.alpha,
            "m_full": self.m_full,
            "m_filtered": self.m_filtered,
            "survivors": sorted(self.survivors),
            "survivors_full": sorted(self.survivors_full),
            "removed": [(row.key, row.supply, row.note) for row in self.removed],
        }


def bh_adjusted_p(pairs: Sequence[tuple[str, float]]) -> dict[str, float]:
    """
    Benjamini–Hochberg 调整 p 值（族=传入全部 p；单调化 step-up）。

    adj_(i) = min_{j≥i} min(1, p_(j)·m/j)——对族尺寸 m 齐次：剔除排序
    垫底的占位（p=1.0）不改真实候选秩次，全体 adj 按 m 缩放（E-48 的
    ×41/27≈1.52 均匀膨胀正是这一机械效应，票 04 T-1 闭式复算）。
    """
    if not pairs:
        return {}
    m = len(pairs)
    ranked = sorted(pairs, key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m, 0, -1):
        key, p = ranked[i - 1]
        running = min(running, 1.0, p * m / i)
        adj[key] = running
    return adj


def _assert_p_independent(
    candidates: Sequence[Candidate], supply_ok: Callable[[Candidate], bool]
) -> None:
    """
    P 改写探针（红线）：供给过滤条件与 p 无关的运行时验证。

    对每个候选分别以「原 p / p=0.0 / p=0.5 / p=1.0」求值谓词，keep 决策
    必须逐候选一致——任何随 p 变化的过滤=按 p 筛=违约（修订 C 红线），
    当场 fail-loud。探针只改 p，供给读数原样（过滤的合法输入面）。
    """
    probes: list[list[bool]] = []
    for probe_p in (None, 0.0, 0.5, 1.0):
        row = [
            supply_ok(c if probe_p is None else replace(c, p=probe_p))
            for c in candidates
        ]
        probes.append(row)
    if any(row != probes[0] for row in probes[1:]):
        msg = (
            "供给过滤条件依赖 p 值（p 改写探针 keep 集不一致）——按 p 筛"
            "=违约：E-32 修订 C 红线在修订 E 下不放松，过滤条件只能是预注册"
            "的供给/n 门槛（与 p 无关）"
        )
        raise ValueError(msg)


def bh_with_supply_filter(
    candidates: Sequence[Candidate],
    *,
    supply_ok: Callable[[Candidate], bool],
    alpha: float = 0.05,
) -> DualDenominatorBH:
    """
    预注册供给过滤 + BH 双口径（E-32 修订 E 共享助手主入口）。

    - 全分母口径：全族 BH（含占位——E-32 修订 C 的保守口径，作敏感性
      对照保留）；
    - 过滤口径：供给达标者 BH（分母=达标数 m_filtered）——操作面；
    - 剔除留痕：供给不达标者逐行 ``SupplyRemoval``（供给读数+注记）。

    调用方职责：供给门槛**预注册**（如 EM-1 §4 验证窗 n 地板 200 场），
    跑数后不得更换；无供给读数的候选由装载方折 0.0（=未达门槛）。
    """
    _assert_p_independent(candidates, supply_ok)
    for cand in candidates:
        if not math.isfinite(cand.p) or not 0.0 <= cand.p <= 1.0:
            msg = f"p 值必须在 [0,1]（不可计算者由装载方折 1.0）: {cand.key}={cand.p}"
            raise ValueError(msg)
    kept = [cand for cand in candidates if supply_ok(cand)]
    removed = tuple(
        SupplyRemoval(
            key=cand.key,
            supply=cand.supply,
            note=f"供给门槛剔除（supply={cand.supply}）——p 无关预注册过滤，E-32 修订 E",
        )
        for cand in candidates
        if not supply_ok(cand)
    )
    adj_full = bh_adjusted_p([(cand.key, cand.p) for cand in candidates])
    adj_filtered = bh_adjusted_p([(cand.key, cand.p) for cand in kept])
    return DualDenominatorBH(
        alpha=alpha,
        m_full=len(candidates),
        m_filtered=len(kept),
        adj_p_full=adj_full,
        adj_p_filtered=adj_filtered,
        removed=removed,
        survivors=frozenset(k for k, p in adj_filtered.items() if p <= alpha),
        survivors_full=frozenset(k for k, p in adj_full.items() if p <= alpha),
    )
