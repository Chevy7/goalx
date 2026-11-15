"""E-58 战意二次解剖——共享纯函数库（票 25；prereg-25 冻结件，零协议改动）。

两臂定义照 research/25-e55-second-dissection-prereg.md（2026-11-15 协调者
冻结）逐字；A 臂特征块=首读（19-motivation §1-§8/§8 冻结裁决）**逐字**
（只换锚），仪器数学与统计口径=E-55 实现件（22-e55-replay/e55_common.py）
逐式复刻——E-40 ``fit_route_a`` 复用授权链。B 臂变量面=prereg §2 清单，
与首读**常数块**不重叠（连续/交互形态）。

实现约定备案（prereg-25 显式未钉死处；§3「门槛未列项随推荐值」同
wave-2 惯例；均不动判据/门槛/窗口）：

1. **开盘锚**（A 臂基线，prereg §1）：per (sid,book) 盘前**首个完整三元组**
   ——资格线 ``published_at ≤ kickoff``（含等于，与票 05 收盘资格线同线）、
   三向 odds 全非 NULL、序键 ``(published_at, source_order)`` 取**最小**
   （arg_min——收盘件 arg_max 的对偶；同刻并列 source_order 小者胜=流内
   最先）。top-8 书（票 05 验收面同集）→ odds>1.0 全向筛（读侧自守）→
   ≥5 书 → 逐向中位 → 去水（简单归一主锚+Shin 只报不判臂）。PIT
   （prereg §3）=盘前首笔、决策时点可得。
2. **A 臂其余口径逐字=E-55**：开发窗 1718–2122、τ∈{0.05,0.10,0.20}
   28 日 expanding CV（并列取更小 τ）、z 标准化开发窗冻结、全窗 28 日
   refit（锚=面首场）、暖机段（首 28 日）只训不读、BH 族 m_full=3 双报
   （供给门槛=假设级 n≥200 与 p 无关）。
3. **B 臂连续利害指数**（prereg §2）：利害强度 per 侧
   ``stakes = max(−title_gap, −rank_from_bottom)``——首读常数块
   （title_gap>6×rank_from_bottom>5）的两轴连续化（争冠接近度=−title_gap、
   保级接近度=−rank_from_bottom，取 max=单侧最强利害轴；越大=越有利害）；
   **欧战资格带**交互=``rank_pre ≤ 5`` 哑变量（推荐值：12 联赛统一 top-5
   带≈CL4+EL1 基线，prereg 未列项随推荐值）×利害连续值（带内主效应
   随块入=交互可解释）。
4. **B 臂分钟级疲劳**（prereg §2「库内先发分钟加权 7/14/21 日滚动，
   21 日主判」）：先发=本场 XI（bronze match_detail 两侧 starters 恰等 11，
   E-57/lineup-edge 审计口径；sid 去重取最新 fetched_at）；分钟=XI 逐员
   as-of 窗口 ``[D−N, D)`` 出场分钟和（tm_snap_appearances 经
   tm_player_links 链接；E-57 as-of 折叠同律 ``D=(kickoff−12h).date()``）；
   特征=侧内 XI 分钟和（home/away/diff）。**主判块=21 日窗**，7/14 日窗=
   只报不判臂；判读面=联赛行主判+杯行注记臂（首读 H-W2 形态）。PIT 注记
   同 E-57：XI 公布≈kickoff−75min（晚于收盘三元组可能的时点），as-of 折
   叠线=kickoff−12h 日历日——消费先例=E-57 H-P2（XI as-of 特征 vs 收盘
   共识）。
5. **B 臂交互**：利害×密集度=stakes×matches_prev_{7,14}d（首读 W2 块窗）
   per 侧+差；利害×实力差=stakes×(elo_now_home−elo_now_away)（票 07
   自算 as-of Elo 面，连续差）三形（主/客/对称差）。
6. **B 臂对手强度连续化**：nextlg_opponent_elo_now /
   nextlg_opponent_rank_now 原始连续值（仪器 z 标准化自担）主/客/差；
   判读面=首读 H-W3 主形态行（nextlg 限定+pairing_pit_safe=1）逐字。
7. **BH**：A 臂 m_full=3、B 臂 m_full=5（prereg §1/§2），单侧 α=0.05、
   族内 q=0.05，库内助手 ``bh_with_supply_filter`` 双报（供给指标=假设级
   n、门槛 200）。MDE₈₀=（Φ⁻¹(1−α/m)+Φ⁻¹(0.80)）·σ_d/√n（族 z 随 m：
   A=2.128/B=2.326）。
8. σ_d：A 臂开盘锚 σ 单独实测（prereg §3 只入功效）；B 臂 σ_d 随读数
   出（只入功效）——E-55 实测带（0.0149–0.0378 nats）作参照带随报。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import stats
from scipy.optimize import minimize

# —— 冻结常数（A 臂=E-55 首读逐字；prereg 19-motivation §8/§4） ——
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # §2 写死
ALPHA_ONE_SIDED = 0.05  # §4 单侧 α
M_FULL_A = 3  # prereg-25 §1：A 臂族 H-W1/W2/W3
M_FULL_B = 5  # prereg-25 §2：B 臂族 H-B1..B5
SUPPLY_N_FLOOR = 200  # §4 假设级 n≥200（E-32 n 地板）
REFIT_STEP_DAYS = 28  # E-40 仪器 §1.3 节奏（复用）
RHO_EARLY = 1.0 / 3.0  # §8-② 段位切分 ρ≤1/3 早段
RHO_LATE = 2.0 / 3.0  # §8-② 段位切分 ρ≥2/3 晚段
SHORT_REST_DAYS = 3.0  # §8-② 短休 days_since_prev≤3
NO_STAKES_TITLE_GAP = 6  # §8-② 无利害 title_gap>6
NO_STAKES_RANK_FROM_BOTTOM = 5  # §8-② 无利害 rank_from_bottom>5
NEXT_STRONG_RANK_MAX = 4  # §8-② 下强 nextlg_opponent_rank_now≤4
NEXT_STRONG_ELO_Z = 1.0  # 备案：Elo 高档=标准化 z≥+1.0（首读备案 4）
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
EVAL_SEASON_MAX = "2025-26"
DEV_SEASONS: tuple[str, ...] = (
    "2017-18",
    "2018-19",
    "2019-20",
    "2020-21",
    "2021-22",
)
MDE80_Z_CELL_A = float(stats.norm.ppf(1 - ALPHA_ONE_SIDED / M_FULL_A))  # ≈2.128
MDE80_Z_CELL_B = float(stats.norm.ppf(1 - ALPHA_ONE_SIDED / M_FULL_B))  # ≈2.326
MDE80_Z_POWER = 0.8416  # Φ⁻¹(0.80)

# —— E-58 冻结常数（prereg-25 §2/§3；备案见模块头） ——
#: 欧战资格带（B1 交互；推荐值：12 联赛统一 top-5）
EURO_RANK_MAX = 5
#: 分钟疲劳窗（日；B2；21 日主判、7/14 只报不判臂）
MINUTES_WINDOWS: tuple[int, ...] = (7, 14, 21)
MINUTES_MAIN_WINDOW = 21
#: 密集度交互窗（B3；=首读 H-W2 块窗 7/14）
DENSITY_INTERACT_WINDOWS: tuple[int, ...] = (7, 14)
#: as-of 折叠线（小时；票 07/E-57 同律 12h）
ASOF_CUTOFF_HOURS = 12
#: XI 两侧 starters 恰等 11（lineup-edge 审计口径）
FULL_XI_SIZE = 11

# —— E-55 实测 σ_d 参照带（prereg §3「σ_d 复用实测带」；只入功效） ——
E55_SIGMA_D_BAND = (0.014922, 0.037843)  # H-W3/H-W2 主臂实测（报告 §6）


# —— 共识锚（开盘=arg_min 对偶；收盘=E-55 同式） ——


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
    top-8 三元组集 → 逐向中位赔率（≥5 书门槛；odds>1.0 由调用侧筛）。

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


# —— A 臂特征块（首读冻结定义逐字，§1.1；主客两侧对称构造） ——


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
    下场重要度（§8-②）：nextlg_opponent_rank_now≤4 或 Elo 高档（备案：
    标准化 ≥+1.0）；两通道全缺=None（幻影名次剔除留痕在面装配侧）。
    """
    by_rank = nextlg_rank is not None and nextlg_rank <= NEXT_STRONG_RANK_MAX
    by_elo = nextlg_elo_z is not None and nextlg_elo_z >= NEXT_STRONG_ELO_Z
    if nextlg_rank is None and nextlg_elo_z is None and not cup_next:
        return None
    return 1 if (by_rank or by_elo or cup_next) else 0


