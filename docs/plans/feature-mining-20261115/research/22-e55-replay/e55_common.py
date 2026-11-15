"""E-55 战意族历史回放——共享纯函数库（票 22；prereg 19-motivation §1-§8 冻结件）。

零协议改动：一切阈值/窗口/族常数照 prereg §8 冻结值；实现层约定（预注册
未显式钉死处）逐条在本头与各常量注记备案（§8 序言「未列项随推荐值」）：

1. **共识锚**：top-8 书收盘三元组（odds 全 >1.0 筛后 ≥5 书）→ 逐向**中位
   赔率** → 去水（主锚=简单归一 ``devig_simple``；Shin 敏感性臂同价面）。
   「中位去水共识」=中位（跨书）→去水（对中位三元组）——E-45「avgc 简单
   归一」同型（avgc→中位）。
2. **开发窗**（τ CV 与 z 标准化冻结面）= 基线可得的前 5 季 **1718–2122**
   （E-40 仪器「开发窗」概念 + E-52/E-53 板内 5/2/2 切分的开发段——单次
   回放无验证/确认窗，读数窗=全评估窗 1718–2526，§4 评估窗「十年历史
   回放」字面）。
3. **refit 网格**：28 日步、锚=各假设判读面首场 kickoff、expanding 训练
   （网格点前一切判读行）；首段（锚→锚+28d）=暖机段只训不读（无样本外
   预测可配对——机械剔除留痕，与 p 无关）。
4. **Elo 高档**（H-W3 下强第三通道）= nextlg_opponent_elo_now 标准化
   （开发窗统计量）≥ +1.0——§7-2/§8-② 未给数值，随 §8 序言取推荐值
   （仪器 z 标准化刻度上的高档带 ≈ 上 16%）。
5. **H-W2 判读面** = 联赛行主判（§1 杯赛边界字面）；联赛+杯赛全事面 =
   注记敏感性臂。密集度特征本身=全赛事时间线物理口径（列即如此）。
6. 主读数统计（单侧配对 t 主判+DM(1)+RPS 共报）、BH 双报走库内助手
   ``evaluation.multiple_testing.bh_with_supply_filter``（供给指标=假设级
   n、门槛 200=§4 供给门槛，与 p 无关）；MDE₈₀=(Φ⁻¹(1−0.05/3)+0.8416)
   ·σ_d/√n（§3.2 冻结式，m_full=3）。

仪器数学（softmax(log q+Zβ)、MAP=L-BFGS 解 NLL+Σβ²/(2τ²)、β_a=−β_h−β_d
识别约束）= E-40 ``fit_route_a`` 逐式复刻（10-feature-surface/fit_route_a.py，
其重开条件原文授权仪器复用）；Shin 式=13-route-a-run 同式。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats
from scipy.optimize import minimize

# —— 冻结常数（prereg §8-②/§4；§1.1） ——
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # §2 写死
ALPHA_ONE_SIDED = 0.05  # §4 单侧 α
M_FULL = 3  # §4 检验族 H-W1/W2/W3
SUPPLY_N_FLOOR = 200  # §4 假设级 n≥200（E-32 n 地板）
REFIT_STEP_DAYS = 28  # E-40 仪器 §1.3 节奏（复用）
RHO_EARLY = 1.0 / 3.0  # §8-② 段位切分 ρ≤1/3 早段
RHO_LATE = 2.0 / 3.0  # §8-② 段位切分 ρ≥2/3 晚段
SHORT_REST_DAYS = 3.0  # §8-② 短休 days_since_prev≤3
NO_STAKES_TITLE_GAP = 6  # §8-② 无利害 title_gap>6
NO_STAKES_RANK_FROM_BOTTOM = 5  # §8-② 无利害 rank_from_bottom>5
NEXT_STRONG_RANK_MAX = 4  # §8-② 下强 nextlg_opponent_rank_now≤4
NEXT_STRONG_ELO_Z = 1.0  # 备案 §4：Elo 高档=标准化 z≥+1.0（未列项推荐值）
CONSENSUS_MIN_BOOKS = 5  # §4 供给门槛：odds>1.0 筛后 ≥5 书
TOP8_BOOK_NAMES: tuple[str, ...] = (
    "Bet 365",
    "Pinnacle",
    "William Hill",
    "Ladbrokes",
    "Crown",
    "Interwetten",
    "1xBet",
    "Betfair",
)
# 评估窗（§4 冻结面）：1516→2526、2627 排除；基线满季 1718 起（§3.1 join 面）
EVAL_SEASON_MAX = "2025-26"
DEV_SEASONS: tuple[str, ...] = (
    "2017-18",
    "2018-19",
    "2019-20",
    "2020-21",
    "2021-22",
)
MDE80_Z_CELL = float(stats.norm.ppf(1 - ALPHA_ONE_SIDED / M_FULL))  # ≈2.128
MDE80_Z_POWER = 0.8416  # Φ⁻¹(0.80)


# —— 共识锚（备案 1） ——


def devig_simple(h: float, d: float, a: float) -> tuple[float, float, float]:
    """三向简单归一去水（goalx_backend.modelling.edge_features 同式）。"""
    inv_h, inv_d, inv_a = 1.0 / h, 1.0 / d, 1.0 / a
    total = inv_h + inv_d + inv_a
    return inv_h / total, inv_d / total, inv_a / total


def shin_probs(h: float, d: float, a: float) -> tuple[float, float, float]:
    """Shin 去水（E-40 13-route-a-run 同式：二分解 z）。"""
    raw = [1.0 / h, 1.0 / d, 1.0 / a]
    total = sum(raw)
    if total <= 1.0 + 1e-12:
        return (raw[0] / total, raw[1] / total, raw[2] / total)

    def probs_at(z: float) -> list[float]:
        return [
            (math.sqrt(z * z + 4.0 * (1.0 - z) * r * r / total) - z)
            / (2.0 * (1.0 - z))
            for r in raw
        ]

    lo, hi = 0.0, 0.9999
    if sum(probs_at(hi)) > 1.0:
        z = hi
    else:
        for _ in range(200):
            mid = (lo + hi) / 2
            if sum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        z = (lo + hi) / 2
    probs = probs_at(z)
    s = sum(probs)
    return (probs[0] / s, probs[1] / s, probs[2] / s)


def consensus_odds(
    triples: list[tuple[float, float, float]],
) -> tuple[float, float, float] | None:
    """
    top-8 收盘三元组集 → 逐向中位赔率（≥5 书门槛；odds>1.0 由调用侧筛）。

    不足 5 书=None（基线共识不可得——供给门槛机械剔除留痕，§4）。
    """
    if len(triples) < CONSENSUS_MIN_BOOKS:
        return None
    hs = sorted(t[0] for t in triples)
    ds = sorted(t[1] for t in triples)
    as_ = sorted(t[2] for t in triples)

    def med(xs: list[float]) -> float:
        n = len(xs)
        return xs[n // 2] if n % 2 else 0.5 * (xs[n // 2 - 1] + xs[n // 2])

    return med(hs), med(ds), med(as_)


# —— 特征块（§1.1；主客两侧对称构造） ——


def segment_of(round_index: int | None, rounds_in_group: int | None) -> str | None:
    """段位（§8-②：ρ=round_index/rounds_in_group，早 ≤1/3 / 中 /晚 ≥2/3）。"""
    if round_index is None or not rounds_in_group:
        return None
    rho = round_index / rounds_in_group
    if rho <= RHO_EARLY:
        return "early"
    if rho >= RHO_LATE:
        return "late"
    return "mid"


def short_rest(days_since_prev: float | None) -> int:
    """短休二值（≤3 日；None=休赛间歇首战→0=恢复语境非断供，§1.1）。"""
    return 1 if days_since_prev is not None and days_since_prev <= SHORT_REST_DAYS else 0


def off_season_first(days_since_prev: float | None) -> int:
    """休赛间歇首战侧哑变量（days_since_prev NULL=无穷大侧，§1.1）。"""
    return 1 if days_since_prev is None else 0


def no_stakes(
    title_gap: int | None, rank_from_bottom: int | None
) -> int | None:
    """当前场无利害（面值常数：title_gap>6 且 rank_from_bottom>5，§8-②）。"""
    if title_gap is None or rank_from_bottom is None:
        return None
    return (
        1
        if title_gap > NO_STAKES_TITLE_GAP
        and rank_from_bottom > NO_STAKES_RANK_FROM_BOTTOM
        else 0
    )


def next_strong(
    nextlg_rank: int | None,
    nextlg_elo_z: float | None,
    *,
    cup_next: int = 0,
) -> int | None:
    """
    下场重要度（§8-②）：nextlg_opponent_rank_now≤4 或 Elo 高档（备案 4：
    标准化 ≥+1.0）；敏感性臂追加 next 杯 phase∈{knockout,final}×
    next_days_gap≤3（cup_next 预组合旗）。

    两通道全缺=None（幻影名次剔除留痕在面装配侧，§1.1）。
    """
    by_rank = nextlg_rank is not None and nextlg_rank <= NEXT_STRONG_RANK_MAX
    by_elo = nextlg_elo_z is not None and nextlg_elo_z >= NEXT_STRONG_ELO_Z
    if nextlg_rank is None and nextlg_elo_z is None and not cup_next:
        return None
    return 1 if (by_rank or by_elo or cup_next) else 0


# —— 仪器（E-40 fit_route_a 逐式复刻） ——


def _zval(row: Any, name: str) -> float | None:
    """行取值（FaceRow 的 .z 或裸 dict——两种行形态）。"""
    if hasattr(row, "z"):
        return row.z.get(name)
    return row.get(name)


@dataclass(frozen=True)
class Standardizer:
    """z 标准化（开发窗均值/sd 冻结；缺失→0=贡献置零，E-40 §1.3）。"""

    mean: dict[str, float]
    sd: dict[str, float]

    @classmethod
    def fit(cls, rows: list[Any], feats: tuple[str, ...]) -> Standardizer:
        stats_: dict[str, tuple[float, float]] = {}
        for name in feats:
            vals = np.array(
                [v for r in rows if (v := _zval(r, name)) is not None]
            )
            if len(vals) < 2 or vals.std() <= 0:
                stats_[name] = (0.0, 1.0)
            else:
                stats_[name] = (float(vals.mean()), float(vals.std()))
        return cls(
            mean={k: v[0] for k, v in stats_.items()},
            sd={k: v[1] for k, v in stats_.items()},
        )

    def row_vector(self, row: Any, feats: tuple[str, ...]) -> np.ndarray:
        return np.array(
            [
                0.0
                if (v := _zval(row, name)) is None
                else (v - self.mean[name]) / self.sd[name]
                for name in feats
            ]
        )


def probs_mat(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂ = softmax(log q + g(z))；g_k=Σ_f β_{f,k} z_f（β_a=−β_h−β_d）。"""
    n, f = z.shape
    beta = theta.reshape(f, 2)
    g = np.zeros((n, 3))
    g[:, 0] = z @ beta[:, 0]
    g[:, 1] = z @ beta[:, 1]
    g[:, 2] = -(z @ beta[:, 0]) - (z @ beta[:, 1])
    s = np.log(q) + g
    s -= s.max(axis=1, keepdims=True)
    p = np.exp(s)
    return p / p.sum(axis=1, keepdims=True)


