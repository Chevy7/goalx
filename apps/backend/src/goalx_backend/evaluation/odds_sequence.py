"""
E-56 赔率序列特征族：轨道形态学与市场条件化增量仪器核心件（fm 票 23）。

预注册=``docs/plans/feature-mining-20261115/research/20-odds-sequence-prereg-draft.md``
§1-§8（2026-11-15 冻结，四项全照推荐）。本模块=纯数值件（零 I/O）：
读侧装面/重扫由研究脚本 ``research/23-e56-replay/run_e56_replay.py`` 负责
（Seam 3 先例：重件在 docs/plans 研究目录，承重数值件入包过 lint/type/
金值单测）。仪器=E-40 通用仪器（市场条件化增量检验，复用授权同 19 §2）：
加块（线性 log-odds 扰动+强收缩 τ）后逐场 log-loss 配对差，单侧改善主判
（恶化方向照样报告不作存活判据）；主读数=配对 log-loss 差（单侧 t 主判
+DM(1)+RPS 共报；ttg 8 类臂=多类 log-loss+DM 共报）。

轨道构造（09 §1 候选 A 同构，④ 消费连续形态）：

- 逐书 ``odds_change_event`` → 阶梯函数 → 事件时点跨书中位轨道（AH/OU
  11 书线阶轨道〔主让为正，srct_odds 线值归一契约〕；1x2 top-8 每书
  简单归一概率→per 结果中位轨道）；
- 窗界锚=边界时刻前最后观测（含等于，09 §1 PIT 资格线）；三窗
  早 (T−10d, T−72h] / 中 (T−72h, T−24h] / 晚 (T−24h, 收盘]；
- 二代形态块（§1.1）：多锚斜率向量（锚点集 {T−10d, T−72h, T−24h,
  收盘} 相邻段斜率）/窗内波动率（窗内轨道总变差 Σ|Δ|）/窗内转折计数
  （窗内相邻段斜率变号次数）/时点密度质心（事件时刻加权质心+四分位距）。

实现层约定（预注册未显式钉死处，逐条备案；执行脚本头注同步）：

1. 中位数=``statistics.median``（偶数本书时取两中值均值——AH/OU 线轨道
   可现 0.125 半阶点，#31 恒等式内检按 0.125 网格口径计违例，不剪轨道）。
2. 窗内序列=「窗界锚（边界时刻前最后观测）为入窗值 + 窗内全部轨道点」，
   TV/转折沿该序列计算（入窗首段变动计入本窗——与「净方向=窗内首末」
   的 ⑥ 语义同界）。
3. 斜率分母=锚点边界时刻差（10d/72h/24h 段宽固定）；早锚缺席 → 首段
   斜率=None（标准化后 0=贡献置零，§4 供给门槛「缺早窗降级并留痕」）。
4. 二值结算（AH/OU）：结果侧=水位隐含概率侧（主队侧/大于侧），平局
   （margin−line=0 / total−line=0）=push 行剔除留痕（结算本体论选择，
   非 p 筛选）。srct 线值主让为正 ⇒ AH 主队覆盖 ⟺ hg−ag−line>0；
   OU home_water=大于侧（真树收盘校准实证：均值 0.5010 vs 实际
   0.4956）。
5. 拟合器=惩罚 MLE（Gaussian 先验 MAP，L-BFGS+解析梯度）：多类
   softmax(log q + g(z))、Σβ_k=0 约束参数化（K−1 自由参数/特征）；
   二值 logistic(logit q + βz)。τ 网格 {0.05, 0.10, 0.20}，开发窗
   28 日 expanding 前瞻 CV 逐场合并 mean log-loss 最小者（并列取更小
   τ——E-40 头注 §3 同款备案）。
"""

# scipy 类型存根不完整，以下规则的第三方 unknown 在本文件放宽（metrics 同款）。
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

import numpy as np
from scipy.optimize import minimize
from scipy.stats import norm as norm_dist
from scipy.stats import t as t_dist

#: 锚点/窗界偏移（毫秒；负=开球前）——09 §1 时点窗同款切点
TEN_DAY_MS = 10 * 86_400_000
SEVENTY_TWO_H_MS = 3 * 86_400_000
TWENTY_FOUR_H_MS = 86_400_000
ANCHOR_BOUNDARIES_MS: tuple[int, ...] = (
    -TEN_DAY_MS,
    -SEVENTY_TWO_H_MS,
    -TWENTY_FOUR_H_MS,
    0,
)
#: 三窗（早/中/晚）界（相对 kickoff 的半开区间 (start, end]）
WINDOWS_MS: tuple[tuple[int, int], ...] = (
    (-TEN_DAY_MS, -SEVENTY_TWO_H_MS),
    (-SEVENTY_TWO_H_MS, -TWENTY_FOUR_H_MS),
    (-TWENTY_FOUR_H_MS, 0),
)