# —— B 臂特征块（prereg-25 §2 新变量面；与首读常数块不重叠） ——


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def stakes_index(
    title_gap: int | None, rank_from_bottom: int | None
) -> float | None:
    """
    连续利害强度（备案 3）：max(−title_gap, −rank_from_bottom)——首读常数
    块两轴的连续化；越大=越接近争冠或保级边界（利害越强）。单轴缺=诚实缺。
    """
    if title_gap is None or rank_from_bottom is None:
        return None
    return float(max(-int(title_gap), -int(rank_from_bottom)))


def euro_band(rank_pre: int | None) -> float | None:
    """欧战资格带哑变量（备案 3 推荐值：rank_pre≤5）。"""
    if rank_pre is None:
        return None
    return 1.0 if int(rank_pre) <= EURO_RANK_MAX else 0.0


def block_b1(ctx: Any) -> dict[str, float | None]:
    """H-B1 连续利害指数块：stakes 连续+欧战资格带交互（prereg §2）。"""
    s_h = stakes_index(ctx["home_title_gap"], ctx["home_rank_from_bottom"])
    s_a = stakes_index(ctx["away_title_gap"], ctx["away_rank_from_bottom"])
    e_h, e_a = euro_band(ctx["home_rank_pre"]), euro_band(ctx["away_rank_pre"])
    return {
        "stakes_home": s_h,
        "stakes_away": s_a,
        "stakes_diff": _diff(s_h, s_a),
        "euro_band_home": e_h,
        "euro_band_away": e_a,
        "euro_band_diff": _diff(e_h, e_a),
        "eurox_home": None if s_h is None or e_h is None else s_h * e_h,
        "eurox_away": None if s_a is None or e_a is None else s_a * e_a,
        "eurox_diff": _diff(
            None if s_h is None or e_h is None else s_h * e_h,
            None if s_a is None or e_a is None else s_a * e_a,
        ),
    }


