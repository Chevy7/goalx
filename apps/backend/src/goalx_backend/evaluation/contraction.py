"""
收缩双钟与五级反向金丝雀（vision-build 票 08）。

prereg 附录（edge-program prereg 文件族 06-prereg-appendix-contraction-
clocks，冻结 2026-11-10）的代码面：五级反向金丝雀（L0 全速→L1 停新注册
→L2 停探针+自动选票→L3 采集缩监测最小集→L4 全停只留漂移监测）、双钟
触发判据、四信号重扫唤醒（PSI 越阈等）。双钟日历腿 2026-11-11 人裁改
活动量（mining-loop 票 03 裁决二③：CLV 主钟=最近 50 注活动窗〔原 183
日滚动〕；探索钟=52 周批轮止损窗〔原 365 日〕，验证介质=历史回放非钟）。

不变量（票 08）：
- 分级/触发/重扫全预注册在先；级别变更只能人 CLI（actor=human 前缀，
  agent 无路径）；变更落痕 contraction_transitions（v52 append-only），
  现态=最新行。
- 钟只建议不执行：读数越门=告警面（晨检+月读），永无自动降级。
- 逐级降逐级可逆（转移图=相邻一级，重升必经 L2）；漂移监测+季度轻扫
  常设不撤。
- 常数=prereg D 节冻结值；调整=改代码=PR 人审（代码永不自改）。
"""

from __future__ import annotations

import bisect
import json
import math
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from itertools import pairwise
from statistics import fmean, median, pstdev, quantiles
from typing import cast