#: E-40 仪器常量（τ 网格/28 日折宽/MDE80 倍数——prereg §1.3/§5 同值）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)
REFIT_STEP_DAYS = 28
MDE80_K = 2.802

#: AH/OU 线阶（0.25 阶梯；#31 恒等式内检步长）
LINE_STEP = 0.25
#: TV/转折最少两点、密度 IQR 最少四点、push 判定容差（浮点线差）
_MIN_SEGMENT_POINTS = 2
_MIN_DENSITY_IQR_POINTS = 4
_PUSH_TOL = 1e-9


# --------------------------------------------------------------- 去水与轨道


def devig2_hk(home_water: float, away_water: float) -> tuple[float, float]:
    """
    双端 HK 水位 → 简单归一隐含概率（p=1/(1+w)；E-53 devig_binary 同式）。

    水位=每 1 单位桩净赢 ⇒ 十进赔率 1+w。
    **朝向更正（2026-11-15，票 33 correctness F1）**：原实现 ``w/(1+w)``
    为补集侧（输方侧）——低水位（热门）被赋低概率，E-56 面 q_side 整体
    反转（corr(q_side, outcome)<0 由票 33 载体面真数据暴露）。修正后
    金值随 test_devig2_hk_golden 更正，语料级朝向回归测试钉死
    （test_ah_water_orientation.py——反转必红）。
    srct AH/OU 水位=HK 口径（真树样本 0.7–1.05；1/o 去水不适用）。
    非法值（≤0/非有限）由调用方过滤——本函数只做算术。
    """
    ph = 1.0 / (1.0 + home_water)
    pa = 1.0 / (1.0 + away_water)
    total = ph + pa
    return ph / total, pa / total


def devig3(h: float, d: float, a: float) -> tuple[float, float, float]:
    """三向小数赔率 → 简单归一（1/o 归一——E-27 人裁主锚纪律）。"""
    ih, ida, ia = 1.0 / h, 1.0 / d, 1.0 / a
    total = ih + ida + ia
    return ih / total, ida / total, ia / total


def shin_probs(odds: Sequence[float]) -> tuple[float, ...]:
    """
    K 向 Shin 去水（敏感性臂锚——§1 去水协议「简单归一主锚+Shin 臂」）。

    E-40 锚臂同式（edge-audit-20261109/run_route_a 三向）推广到 K 向：
    p_i(z)=(sqrt(z²+4(1−z)·r_i²/S)−z)/(2(1−z))，r_i=1/o_i、S=Σr；二分 z
    至 Σp=1。无水分（S≤1+1e-12）退化为简单归一。只报不判（臂不进门）。
    """
    raw = [1.0 / float(o) for o in odds]
    total = math.fsum(raw)
    if total <= 1.0 + 1e-12:
        return tuple(r / total for r in raw)

    def probs_at(z: float) -> list[float]:
        return [
            (math.sqrt(z * z + 4.0 * (1.0 - z) * r * r / total) - z) / (2.0 * (1.0 - z))
            for r in raw
        ]

    lo, hi = 0.0, 0.9999
    if math.fsum(probs_at(hi)) > 1.0:
        z = hi
    else:
        for _ in range(200):
            mid = (lo + hi) / 2
            if math.fsum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        z = (lo + hi) / 2
    probs = probs_at(z)
    s = math.fsum(probs)
    return tuple(p / s for p in probs)


def build_median_track(
    events: Sequence[tuple[int, str, float]],
) -> list[tuple[int, float]]:
    """
    逐书阶梯函数 → 事件时点跨书中位轨道（⑥ 09 §1 同构构造）。

    ``events``=(published_ms, book_id, value) 任意序；输出=每个出现过的
    事件时点上的 (t, 跨书中位值) 升序——时点 t 的中位=各书「t 前最后值」
    （含等于）的中位数（同刻多书变动先合后算）。书商进出=中位子集变化
    （台阶伪影护栏归 ⑥ 事件判读；④ 连续形态如实消费，备案）。
    """
    latest: dict[str, float] = {}
    points: list[tuple[int, float]] = []
    for t, book, value in sorted(events, key=lambda e: (e[0], e[1])):
        latest[book] = value
        points.append((t, statistics.median(latest.values())))
    return points