def block_b3(
    ctx: Any, home: Any, away: Any
) -> dict[str, float | None]:
    """H-B3 利害×密集度交互块（prereg §2；密集窗=首读 W2 块窗 7/14）。"""
    s_h = stakes_index(ctx["home_title_gap"], ctx["home_rank_from_bottom"])
    s_a = stakes_index(ctx["away_title_gap"], ctx["away_rank_from_bottom"])
    out: dict[str, float | None] = {"stakes_home": s_h, "stakes_away": s_a}
    for n in DENSITY_INTERACT_WINDOWS:
        m_h = _num(home[f"matches_prev_{n}d"])
        m_a = _num(away[f"matches_prev_{n}d"])
        x_h = None if s_h is None or m_h is None else s_h * m_h
        x_a = None if s_a is None or m_a is None else s_a * m_a
        out[f"sxm{n}_home"] = x_h
        out[f"sxm{n}_away"] = x_a
        out[f"sxm{n}_diff"] = _diff(x_h, x_a)
    return out


def block_b4(
    ctx: Any, home: Any, away: Any
) -> dict[str, float | None]:
    """H-B4 利害×实力差交互块（prereg §2；实力差=elo_now 连续差）。"""
    s_h = stakes_index(ctx["home_title_gap"], ctx["home_rank_from_bottom"])
    s_a = stakes_index(ctx["away_title_gap"], ctx["away_rank_from_bottom"])
    elo_diff = _diff(_num(home["elo_now"]), _num(away["elo_now"]))
    return {
        "elo_diff": elo_diff,
        "sxelo_home": None if s_h is None or elo_diff is None else s_h * elo_diff,
        "sxelo_away": None if s_a is None or elo_diff is None else s_a * elo_diff,
        "sxelo_diff": None
        if (sd := _diff(s_h, s_a)) is None or elo_diff is None
        else sd * elo_diff,
    }


def block_b5(home: Any, away: Any) -> dict[str, float | None]:
    """H-B5 对手强度连续化块（prereg §2；nextlg 对手 Elo/rank 原始连续）。"""
    e_h, e_a = _num(home["nextlg_opponent_elo_now"]), _num(
        away["nextlg_opponent_elo_now"]
    )
    r_h, r_a = _num(home["nextlg_opponent_rank_now"]), _num(
        away["nextlg_opponent_rank_now"]
    )
    return {
        "nstr_elo_home": e_h,
        "nstr_elo_away": e_a,
        "nstr_elo_diff": _diff(e_h, e_a),
        "nstr_rank_home": r_h,
        "nstr_rank_away": r_a,
        "nstr_rank_diff": _diff(r_h, r_a),
    }


def block_b2(
    minutes_home: dict[int, float | None], minutes_away: dict[int, float | None]
) -> dict[str, dict[str, float | None]]:
    """H-B2 分钟疲劳块族（prereg §2；窗口 N 日→{minN_home/away/diff}）。

    返回逐窗口块（21 日主判；7/14=只报不判臂）。
    """
    blocks: dict[str, dict[str, float | None]] = {}
    for n in MINUTES_WINDOWS:
        h, a = minutes_home.get(n), minutes_away.get(n)
        blocks[f"min{n}"] = {
            f"min{n}_home": h,
            f"min{n}_away": a,
            f"min{n}_diff": _diff(h, a),
        }
    return blocks


# —— 仪器（E-40 fit_route_a 逐式复刻=E-55 e55_common 逐字） ——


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


def paired_reading(
    prev: np.ndarray,
    new: np.ndarray,
    *,
    mde_z_cell: float = MDE80_Z_CELL_A,
) -> dict[str, Any]:
    """单侧配对 t 主判+DM(滞后1) 共报；n<2 或 SE=0→p=1.0（E-32 修订 C）。

    mde_z_cell：族 MDE z（A 臂 2.128 / B 臂 2.326——只入功效）。
    """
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
        "mde80": (mde_z_cell + MDE80_Z_POWER) * se,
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