from goalx_backend.betting.versioning import (
    rolling_clv_window_rows,
    settled_live_clv_rows,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.evaluation import edge_scan, h8_drift, jc_overround

# ---- prereg 常数（附录 D 节冻结值；调整=改代码=PR 人审） ----

CLV_CLOCK_THRESHOLD = 0.03  # 3%（概率域）——点估计腿：窗 50 均值（票 09 后不变）
CLV_CLOCK_MIN_N = 50  # 票 01 触发器 A 滚动窗同数＝活动窗注数（2026-11-11 人裁）
#: 票 09（method-audit-20261114，2026-11-14，E-36 修订）：显著性腿从固定样本
#: 2.0SE 检验换 anytime-valid 置信序列（normal mixture 界，见
#: ``clv_clock_cs_half_width``）。单侧 α 取与旧 2.0SE 门等效水平
#: α=Φ(−2)=0.5·erfc(2/√2)≈0.02275（票面人裁决项未裁、spec 要求选型带
#: 出处：Howard, Ramdas, McAuliffe & Sekhon (2021), "Time-uniform,
#: nonparametric, nonasymptotic confidence sequences", Ann. Statist.
#: 49(2):1055–1080——normal mixture 置信序列；ρ² 调谐参考 Waudby-Smith &
#: Ramdas (2023) §betting CS 的「按预期样本量选 ρ」）。判定腿样本=累计流
#: （``settled_live_clv_rows``，**限定现役 strategy_version**——correctness
#: F3：退役引擎史行不入流，防负史永久拖低 CS 下界=假触发后门），窗 50
#: 反复读数的 peeking 校正由此生效；
#: ρ²=0.2=在预注册读数点 n*=50 处最小化半宽的闭式解（u=n·ρ²≈10 使
#: (u+1)/u·ln((u+1)/α²) 最小）。
CLV_CLOCK_ALPHA = 0.5 * math.erfc(2.0 / math.sqrt(2.0))  # =Φ(−2)≈0.02275
CLV_CLOCK_CS_RHO2 = 0.2  # mixture 尺度 ρ²（调谐于 n*=50；大 n 仅 log 因子敏感）
#: 探索钟止损窗=回路轮次（周拍活跃日计数；2026-11-11 人裁 mining-loop 票 03
#: 裁决一 A/二③：原 365 日日历窗废止——验证介质=历史回放，钟量的是回路
#: 产出率，剩余价值=LLM 费用止损；52 轮=原 12 月窗的周批等价）。
EXPLORATION_WINDOW_ROUNDS = 52
#: B.3 探针全停计时窗（prereg 附录 B.3：L2+ 满窗且四信号零触发→建议再降一级）
B3_WINDOW_DAYS = 183
#: 探索钟锚点=周批首跑日（轮 0 标记；轮次真源=weekly_agent_state 的
#: round_counter face 行）。运行面真源=exploration_clock_anchor 账行（v54，
#: 周批首跑经 ensure_exploration_anchor 一次性钉值）；本常量=无账行时的
#: 兜底（票 08 冻结值 None，账行落值前读数恒 unanchored）。
EXPLORATION_CLOCK_ANCHOR: str | None = None
EM_SWEEP_FRESH_HOURS = 26.0  # EM 阵列新鲜界（晨检同口径；s5 期次节奏不进）
#: EM 日频阵列（新鲜度面）：与晨检项 17 同集合
_EM_DAILY_SCANNERS = ("s1", "s2", "s4")
PSI_THRESHOLD = 0.25  # 越阈（严格 >；业界 0.1/0.25 档，0.25=显著移位）
PSI_BINS = 10  # 等频分箱数（参考十分位）
SIGNAL_CURRENT_WINDOW_DAYS = 30  # 信号当前窗
SIGNAL_REFERENCE_WINDOW_DAYS = 90  # 信号参考窗


class ContractionLevel(StrEnum):
    """收缩级别（五级反向金丝雀，prereg 附录 A 节）。"""

    L0 = "L0"  # 全速
    L1 = "L1"  # 停新注册
    L2 = "L2"  # 停探针+自动选票
    L3 = "L3"  # 采集缩到监测最小集
    L4 = "L4"  # 全停只留漂移监测


#: 梯序（相邻一级可转移；跳级/自环恒拒）
_LEVEL_LADDER: tuple[ContractionLevel, ...] = (
    ContractionLevel.L0,
    ContractionLevel.L1,
    ContractionLevel.L2,
    ContractionLevel.L3,
    ContractionLevel.L4,
)


def _adjacent_pairs() -> list[tuple[ContractionLevel, ContractionLevel]]:
    """相邻级别对（(L0,L1)…(L3,L4)）。"""
    return list(pairwise(_LEVEL_LADDER))


# 逐级降 + 逐级可逆（重升必经 L2 是相邻步进的自然结果——深收缩态回
# L0 唯一路径 L4→L3→L2→L1→L0，L2=重验证停靠级，prereg A 节）
_ADJACENT = _adjacent_pairs()
_ALLOWED_TRANSITIONS: frozenset[tuple[ContractionLevel, ContractionLevel]] = frozenset(
    _ADJACENT + [(nxt, lvl) for lvl, nxt in _ADJACENT]
)


def transition_allowed(
    from_level: ContractionLevel, to_level: ContractionLevel
) -> bool:
    """转移谓词：恰允许相邻一级（跳级/自环拒绝，全表单测钉死）。"""
    return (from_level, to_level) in _ALLOWED_TRANSITIONS


def level_rank(level: ContractionLevel) -> int:
    """级别的梯序（L0=0 … L4=4；建议已处置判定=现级序 ≥ 建议级序）。"""
    return _LEVEL_LADDER.index(level)


@dataclass(frozen=True)
class DeploymentPlan:
    """
    一个收缩级别的 deployment 动作面（纯映射，票 03 周批落地后消费）。

    weekly_batch/monthly_read_cadence/ingest_scope 是「暂停/改名不删」的
    表达：deployment 配置仍在，动作按级别改道。shadow_retrain（票 07）=
    影子重训拍开关：L2+ 停（烧算力面收缩）——与 drift_monitoring（只读
    漂移监测，恒开）是两面。
    """

    new_registrations: bool
    probes_and_auto_selection: bool
    weekly_batch: str  # "run" | "paused"
    monthly_read_cadence: str  # "monthly" | "quarterly"
    ingest_scope: str  # "full" | "monitoring_minimal" | "drift_only"
    drift_monitoring: bool
    shadow_retrain: bool


#: 级别→动作面（prereg E 节映射；漂移监测恒开=常设不撤）
_PLANS: dict[ContractionLevel, DeploymentPlan] = {
    ContractionLevel.L0: DeploymentPlan(
        new_registrations=True,
        probes_and_auto_selection=True,
        weekly_batch="run",
        monthly_read_cadence="monthly",
        ingest_scope="full",
        drift_monitoring=True,
        shadow_retrain=True,
    ),
    ContractionLevel.L1: DeploymentPlan(
        new_registrations=False,
        probes_and_auto_selection=True,
        weekly_batch="run",
        monthly_read_cadence="monthly",
        ingest_scope="full",
        drift_monitoring=True,
        shadow_retrain=True,
    ),
    ContractionLevel.L2: DeploymentPlan(
        new_registrations=False,
        probes_and_auto_selection=False,
        weekly_batch="paused",
        monthly_read_cadence="quarterly",
        ingest_scope="full",
        drift_monitoring=True,
        shadow_retrain=False,
    ),
    ContractionLevel.L3: DeploymentPlan(
        new_registrations=False,
        probes_and_auto_selection=False,
        weekly_batch="paused",
        monthly_read_cadence="quarterly",
        ingest_scope="monitoring_minimal",
        drift_monitoring=True,
        shadow_retrain=False,
    ),
    ContractionLevel.L4: DeploymentPlan(
        new_registrations=False,
        probes_and_auto_selection=False,
        weekly_batch="paused",
        monthly_read_cadence="quarterly",
        ingest_scope="drift_only",
        drift_monitoring=True,
        shadow_retrain=False,
    ),
}


def deployment_plan(level: ContractionLevel) -> DeploymentPlan:
    """级别→deployment 动作映射（纯函数可复算；L0→L1→L0 演练的恢复面）。"""
    return _PLANS[level]


# ---- 级别账（contraction_transitions，v52 append-only；变更恒人 CLI）----


class InvalidLevelTransition(ValueError):
    """非法级别转移（谓词拒绝或非人 actor；转移零写入）。"""


def current_level(conn: sqlite3.Connection) -> ContractionLevel:
    """现收缩级别=最新 transitions 行 to 级（genesis L0 随 v52 落账，账非空）。"""
    row = conn.execute(
        "SELECT level FROM contraction_transitions ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:  # pragma: no cover - v52 genesis 钉死账非空
        return ContractionLevel.L0
    return ContractionLevel(str(row["level"]))


def current_plan(conn: sqlite3.Connection) -> DeploymentPlan:
    """现级别的 deployment 动作面（票 03 周批 deployment 消费口）。"""
    return deployment_plan(current_level(conn))


def set_level(
    conn: sqlite3.Connection,
    to_level: ContractionLevel,
    *,
    actor: str,
    reason: str,
) -> ContractionLevel:
    """
    落一次级别变更（先验谓词；非法抛 InvalidLevelTransition 且零写入）。

    级别变更恒人审（prereg A 节：agent 无路径）——只允许 actor 以
    ``human`` 起头的调用方（人 CLI），任何方向的变更（升/降）都不得走
    自动路径：钟只建议不执行（晨检/月读=告警面）。check-then-act 在
    BEGIN IMMEDIATE 写事务内闭环（票 01 correctness F1 同构）。
    """
    with atomic(conn):
        from_level = current_level(conn)
        if not transition_allowed(from_level, to_level):
            raise InvalidLevelTransition(
                f"非法级别转移: {from_level.value} → {to_level.value}"
                + "（相邻一级，跳级/自环拒绝；要快=连发相邻 CLI）"
            )
        if not actor.startswith("human"):
            raise InvalidLevelTransition(f"级别变更恒人 CLI（actor={actor} 无路径）")
        conn.execute(
            """
            INSERT INTO contraction_transitions (level, actor, reason, ts)
            VALUES (?, ?, ?, ?)
            """,
            (to_level.value, actor, reason, utc_now_iso()),
        )
    return from_level


# ---- CLV 主钟（prereg B.1：滚动 183 日 / 3% 阈 / 2SE 单侧 / n≥50）----


@dataclass(frozen=True)
class CLVClockReading:
    """CLV 主钟一次读数（概率域均值；insufficient 只报不判）。"""

    window_start: str
    window_end: str
    n: int
    mean: float | None
    se: float | None
    status: str  # "ok" | "insufficient"
    clock: str = "clv_main"
    #: 累计流统计（票 09/E-36 修订；correctness F3 限定现役引擎）：显著性腿
    #: 判定样本=**现役 strategy_version** 的全量已结算纸面 CLV（无窗上限——
    #: 退役引擎史行不入流，防负史永久拖低 CS 下界=假触发后门）；窗面
    #: n/mean/se（晨检消费形状）不变。回放/单流面缺累计时置 0/None（谓词
    #: 回退窗口统计套同款 CS 界，见 ``clv_clock_fired_from_stats``）。
    cum_n: int = 0
    cum_mean: float | None = None
    cum_se: float | None = None
    #: 累计流所属现役版本 label（None=无现役版本，读数 fail-closed insufficient）
    cum_strategy: str | None = None

    @property
    def fired(self) -> bool:
        """触发建议 L1（严格不等，恰界不触发；n 不足恒不触发）。"""
        if self.status != "ok" or self.mean is None or self.se is None:
            return False
        return clv_clock_fired_from_stats(
            self.n,
            self.mean,
            self.se,
            cum_n=self.cum_n,
            cum_mean=self.cum_mean,
            cum_se=self.cum_se,
        )


def clv_clock_cs_half_width(n: int, se: float) -> float:
    """
    anytime-valid 置信序列半宽（票 09/E-36 修订选型，写死出处与常数）。

    **选型**：Howard, Ramdas, McAuliffe & Sekhon (2021), "Time-uniform,
    nonparametric, nonasymptotic confidence sequences", Ann. Statist.
    49(2):1055–1080 的 normal mixture 置信序列——对均值的置信下界在
    **一切时点同时**成立（P(μ 越界于任意 t)≤α），正是滚动 50 注反复读数
    （逐月显式读+晨检逐日只读）需要的 peeking 校正；固定样本 z 检验在
    重复读数下误差率复利（G-1：假阴性方向=真 edge 存在时过早收缩）。

    **公式**（正态 mixture，子高斯尺度 σ=se·√n 代入）：

        w(n) = se · sqrt( ((n·ρ²+1)/(n·ρ²)) · ln((n·ρ²+1)/α²) )

    **常数**：α=CLV_CLOCK_ALPHA=Φ(−2)≈0.02275（与旧 2.0SE 单侧等效，
    「换界后晨检语义不变、只换判定数学」）；ρ²=CLV_CLOCK_CS_RHO2=0.2
    （预注册读数点 n*=50 处最小化半宽的闭式解 u=n·ρ²≈10；大 n 仅 log
    因子敏感——累计流增长下宽度仍随 1/√n 收缩）。n=50 时 w=3.31069·se
    （比旧 2.0·se 宽——anytime 一致性的代价）。
    """
    u = n * CLV_CLOCK_CS_RHO2
    return se * math.sqrt((u + 1.0) / u * math.log((u + 1.0) / (CLV_CLOCK_ALPHA**2)))


def clv_clock_fired(clvs: Sequence[float]) -> bool:
    """
    主钟谓词（单流形）：n≥50 ∧ mean<3% ∧ 非显著为正（严格不等，恰界不触发）。

    「非显著为正」= anytime-valid CS 下界 ≤0（票 09/E-36 修订，见
    ``clv_clock_cs_half_width``），即 ¬(mean>0 ∧ mean>w(n))；恰 w 不显著
    （严格 > 才显著）。单流形无累计读数（B.1 回放面/边界测试独立算路），
    套本流统计的 CS 界——w(50)=3.31·se 比旧 2SE 宽，读数面语义不变。
    SE=pstdev/√n（票 01 触发器 A 同款算路）。
    """
    if len(clvs) < CLV_CLOCK_MIN_N:
        return False
    mean = fmean(clvs)
    se = pstdev(clvs) / (len(clvs) ** 0.5)
    return clv_clock_fired_from_stats(len(clvs), mean, se)


def clv_clock_fired_from_stats(
    n: int,
    mean: float,
    se: float,
    *,
    cum_n: int = 0,
    cum_mean: float | None = None,
    cum_se: float | None = None,
) -> bool:
    """
    主钟谓词（统计量形：读数账回放与 B.1 边界测试的独立算路口）。

    票 09/E-36 修订：点估计腿不变（窗 n≥50 ∧ 窗 mean<3%）；显著性腿=
    **累计流** anytime-valid CS（cum_* 提供时——累计 n 随读数增长，真 edge
    下下界稳定 >0，「滚动 50 注反复读数」的过早收缩风险由此消除）；无累计
    读数（回放面/单流）回退窗口统计套同款 CS 界（保守可复算）。
    """
    if n < CLV_CLOCK_MIN_N:
        return False
    if mean >= CLV_CLOCK_THRESHOLD:
        return False
    if cum_n > 0 and cum_mean is not None and cum_se is not None:
        j_mean, j_width = cum_mean, clv_clock_cs_half_width(cum_n, cum_se)
    else:  # 无累计读数（回放面/单流）：回退窗口统计套同款 CS 界
        j_mean, j_width = mean, clv_clock_cs_half_width(n, se)
    return not (j_mean > 0.0 and j_mean > j_width)


def clv_clock_reading(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> CLVClockReading:
    """
    主钟读数：探针注面活动窗=最近 50 注已结算 auto 纸面 CLV（触发器 A 同窗）。

    2026-11-11 人裁（mining-loop 票 03 裁决二③）：日历 183 日腿废止，
    窗=注数活动量——探针注稀疏期不因日历流逝而虚耗窗。n<50=insufficient
    只报不判（prereg B.1）。窗端点：window_start=窗内首注 settled_at
    （数据跨度，无注=读数时刻）；window_end=**读数时刻**（F3 裁定的
    读数账防重键口径——冻结窗下两次真实读各留一行，不可用末注
    settled_at，否则 INSERT OR IGNORE 吞行断流）。

    票 09/E-36 修订：另载累计流统计（cum_*）供显著性腿（anytime-valid CS）
    判定；窗面 n/mean/se（晨检消费形状）不变——「换界后晨检语义不变、只换
    判定数学」。correctness F3：累计流**限定现役 strategy_version**
    （``settled_live_clv_rows``——退役引擎史行不入流）；**无现役版本=
    fail-closed insufficient 不触发**（钟守护的是现役引擎，找不到守护对象
    只报不判）。此参数待人裁追认。
    """
    resolved = now or datetime.now(UTC)
    rows = rolling_clv_window_rows(conn)
    clvs = [clv for _, clv in rows]
    window_start = rows[0][0] if rows else resolved.isoformat(timespec="seconds")
    window_end = resolved.isoformat(timespec="seconds")
    live_label, cum_rows = settled_live_clv_rows(conn)
    cum_clvs = [clv for _, clv in cum_rows]
    cum_n = len(cum_clvs)
    cum_mean = fmean(cum_clvs) if cum_clvs else None
    cum_se = pstdev(cum_clvs) / (cum_n**0.5) if cum_clvs else None
    if len(clvs) < CLV_CLOCK_MIN_N or live_label is None:
        return CLVClockReading(
            window_start=window_start,
            window_end=window_end,
            n=len(clvs),
            mean=None,
            se=None,
            status="insufficient",
            cum_n=cum_n,
            cum_mean=cum_mean,
            cum_se=cum_se,
            cum_strategy=live_label,
        )
    return CLVClockReading(
        window_start=window_start,
        window_end=window_end,
        n=len(clvs),
        mean=fmean(clvs),
        se=pstdev(clvs) / (len(clvs) ** 0.5),
        status="ok",
        cum_n=cum_n,
        cum_mean=cum_mean,
        cum_se=cum_se,
        cum_strategy=live_label,
    )


_MONTHS_PER_YEAR = 12

# ---- PSI（prereg C 节：分箱分布比较；>0.25 越阈严格不等）----


def psi_exceeds(value: float) -> bool:
    """PSI 越阈谓词：严格 >0.25（恰阈不触发，票 01 严格不等先例）。"""
    return value > PSI_THRESHOLD


def _half_sample_proportion(count: int, n: int) -> float:
    """桶比例：空桶以 1/(2n) 半样本代理（prereg C 口径），否则 count/n。"""
    if count == 0:
        return 1.0 / (2 * n)
    return count / n


def psi(
    reference: Sequence[float], current: Sequence[float], *, bins: int = PSI_BINS
) -> float:
    """
    连续分布 PSI：参考样本十分位等频桶，两样本同桶计数比例对比。

    桶边界=参考样本 ``bins`` 分位（statistics.quantiles inclusive）；桶
    半开 [e_i, e_{i+1})，末桶闭端且首/末桶外无界（<e_1 归首桶、≥e_{k-1}
    归末桶）。空桶比例 1/(2n)（各自样本量）代理；空样本 fail-loud
    （ValueError——调用方判 insufficient，不伪造分布）。
    """
    if not reference or not current:
        raise ValueError("PSI 空样本（参考/当前窗各需非空样本）")
    edges = quantiles(reference, n=bins, method="inclusive")
    n_ref, n_cur = len(reference), len(current)

    def bucketize(values: Sequence[float]) -> list[int]:
        counts = [0] * bins
        for value in values:
            index = bisect.bisect_right(edges, value)
            counts[min(index, bins - 1)] += 1
        return counts

    total = 0.0
    for ref_count, cur_count in zip(
        bucketize(reference), bucketize(current), strict=True
    ):
        p_ref = _half_sample_proportion(ref_count, n_ref)
        p_cur = _half_sample_proportion(cur_count, n_cur)
        total += (p_cur - p_ref) * math.log(p_cur / p_ref)
    return total


def psi_categorical(reference: Mapping[str, int], current: Mapping[str, int]) -> float:
    """类别分布 PSI：类别=两计数面并集；空类 1/(2n) 半样本代理。"""
    total_ref = sum(reference.values())
    total_cur = sum(current.values())
    if total_ref == 0 or total_cur == 0:
        raise ValueError("类别 PSI 空样本（参考/当前窗各需非空计数）")
    total = 0.0
    for category in sorted(set(reference) | set(current)):
        p_ref = _half_sample_proportion(reference.get(category, 0), total_ref)
        p_cur = _half_sample_proportion(current.get(category, 0), total_cur)
        total += (p_cur - p_ref) * math.log(p_cur / p_ref)
    return total


# ---- 阈值历史基线核对报告缝（prereg B.1；回放全量跑=消费票）----


@dataclass(frozen=True)
class ReplayWindowReading:
    """回放窗读数一行（十年回放滚动 6 月窗；消费票喂，本票只落核对缝）。"""

    window_end: str
    n: int
    mean: float
    se: float


def clv_threshold_baseline(
    readings: Sequence[ReplayWindowReading],
) -> dict[str, float | int]:
    """
    3% 阈现实性核对报告（人裁 7② 输入面；fixture 可复算）。

    消费票把十年回放的滚动 6 月窗读数喂进来：报告窗均值分布对阈值的
    位置与「若按主钟口径逐窗判读会触发多少」——赢面系统的回放窗若大
    比例触发，即阈失真（校准结论=人裁，报告只出数）。n<50 的窗不进
    判读面（evaluated 如实分列，不冒充）。

    票 09/E-36 修订注：回放窗无累计流读数，逐窗判读走单流回退口径
    （窗统计套 CS 界，``clv_clock_fired_from_stats``）。
    """
    evaluated = [r for r in readings if r.n >= CLV_CLOCK_MIN_N]
    means = sorted(r.mean for r in evaluated)
    n_evaluated = len(evaluated)
    below = sum(1 for r in evaluated if r.mean < CLV_CLOCK_THRESHOLD)
    fired = sum(1 for r in evaluated if clv_clock_fired_from_stats(r.n, r.mean, r.se))
    return {
        "n_windows": len(readings),
        "evaluated": n_evaluated,
        "share_below_threshold": below / n_evaluated if n_evaluated else 0.0,
        "share_fired": fired / n_evaluated if n_evaluated else 0.0,
        "median_mean": median(means) if means else 0.0,
        "min_mean": means[0] if means else 0.0,
        "max_mean": means[-1] if means else 0.0,
    }


# ---- 四信号重扫唤醒（prereg C 节：信号面 + 接线状态）----


@dataclass(frozen=True)
class RescanSignalFace:
    """
    一个重扫唤醒信号面的读数（fired=唤醒告警；unwired=留缝不伪造绿）。

    信号④另有 ``stale``（轻扫定拍 >1 季失约）——读面专用词，不进
    rescan_signal_events 账（v55 CHECK 词表，落账侧映射 insufficient）。
    """

    name: str
    status: str  # "ok" | "fired" | "insufficient" | "unwired" | "stale"
    detail: str


def _next_quarter_start(now: datetime) -> str:
    """下次季度首月首日（信号④定拍锚：1/4/7/10 月 1 日，UTC）。"""
    year, quarter_month = now.year, ((now.month - 1) // 3 + 1) * 3 + 1
    if quarter_month > _MONTHS_PER_YEAR:
        year, quarter_month = year + 1, 1
    return datetime(year, quarter_month, 1, tzinfo=UTC).date().isoformat()


def rescan_signals(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> list[RescanSignalFace]:
    """
    四信号重扫唤醒读数（prereg C 节；收缩态下恢复探索的唯一口子）。

    信号触发只告警不自动恢复（晨检黄面+月读记档；恢复走人 CLI 相邻
    步进）。四信号全数接线（U11 票 13 后）：① 赔率结构=H8 周读载体
    （h8-drift-weekly，读 ``edge_observations`` scanner='h8' 最新行）；
    ② JC 规则抽水=jc-overround 周读（lottery-ann-weekly 同拍，公告爬拍
    腿晨检项可见）；③ 联赛分布=fixtures 面类别 PSI（当前 30 日 vs 前
    90 日）+ league-mix 周读（JC∩Scope 13 周窗 vs corpus 基期）；④
    季度轻扫=quarterly-sweep deployment（cron 1/4/7/10 月 1 日，跑拍即
    本面落 ``rescan_signal_events``）。载体已建未首跑=unwired（不伪造
    绿）。第五面 l3l4_timer=B.3 到期读数（票 04 接线）：状态词表独立于
    四信号（not_applicable|timing|due_*，永不为 fired——B.3 建议的是
    再收缩，不是唤醒重扫）。
    """
    resolved = now or datetime.now(UTC)
    iso = resolved.isoformat(timespec="seconds")
    current_start = (resolved - timedelta(days=SIGNAL_CURRENT_WINDOW_DAYS)).isoformat(
        timespec="seconds"
    )
    reference_start = (
        resolved
        - timedelta(days=SIGNAL_CURRENT_WINDOW_DAYS + SIGNAL_REFERENCE_WINDOW_DAYS)
    ).isoformat(timespec="seconds")
    current = fx_store.fixture_counts_by_competition(
        conn, kickoff_from_iso=current_start, kickoff_to_iso=iso
    )
    reference = fx_store.fixture_counts_by_competition(
        conn, kickoff_from_iso=reference_start, kickoff_to_iso=current_start
    )
    if not current or not reference:
        league = RescanSignalFace(
            name="league_mix", status="insufficient", detail="窗内无场次样本"
        )
    else:
        value = psi_categorical(reference, current)
        top = max(current, key=lambda name: current[name])
        league = RescanSignalFace(
            name="league_mix",
            status="fired" if psi_exceeds(value) else "ok",
            detail=f"PSI={value:.4f}（当前窗 {sum(current.values())} 场"
            + f" · 最重 {top} {current[top]} 场；阈 0.25 严格 >）",
        )
    odds = _odds_psi_face(conn)
    jc_rules = _jc_rules_face(conn)
    timer = l3l4_timer_reading(conn, now=resolved)
    return [
        odds,
        jc_rules,
        league,
        _quarterly_sweep_face(conn, resolved),
        # prereg B.3 计时面（票 04 接线）：L2+ 满 183 日且四信号零触发→
        # 建议再降一级；触发史账=rescan_signal_events（v55，月读写口）。
        RescanSignalFace(
            name="l3l4_timer",
            status=timer.status,
            detail=timer.detail,
        ),
    ]


def _odds_psi_face(conn: sqlite3.Connection) -> RescanSignalFace:
    """信号①面：H8 周读载体最新行的触发读数（未首跑=unwired 不伪造绿）。"""
    face = h8_drift.latest_h8_face(conn)
    if face is None:
        return RescanSignalFace(
            name="odds_psi",
            status="unwired",
            detail="载体已建（h8-drift-weekly 周读）未首跑——H8 三读数即"
            + "赔率结构监测腿（census §d：信号①已建）",
        )
    payload = face["payload"]
    if payload.get("triggered"):
        crossed = h8_drift.crossed_keys(payload)
        scope = f"（越门 {','.join(crossed)}）" if crossed else ""
        return RescanSignalFace(
            name="odds_psi",
            status="fired",
            detail=f"H8 漂移事件{scope} @ {face['window_key']}"
            + "——触发 prereg-h8 §4 重扫协议（人裁执行）",
        )
    readings = payload.get("readings", {})
    summary = ",".join(
        f"{name.split('_', 1)[0]}={item.get('status')!s}"
        for name, item in readings.items()
    )
    return RescanSignalFace(
        name="odds_psi",
        status="ok",
        detail=f"H8 周读 {face['window_key']}（{summary}）未触发",
    )


def _jc_rules_face(conn: sqlite3.Connection) -> RescanSignalFace:
    """信号②面：jc-overround 周读最新行（公告爬拍腿=晨检项 lottery_gov 可见）。"""
    face = jc_overround.latest_overround_face(conn)
    if face is None:
        return RescanSignalFace(
            name="jc_rules",
            status="unwired",
            detail="载体已建（lottery-ann-weekly：jc-overround 周读"
            + "+lottery.gov.cn 公告爬拍）未首跑",
        )
    payload = face["payload"]
    status = str(payload.get("status"))
    plays = payload.get("plays", {})
    crossed = [play for play, item in plays.items() if item.get("crossed")]
    if status == jc_overround.STATUS_DRIFT:
        detail = (
            f"分玩法 overround 位移越门 {','.join(crossed)}"
            + f" @ {face['window_key']}——规则/抽水变化唤醒读数（人裁定夺）"
        )
        return RescanSignalFace(name="jc_rules", status="fired", detail=detail)
    detail = (
        f"overround 周读 {face['window_key']}（{status}）未越门；"
        + "公告面=lottery.gov.cn 列表页周拍（晨检项 lottery_gov_beats 可见）"
    )
    return RescanSignalFace(name="jc_rules", status=status, detail=detail)


def _quarterly_sweep_face(conn: sqlite3.Connection, now: datetime) -> RescanSignalFace:
    """
    信号④面：轻扫执行载体的运行证据（corr-F3——零证据不伪造绿）。

    状态由 ``rescan_signal_events`` 的季度 period（``{YYYY}Q{q}``）行派生：
    无行=unwired（载体已建未首跑，对齐①②面）；有行但 >1 季龄=stale
    （定拍失约黄，人查 deployment）；新鲜（≤1 季）=ok。月读落的
    ``yyyy-mm`` period 行不算运行证据（只有季度定拍本身证明载体在跑）。
    """
    row = conn.execute(
        """
        SELECT period, evaluated_at FROM rescan_signal_events
        WHERE signal = 'quarterly_sweep' AND period LIKE '%Q%'
        ORDER BY period DESC LIMIT 1
        """
    ).fetchone()
    next_due = _next_quarter_start(now)
    if row is None:
        return RescanSignalFace(
            name="quarterly_sweep",
            status="unwired",
            detail="载体已建（quarterly-sweep deployment，季度定拍）未首跑"
            + f"——下次轻扫 {next_due}；记账面=rescan_signal_events"
            + "（季度 period={YYYY}Q{q}，U11 票 13）",
        )
    period = str(row["period"])
    year, quarter = int(period[:4]), int(period[-1])
    age = (now.year - year) * 4 + (((now.month - 1) // 3 + 1) - quarter)
    if age > 1:
        return RescanSignalFace(
            name="quarterly_sweep",
            status="stale",
            detail=f"最近轻扫 {period}（{row['evaluated_at']}）距今 {age} 季"
            + "（>1 季=定拍失约）——人查 quarterly-sweep deployment"
            + f"；下次轻扫 {next_due}",
        )
    return RescanSignalFace(
        name="quarterly_sweep",
        status="ok",
        detail=f"最近轻扫 {period}（{row['evaluated_at']}）；下次轻扫 {next_due}",
    )


# ---- B.3 探针全停计时（prereg 附录 B.3；票 04 缝回填） ----


@dataclass(frozen=True)
class L3L4TimerReading:
    """
    B.3 到期读数：锚=最新进入 L2 的 transitions ts（重升打断即重启计时）。

    只建议不执行（月读⑥节读数）；建议目标=相邻一级（L4=底，无更降）。
    """

    # status: not_applicable|timing|due_suggest_downgrade|due_triggers_present|due_floor
    status: str
    l2_entered_at: str | None
    days: int | None
    fired_count: int | None
    zero_triggers: bool | None
    suggest_to: ContractionLevel | None
    detail: str


def fired_rescan_since(conn: sqlite3.Connection, *, since_iso: str) -> int:
    """锚（ISO 闭端含）以来 fired 信号计数（B.3 触发史读口，v55 账）。"""
    return int(
        conn.execute(
            """
            SELECT COUNT(*) FROM rescan_signal_events
            WHERE status = 'fired' AND evaluated_at >= ?
            """,
            (since_iso,),
        ).fetchone()[0]
    )


def _probe_stop_anchor(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """
    探针全停段锚行：末段连续 ≥L2 的首行（=最新进入 L2）。

    前向扫一遍：见 <L2 行即清锚（重升期探针曾恢复，计时重启），见 ≥L2
    行且无锚即记锚——循环终了留存的即末段锚。当前级别 <L2 → None。
    """
    anchor: sqlite3.Row | None = None
    for row in conn.execute(
        "SELECT level, ts FROM contraction_transitions ORDER BY id"
    ).fetchall():
        rank = level_rank(ContractionLevel(str(row["level"])))
        if rank >= level_rank(ContractionLevel.L2):
            if anchor is None:
                anchor = row
        else:
            anchor = None
    return anchor


def l3l4_timer_reading(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> L3L4TimerReading:
    """
    B.3 读数：L2+ 满 183 日且四信号零触发→建议再降一级（人 CLI 执行）。

    窗起点=探针全停锚（唯一时钟——L2→L3→L4 不重启，L2→L1→L2 重启）；
    零触发=锚以来 rescan_signal_events 无 fired 行（v55 账，月读落值——
    账存在月读面之前的历史段如实按零计：无评估=无触发记录）。
    """
    resolved = now or datetime.now(UTC)
    anchor = _probe_stop_anchor(conn)
    if anchor is None:
        return L3L4TimerReading(
            status="not_applicable",
            l2_entered_at=None,
            days=None,
            fired_count=None,
            zero_triggers=None,
            suggest_to=None,
            detail="现级 <L2（探针未全停），B.3 计时不适用",
        )
    entered_at = str(anchor["ts"])
    try:
        days = (resolved - _parse_iso_utc(entered_at)).days
    except ValueError:
        # 坏锚串不炸读数面（_age_hours 同防御）：晨检消费本读数，账面
        # 完整性问题显式上抛会红掉整个晨检项——如实标坏锚，人修账。
        return L3L4TimerReading(
            status="bad_anchor",
            l2_entered_at=entered_at,
            days=None,
            fired_count=None,
            zero_triggers=None,
            suggest_to=None,
            detail=f"锚 ts 非法 ISO 串 {entered_at!r}（contraction_transitions "
            + "账面完整性问题，人核查修复）",
        )
    fired = fired_rescan_since(conn, since_iso=entered_at)
    zero = fired == 0
    current = current_level(conn)
    due = days >= B3_WINDOW_DAYS
    if due and zero and current is ContractionLevel.L4:
        status, suggest = "due_floor", None
    elif due and zero:
        status = "due_suggest_downgrade"
        suggest = _LEVEL_LADDER[level_rank(current) + 1]
    elif due:
        status, suggest = "due_triggers_present", None
    else:
        status, suggest = "timing", None
    detail = (
        f"探针全停自 {entered_at}（{days} 日 / 窗 {B3_WINDOW_DAYS} 日）；"
        + f"锚后 fired 信号 {fired} 次"
        + (
            f"；建议再降一级 → {suggest.value}（人 CLI contraction-set）"
            if suggest is not None
            else "；无降级建议"
            if due
            else f"；窗未满（余 {B3_WINDOW_DAYS - days} 日）"
        )
    )
    return L3L4TimerReading(
        status=status,
        l2_entered_at=entered_at,
        days=days,
        fired_count=fired,
        zero_triggers=zero,
        suggest_to=suggest,
        detail=detail,
    )


def record_rescan_signals(
    conn: sqlite3.Connection, *, period: str, now: datetime | None = None
) -> list[RescanSignalFace]:
    """
    四信号评估落账（v55；月读+季度轻扫两写口——晨检只读红线）。

    月读跑时点评估一次并落账（period=yyyy-mm）；季度轻扫（quarterly-sweep
    deployment，1/4/7/10 月 1 日）同口落账（period={YYYY}Q{q}，U11 票 13）。
    UNIQUE(signal, period) 吸收同月/同季重跑（账面=每期首读留痕，报告拍次
    递增不影响账）。B.3 timer 是读数不落账；返回=四信号面 + 落账后重算的
    B.3 timer 面（本期 fired 已计入触发史）。
    """
    resolved = now or datetime.now(UTC)
    faces = rescan_signals(conn, now=resolved)
    evaluated_at = resolved.isoformat(timespec="seconds")
    with atomic(conn):
        for face in faces:
            if face.name == "l3l4_timer":
                continue
            # v55 账面词表（CHECK）无 stale（信号④缺档读数，corr-F3）：账面
            # 记 insufficient，detail 原文带「>1 季」注记；读面见真词
            status = "insufficient" if face.status == "stale" else face.status
            conn.execute(
                """
                INSERT OR IGNORE INTO rescan_signal_events
                    (signal, period, status, detail, evaluated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (face.name, period, status, face.detail, evaluated_at),
            )
    timer = l3l4_timer_reading(conn, now=resolved)
    signal_faces = [face for face in faces if face.name != "l3l4_timer"]
    return [
        *signal_faces,
        RescanSignalFace(name="l3l4_timer", status=timer.status, detail=timer.detail),
    ]


# ---- 探索钟（2026-11-11 人裁：轮次止损窗 / 锚点 / EM 全阴 + 零幸存者）----


def ensure_exploration_anchor(
    conn: sqlite3.Connection, anchor_date: str, *, actor: str
) -> str:
    """
    探索钟锚点一次性钉值（票 03 周批首跑写口）：无锚=写入，有锚=返回既有。

    append-only（v54 账行 UPDATE/DELETE 库层拒绝）且一次性：幂等重跑
    （同值）与后续周拍（异值）都不覆盖——锚=轮 0 标记（新回路首跑日），
    只有第一次真跑算数。周批 flow 每次非暂停拍前调用（幂等可常调）；
    返回生效锚（ISO 日期串）供留痕。
    """
    with atomic(conn):
        row = conn.execute(
            "SELECT anchor_date FROM exploration_clock_anchor WHERE id = 1"
        ).fetchone()
        if row is not None:
            return str(row["anchor_date"])
        conn.execute(
            """
            INSERT INTO exploration_clock_anchor (id, anchor_date, actor, ts)
            VALUES (1, ?, ?, ?)
            """,
            (anchor_date, actor, utc_now_iso()),
        )
    return anchor_date


def _effective_anchor(conn: sqlite3.Connection) -> str | None:
    """生效锚点：DB 账行优先，缺席回退 prereg 常量（票 08 行为兜底）。"""
    row = conn.execute(
        "SELECT anchor_date FROM exploration_clock_anchor WHERE id = 1"
    ).fetchone()
    if row is not None:
        return str(row["anchor_date"])
    return EXPLORATION_CLOCK_ANCHOR


#: 轮次计数 face 行（weekly_agent_state；write_watermark 同款 upsert 面，
#: 属主=evaluation 域，锚账写口在 contraction 的先例同源）
_ROUND_FACE = "round_counter"


def _load_round_stats(conn: sqlite3.Connection) -> dict[str, object]:
    """round_counter face 行 stats（行缺席/坏 JSON/非 dict=空 dict，不炸读数面）。"""
    row = conn.execute(
        "SELECT stats FROM weekly_agent_state WHERE face = ?", (_ROUND_FACE,)
    ).fetchone()
    if row is None:
        return {}
    try:
        loaded: object = json.loads(str(row["stats"]))
    except ValueError:
        return {}
    return cast("dict[str, object]", loaded) if isinstance(loaded, dict) else {}


def _rounds_value(stats: Mapping[str, object]) -> int:
    """轮次计数读值（坏 JSON 类型如实读作 0，不炸读数面）。"""
    raw = stats.get("rounds", 0)
    # bool 是 int 子类：{"rounds": true} 是坏账不是 1 轮
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def weekly_rounds(conn: sqlite3.Connection) -> int:
    """回路轮次读数（无 face 行=0；round_counter face 由周批非暂停拍记账）。"""
    return _rounds_value(_load_round_stats(conn))


def record_weekly_round(conn: sqlite3.Connection, *, run_date: str) -> int:
    """
    一个活跃周拍轮次记账（按日幂等：同日重跑不重复计轮）。

    轮=非暂停周拍（idle 心跳与 generated 都算——空转也是回路运行）；
    paused 拍不调本口（≥L2 周批已停，计轮无意义）。read-modify-write 在
    BEGIN IMMEDIATE 事务内闭环（transition_hypothesis F1 同构）。
    """
    with atomic(conn):
        stats = _load_round_stats(conn)
        rounds = _rounds_value(stats)
        if stats.get("last_round_date") != run_date:
            rounds += 1
        conn.execute(
            """
            INSERT INTO weekly_agent_state (face, updated_at, stats)
            VALUES (?, ?, ?)
            ON CONFLICT(face) DO UPDATE
                SET updated_at = excluded.updated_at, stats = excluded.stats
            """,
            (
                _ROUND_FACE,
                utc_now_iso(),
                json.dumps(
                    {"rounds": rounds, "last_round_date": run_date},
                    ensure_ascii=False,
                ),
            ),
        )
    return rounds


@dataclass(frozen=True)
class ExplorationClockReading:
    """探索钟一次读数（幸存者计数面；unanchored/insufficient 只报不判）。"""

    window_start: str | None
    window_end: str
    rounds: int
    new_findings: int
    survivors: int
    scanners_fresh: bool
    status: str  # "ok" | "unanchored" | "insufficient"
    clock: str = "exploration"

    @property
    def fired(self) -> bool:
        """触发建议 L2：满轮 ∧ 阵列新鲜 ∧ 锚后零越门发现 ∧ 零幸存者。"""
        return (
            self.status == "ok"
            and self.scanners_fresh
            and self.new_findings == 0
            and self.survivors == 0
        )


def _parse_iso_utc(stamp: str) -> datetime:
    """
    ISO 串解析；naive 串按 UTC 补 tzinfo（晨检 _age_hours 同防御）。

    aware−naive 相减抛 TypeError（correctness F1）——旧数据/手拍行的
    naive 时间戳不少见，统一按 UTC 读不炸读数面；坏串 ValueError 由
    调用方按语境定（新鲜度=不新鲜，常数=代码审 fail-loud）。
    """
    parsed = datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _age_hours(stamp: str | None, now: datetime) -> float | None:
    """
    ISO 串距 now 的小时数；空/坏串 None。

    未知不算新鲜（晨检 _age_hours 同语义）：坏留痕读作不新鲜→钟
    insufficient，不炸晨检；naive 串按 UTC 补（_parse_iso_utc）。
    """
    if stamp is None:
        return None
    try:
        parsed = _parse_iso_utc(stamp)
    except ValueError:
        return None
    return (now - parsed).total_seconds() / 3600.0


def _em_sweeps_fresh(conn: sqlite3.Connection, *, now: datetime) -> bool:
    """EM 日频阵列新鲜：s1/s2/s4 各自最新留痕 ≤26h（晨检项 17 同口径）。"""
    for scanner in _EM_DAILY_SCANNERS:
        age = _age_hours(edge_scan.latest_observation_at(conn, scanner), now)
        if age is None or age > EM_SWEEP_FRESH_HOURS:
            return False
    return True


def exploration_clock_reading(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> ExplorationClockReading:
    """
    探索钟读数：锚后越门发现计数 + 幸存者计数 + 回路轮次。

    2026-11-11 人裁（mining-loop 票 03 裁决一 A）：验证介质=历史回放
    （回路产出假设数据面历史可算即当天可验），钟=回路产出率止损——满
    ``EXPLORATION_WINDOW_ROUNDS`` 轮（周拍活跃日）且零幸存者→建议 L2，
    剩余价值=LLM 费用止损，非发现验证门。

    幸存者=promoted 发现（found_at 为凭）∪ supported 假设
    （status_changed_at 为凭），自锚（轮 0）起计。锚点未钉=unanchored；
    轮次未满=insufficient；阵列停摆=insufficient（缺数据的「全阴」不是
    全阴）——三者皆只报不判。
    """
    resolved = now or datetime.now(UTC)
    window_end = resolved.isoformat(timespec="seconds")
    fresh = _em_sweeps_fresh(conn, now=resolved)
    rounds = weekly_rounds(conn)
    anchor_raw = _effective_anchor(conn)
    if anchor_raw is None:
        return ExplorationClockReading(
            window_start=None,
            window_end=window_end,
            rounds=rounds,
            new_findings=0,
            survivors=0,
            scanners_fresh=fresh,
            status="unanchored",
        )
    anchor = _parse_iso_utc(anchor_raw)
    window_start = anchor.isoformat(timespec="seconds")
    if rounds < EXPLORATION_WINDOW_ROUNDS:
        return ExplorationClockReading(
            window_start=window_start,
            window_end=window_end,
            rounds=rounds,
            new_findings=0,
            survivors=0,
            scanners_fresh=fresh,
            status="insufficient",
        )
    new_findings = int(
        conn.execute(
            "SELECT COUNT(*) FROM edge_findings WHERE found_at >= ?",
            (window_start,),
        ).fetchone()[0]
    )
    promoted = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM edge_findings
            WHERE status = 'promoted' AND found_at >= ?
            """,
            (window_start,),
        ).fetchone()[0]
    )
    supported = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM hypothesis_registry
            WHERE status = 'supported' AND status_changed_at >= ?
            """,
            (window_start,),
        ).fetchone()[0]
    )
    status = "ok" if fresh else "insufficient"
    return ExplorationClockReading(
        window_start=window_start,
        window_end=window_end,
        rounds=rounds,
        new_findings=new_findings,
        survivors=promoted + supported,
        scanners_fresh=fresh,
        status=status,
    )


def record_clock_readings(
    conn: sqlite3.Connection, *, now: datetime | None = None
) -> tuple[CLVClockReading, ExplorationClockReading]:
    """
    双钟显式读并落账（人 CLI contraction-read/月读口；晨检只读不写）。

    每次显式读每钟追加一行（观测流水）：window_end=运行时刻秒精度，
    UNIQUE(clock, window_end) 的真实职责是同窗（同秒）双写防重——不同
    时刻的真实重跑各留一行（append 无害，账面=读数流水非幂等面，
    correctness F3 裁定口径）。value 语义随钟：
    clv_main=概率域均值（insufficient 无均值记 0.0，status 在 detail）；
    exploration=幸存者计数（n=窗内越门发现数）。
    """
    clv = clv_clock_reading(conn, now=now)
    exploration = exploration_clock_reading(conn, now=now)
    with atomic(conn):
        conn.execute(
            """
            INSERT OR IGNORE INTO contraction_clock_readings
                (clock, window_start, window_end, n, value, se, fired, detail, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clv.clock,
                clv.window_start,
                clv.window_end,
                clv.n,
                clv.mean if clv.mean is not None else 0.0,
                clv.se,
                int(clv.fired),
                json.dumps(
                    {
                        "status": clv.status,
                        "mean": clv.mean,
                        "se": clv.se,
                        # 票 09/E-36 修订：累计流统计入 detail（判定腿样本可复原；
                        # F3：现役版本限定——label 随行可审计；表列不动，扩展走
                        # detail JSON）
                        "cum_n": clv.cum_n,
                        "cum_mean": clv.cum_mean,
                        "cum_se": clv.cum_se,
                        "cum_strategy": clv.cum_strategy,
                    },
                    ensure_ascii=False,
                ),
                utc_now_iso(),
            ),
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO contraction_clock_readings
                (clock, window_start, window_end, n, value, se, fired, detail, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                exploration.clock,
                exploration.window_start or "",
                exploration.window_end,
                exploration.new_findings,
                float(exploration.survivors),
                None,
                int(exploration.fired),
                json.dumps(
                    {
                        "status": exploration.status,
                        "rounds": exploration.rounds,
                        "survivors": exploration.survivors,
                        "new_findings": exploration.new_findings,
                        "scanners_fresh": exploration.scanners_fresh,
                    },
                    ensure_ascii=False,
                ),
                utc_now_iso(),
            ),
        )
    return clv, exploration