def anchor_value(points: Sequence[tuple[int, float]], boundary_ms: int) -> float | None:
    """轨道锚=边界时刻前最后观测（含等于）；空轨道/全晚 → None。"""
    value: float | None = None
    for t, v in points:
        if t <= boundary_ms:
            value = v
        else:
            break
    return value


def window_series(
    points: Sequence[tuple[int, float]], start_ms: int, end_ms: int
) -> list[float]:
    """
    窗内序列=入窗锚（start 前最后观测）+ (start, end] 内轨道值（升序）。

    入窗锚缺席（轨道全晚于 start）→ 序列=窗内点自身（首段变动不可见，
    诚实降级；anchor_value 主判口径另计）。end 后的点不入。
    """
    entry = anchor_value(points, start_ms)
    in_window = [v for t, v in points if start_ms < t <= end_ms]
    return ([entry] if entry is not None else []) + in_window


def total_variation(series: Sequence[float]) -> float:
    """序列总变差 Σ|Δ|（路径长度）。"""
    if len(series) < _MIN_SEGMENT_POINTS:
        return 0.0
    return float(sum(abs(b - a) for a, b in pairwise(series)))


def turn_count(series: Sequence[float]) -> int:
    """相邻段斜率变号次数（零段跳过——非零相邻段构成段序列）。"""
    signs: list[float] = []
    for a, b in pairwise(series):
        delta = b - a
        if delta != 0.0:
            signs.append(math.copysign(1.0, delta))
    return sum(1 for s, t in pairwise(signs) if s != t)


def slopes_from_anchors(
    points: Sequence[tuple[int, float]], kickoff_ms: int
) -> tuple[float | None, float | None, float | None]:
    """
    多锚斜率向量：{T−10d, T−72h, T−24h, 收盘} 相邻段斜率（值/日）。

    段宽固定（7d/2d/1d）；任一锚缺席 → 对应斜率 None（标准化后 0，
    §4 供给门槛降级留痕）。
    """
    values = [anchor_value(points, kickoff_ms + off) for off in ANCHOR_BOUNDARIES_MS]
    spans_days = (7.0, 2.0, 1.0)
    out: list[float | None] = []
    for (v0, v1), days in zip(pairwise(values), spans_days, strict=False):
        if v0 is None or v1 is None:
            out.append(None)
        else:
            out.append((v1 - v0) / days)
    return out[0], out[1], out[2]


def density_features(
    offsets_days: Sequence[float],
) -> tuple[float | None, float | None]:
    """
    时点密度形态：事件时刻（kickoff 相对，日）加权质心+四分位距。

    等权（每事件一票——§1.1「连续时点形态」，与 E-03 分段计数列的差集）；
    n<4 → IQR=None（分位数不稳定，质心仍报）。
    """
    if not offsets_days:
        return None, None
    arr = sorted(offsets_days)
    centroid = sum(arr) / len(arr)
    if len(arr) < _MIN_DENSITY_IQR_POINTS:
        return centroid, None
    q25 = arr[int(0.25 * (len(arr) - 1))]
    q75 = arr[int(0.75 * (len(arr) - 1))]
    return centroid, q75 - q25


# --------------------------------------------------------------- 结算


def outcome_1x2(home_goals: int, away_goals: int) -> int:
    """1x2 结果（0=主胜 1=平 2=客胜）。"""
    if home_goals > away_goals:
        return 0
    return 1 if home_goals == away_goals else 2


def settle_binary(margin: int, line: float) -> int | None:
    """
    二值结算（AH 主队侧/OU 大于侧共用）：margin−line>0 → 1、<0 → 0。

    =0 → None（push 行剔除留痕——结算本体论选择，非 p 筛选；AH 口径
    margin=hg−ag（srct 线主让为正）、OU margin=hg+ag）。
    """
    diff = margin - line
    if diff > _PUSH_TOL:
        return 1
    if diff < -_PUSH_TOL:
        return 0
    return None


def outcome_hhad(home_goals: int, away_goals: int, line: float) -> int:
    """JC hhad 让球三向：调整后比分（JC 线主让为负）→ 三向。"""
    return outcome_1x2(home_goals - away_goals + int(line), 0)


def ttg_band(home_goals: int, away_goals: int) -> int:
    """JC ttg 8 档总进球带：min(hg+ag, 7)（档 7=7+）。"""
    return min(home_goals + away_goals, 7)


# --------------------------------------------------------------- 拟合器