def fit_map(q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float) -> np.ndarray:
    """惩罚 MLE（MAP）：NLL+Σβ²/(2τ²)，L-BFGS 解析梯度（E-40 同式）。"""
    n, f = z.shape
    theta0 = np.zeros(f * 2)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = probs_mat(q, z, theta)
        eps = 1e-12
        nll = -np.log(np.clip(p[np.arange(n), y], eps, None)).sum()
        b = theta.reshape(f, 2)
        prior = (
            (b[:, 0] ** 2).sum()
            + (b[:, 1] ** 2).sum()
            + ((b[:, 0] + b[:, 1]) ** 2).sum()
        ) / (2.0 * tau**2)
        indicator = np.zeros((n, 3))
        indicator[np.arange(n), y] = 1.0
        resid = p - indicator
        grad = np.zeros((f, 2))
        grad[:, 0] = z.T @ (resid[:, 0] - resid[:, 2])
        grad[:, 1] = z.T @ (resid[:, 1] - resid[:, 2])
        grad[:, 0] += (b[:, 0] + (b[:, 0] + b[:, 1])) / tau**2
        grad[:, 1] += (b[:, 1] + (b[:, 0] + b[:, 1])) / tau**2
        return nll + prior, grad.ravel()

    result = minimize(
        objective, theta0, jac=True, method="L-BFGS-B", options={"maxiter": 200}
    )
    if not result.success:
        raise RuntimeError(f"MAP 未收敛（n={n} tau={tau}）")
    return result.x