@dataclass(frozen=True)
class Standardizer:
    """z 标准化（开发窗均值/sd 冻结；缺失→0=贡献置零，E-40 §1.3 同款）。"""

    mean: dict[str, float]
    sd: dict[str, float]

    @classmethod
    def fit(
        cls,
        rows: Sequence[Mapping[str, float | None]],
        features: tuple[str, ...],
    ) -> Standardizer:
        """行集 → 冻结统计量（方差退化特征 (0,1) 恒等标准化）。"""
        stats_: dict[str, tuple[float, float]] = {}
        for name in features:
            vals = np.array(
                [v for row in rows if (v := row.get(name)) is not None],
                dtype=float,
            )
            if vals.size < _MIN_SEGMENT_POINTS or float(vals.std()) <= 0.0:
                stats_[name] = (0.0, 1.0)
            else:
                stats_[name] = (float(vals.mean()), float(vals.std()))
        return cls(
            mean={k: v[0] for k, v in stats_.items()},
            sd={k: v[1] for k, v in stats_.items()},
        )

    def row_vector(
        self, row: Mapping[str, float | None], features: tuple[str, ...]
    ) -> np.ndarray:
        """一行 → 标准化 z 向量（缺失→0）。"""
        return np.array(
            [
                (
                    (v - self.mean[name]) / self.sd[name]
                    if (v := row.get(name)) is not None
                    else 0.0
                )
                for name in features
            ]
        )


def design_matrix(
    rows: Sequence[Mapping[str, float | None]],
    std: Standardizer,
    features: tuple[str, ...],
) -> np.ndarray:
    """行集 → 标准化设计矩阵 (n, F)。"""
    return np.array([std.row_vector(row, features) for row in rows])