def logloss_vec(y: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """逐场 log-loss 向量。"""
    eps = 1e-12
    return -np.log(np.clip(probs[np.arange(len(y)), y], eps, None))


def rps_vec(y: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """逐场 RPS（0.5·Σ(cdf_p−cdf_o)²，E-40 同式）。"""
    ch = probs[:, 0]
    cd = probs[:, 0] + probs[:, 1]
    oh = (y == 0).astype(float)
    od = (y <= 1).astype(float)
    return 0.5 * ((ch - oh) ** 2 + (cd - od) ** 2)


# —— 读数统计（E-40 同式：d=prev−new 正=改善） ——


def paired_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """单侧配对 t 主判+DM(滞后1) 共报；n<2 或 SE=0→p=1.0（E-32 修订 C）。"""
    d = prev - new
    n = len(d)
    if n < 2:
        return {"n": n, "mean": float(d.mean()) if n else None, "p_t": 1.0,
                "note": "n<2——p=1.0 入族"}
    mean = float(d.mean())
    sd = float(np.std(d, ddof=1))
    se = sd / math.sqrt(n)
    sigma_d = sd
    out: dict[str, Any] = {
        "n": n,
        "mean": mean,
        "se": se,
        "sigma_d": sigma_d,
        "mde80": (MDE80_Z_CELL + MDE80_Z_POWER) * se,
    }
    if se == 0.0:
        out.update({"p_t": 1.0, "note": "SE=0（d 恒同）——p=1.0 入族（E-32 修订 C）"})
        return out
    t = mean / se
    out["t"] = t
    out["p_t"] = float(1.0 - stats.t.cdf(t, n - 1))
    out["ci95"] = [mean - 1.96 * se, mean + 1.96 * se]
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        out["dm"] = mean / math.sqrt(var_dm)
        out["p_dm"] = float(1.0 - stats.norm.cdf(out["dm"]))
    else:
        out["dm"] = None
        out["p_dm"] = 1.0
    return out


def rps_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    d = prev - new
    n = len(d)
    if n < 2:
        return {"n": n}
    mean = float(d.mean())
    se = float(np.std(d, ddof=1) / math.sqrt(n))
    return {"n": n, "mean": mean, "se": se}