def _softmax_g(z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """g_k(z)=Σ_f β_{f,k}·z_f（Σ_k β=0 参数化：末类=自由类负和）。"""
    n, _f = z.shape
    k_free = theta.shape[1]
    g = np.zeros((n, k_free + 1))
    g[:, :k_free] = z @ theta
    g[:, k_free] = -g[:, :k_free].sum(axis=1)
    return g


def probs_softmax(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂ = softmax(log q + g(z))（q (n,K) 严格正、行和=1）。"""
    s = np.log(q) + _softmax_g(z, theta)
    s -= s.max(axis=1, keepdims=True)
    p = np.exp(s)
    return p / p.sum(axis=1, keepdims=True)


def fit_map_softmax(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[np.ndarray, bool]:
    """
    多类 MAP（NLL + Σ_f Σ_k β_{f,k}²/(2τ²)；Σβ=0 链式并入；L-BFGS）。

    θ 形状 (F, K−1)；β_{f,K}=−Σ_{k<K} β_{f,k}。梯度：
    dNLL/dβ_{f,j} = Σ_n z_{n,f}(resid_{n,j} − resid_{n,K})；
    dPrior/dβ_{f,j} = (β_{f,j} − β_{f,K})/τ²。
    """
    n, f = z.shape
    n_rows, k = q.shape
    if n_rows != n:
        raise ValueError("q/z 行数不齐")
    k_free = k - 1
    theta0 = np.zeros(f * k_free)
    idx = np.arange(n)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        beta = theta.reshape(f, k_free)
        p = probs_softmax(q, z, beta)
        eps = 1e-12
        nll = float(-np.log(np.clip(p[idx, y], eps, None)).sum())
        beta_full = np.concatenate([beta, -beta.sum(axis=1, keepdims=True)], axis=1)
        prior = float((beta_full**2).sum()) / (2.0 * tau**2)
        indicator = np.zeros((n, k))
        indicator[idx, y] = 1.0
        resid = p - indicator
        grad = np.empty((f, k_free))
        for j in range(k_free):
            grad[:, j] = z.T @ (resid[:, j] - resid[:, k - 1])
        grad += (beta_full[:, :k_free] - beta_full[:, [k - 1]]) / tau**2
        return nll + prior, grad.ravel()

    result = minimize(
        objective, theta0, jac=True, method="L-BFGS-B", options={"maxiter": 200}
    )
    return result.x, bool(result.success)


def probs_binary(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂ = sigmoid(logit(q) + zβ)（二值臂；q∈(0,1)）。"""
    logit = np.log(q / (1.0 - q)) + z @ theta
    return 1.0 / (1.0 + np.exp(-logit))


def fit_map_binary(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[np.ndarray, bool]:
    """二值 logistic MAP（NLL + Σβ²/(2τ²)；L-BFGS+解析梯度）。"""
    n, f = z.shape
    if q.shape[0] != n:
        raise ValueError("q/z 行数不齐")

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = probs_binary(q, z, theta)
        eps = 1e-12
        nll = float(-np.log(np.clip(np.where(y == 1, p, 1.0 - p), eps, None)).sum())
        prior = float((theta**2).sum()) / (2.0 * tau**2)
        grad = z.T @ (p - y) + theta / tau**2
        return nll + prior, grad

    result = minimize(
        objective, np.zeros(f), jac=True, method="L-BFGS-B", options={"maxiter": 200}
    )
    return result.x, bool(result.success)


# --------------------------------------------------------------- 折表与读数


def monthly_cut_points(
    start_ms: int, end_ms: int, step_days: int = REFIT_STEP_DAYS
) -> list[int]:
    """28 日网格折点（[start, end] 内整步推进）。"""
    step = step_days * 86_400_000
    return list(range(start_ms, end_ms + 1, step))


@dataclass(frozen=True)
class PairedReading:
    """主读数统计（d=prev−new，正=改善；单侧 t 主判+DM(1) 共报）。"""

    n: int
    mean: float | None
    se: float | None
    t_stat: float | None
    p_t: float
    dm: float | None
    p_dm: float
    mde80: float | None
    note: str | None


def paired_reading(prev: np.ndarray, new: np.ndarray) -> PairedReading:
    """配对读数（E-40 run_route_a.paired_reading 同式；n<2 或 SE=0 → p=1.0）。"""
    d = prev - new
    n = int(d.size)
    if n < _MIN_SEGMENT_POINTS:
        return PairedReading(
            n=n,
            mean=float(d.mean()) if n else None,
            se=None,
            t_stat=None,
            p_t=1.0,
            dm=None,
            p_dm=1.0,
            mde80=None,
            note="n<2——p=1.0 入族（E-32 修订 C）",
        )
    mean = float(d.mean())
    se = float(np.std(d, ddof=1) / math.sqrt(n))
    if se == 0.0:
        return PairedReading(
            n=n,
            mean=mean,
            se=se,
            t_stat=None,
            p_t=1.0,
            dm=None,
            p_dm=1.0,
            mde80=MDE80_K * se,
            note="SE=0（d 恒同）——p=1.0 入族（E-32 修订 C）",
        )
    t_stat = mean / se
    p_t = float(1.0 - t_dist.cdf(t_stat, n - 1))
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        dm = mean / math.sqrt(var_dm)
        p_dm = float(1.0 - norm_dist.cdf(dm))
    else:
        dm, p_dm = None, 1.0
    return PairedReading(
        n=n,
        mean=mean,
        se=se,
        t_stat=t_stat,
        p_t=p_t,
        dm=dm,
        p_dm=p_dm,
        mde80=MDE80_K * se,
        note=None,
    )


def rps_vec_multiclass(probs: np.ndarray, y: np.ndarray) -> np.ndarray:
    """多类 RPS（0.5·Σ_{k<K}(CDF_p−CDF_y)²；K=2 退化为半 Brier）。"""
    cdf_p = np.cumsum(probs, axis=1)
    one_hot = np.zeros_like(probs)
    one_hot[np.arange(len(y)), y] = 1.0
    cdf_y = np.cumsum(one_hot, axis=1)
    return 0.5 * ((cdf_p - cdf_y) ** 2).sum(axis=1)


def bh_adjust(pvals: Mapping[str, float], m: int | None = None) -> dict[str, float]:
    """BH step-up（m 缺省=族全数；m_full 双报口径由调用方显式传 m）。"""
    m = m or len(pvals)
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m - 1, -1, -1):
        if i >= len(items):
            continue  # m>族内实读数（过滤口径双报）——分母保 m、缺席位不造 p
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


# --------------------------------------------------------------- 恒等式内检（#31）


def sum_pi_violations(prob_rows: Sequence[Sequence[float]], tol: float = 1e-9) -> int:
    """逐场 Σπ≡1 违例计数（#31 恒等式内检——首跑读数外泄前自证）。"""
    return sum(1 for row in prob_rows if abs(math.fsum(row) - 1.0) > tol)


def tv_line_steps_identity(
    points: Sequence[tuple[int, float]], tol: float = 1e-6
) -> bool:
    """
    AH/OU 线轨道 0.125 网格自洽（#31）：TV/0.125 为整。

    0.25 主阶（奇数书中位）+0.125 半阶点（偶数书中位=两中值均值）均合法；
    网格外值（如误用均值聚合的任意小数）=违例——构造 bug 探测器。
    """
    series = [v for _, v in points]
    tv = total_variation(series)
    steps = tv / (LINE_STEP / 2.0)
    return abs(steps - round(steps)) <= tol
