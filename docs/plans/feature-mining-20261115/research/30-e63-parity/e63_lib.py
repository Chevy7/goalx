#!/usr/bin/env python3
"""票 30（feature-mining）· E-63 欧亚转换分歧——共享库（冻结 prereg 逐字执行的读侧）。

圣经（零协议改动）：prereg
``docs/plans/feature-mining-20261115/research/30-e63-cross-parity-prereg.md``
（prereg-28，2026-11-15 协调者冻结）。核心巧门=半整数盘结算恒等：
AH −0.5 主队价 ≡ 1x2 主胜价（同结算事件）；AH +0.5 客队价 ≡ 1x2 客胜价
——免模型跨市场可比。面重建=源T 事件流直读（无物化依赖，纪律 §4）；
JC 侧 hhad/had 面=bronze sp_history 直读 + 票 06 身份桥（只读借读）。

线符号（本库唯一换算轴，构造断言测试钉死）：prereg 用欧洲口径（负线
主让）；源T 面正线主让（E-53 冻结口径：覆盖=净胜差−线>0）⟹ 欧洲线
ℓ = −srct线。恒等面在 srct 数据上的落点：

- 主腿：srct 线 +0.5（=欧洲 −0.5 主让半一）主队价 ≡ 1x2 主胜；
- 客腿：srct 线 −0.5（=欧洲 +0.5 客让半一）客队价 ≡ 1x2 客胜；
- X4 世界对照腿（同报价反侧）：srct −0.5 主队价 ≡ 主胜∪平（双机会主）；
  srct +0.5 客队价 ≡ 平∪客胜（双机会客）。

实现层约定备案（prereg 未显式钉死处，逐条；§4「未列项随推荐值」）：

0. **下注时点（§1 PIT）**：AH 腿与 1x2 腿均在各自收盘窗读取（每书每市场
   开球前末笔，``published_at ≤ kickoff`` 含等于——close_alignment 资格线
   同语义）＝「top-8 收盘时点同窗」。
1. **1x2 侧锚**：top-8 书（票 05 同集）逐书收盘三元组（全向 >1.0）→
   逐书 devig3 → 逐向**中位概率**（去水先于中位，与 AH 侧同构）；地板
   ≥5 书（E-52/E-55 共识地板先例），不足=该场 1x2 共识缺席入覆盖账。
2. **AH 侧市场腿**：收盘线恰在恒等线的书（水位有效）逐书 devig_binary →
   中位；地板 ≥3 书（11 书面在恒等线的容忍下限；不足=市场腿缺席留痕）。
3. **逐书口径**：d_b = π_AH,b(恒等腿) − π_1x2 市场腿。1x2 侧恒用市场共识
   ——源T 亚盘书系（``srct:ah:*``）与欧赔书系（``srct:1x2:*``）id 空间
   不交、亚盘书名掩码不可证同源，**禁造跨空间书商身份桥**。
4. **H-X2 早锚**＝T−24h（E-53 冻结窗界先例；跨市场「开盘」时点不可对齐，
   E-61 开盘后 6h 早窗在双市场同时有报价的供给弱）。特征=d@t24h（市场
   口径）；目标=恒等缺口闭合 Δ=d_close−d_t24h。固定面板（AH：恒等线两
   锚均在场的书；1x2：两锚均有有效三元组的 top-8 书）——特征与目标同
   面行，避免书集变动混入收敛读数。E-06：收盘价只做目标、不作特征。
5. **H-X3 风格差**：e_b = π_b − med_AH（d_b−D 中 1x2 侧对消后的纯 AH 面内
   偏离，D=市场间差=med_AH−π_1x2）；稳定性主判=逐书时间对半分（各自
   kickoff 中位切）两半均值同号的跨书二项检验，逐书 z 共报。
6. **H-X4 JC 恒等面**：hhad |goalLine|=1——L=+1 主胜 ≡ had 主胜∪平、
   L=−1 负 ≡ had 平∪客胜（同结算事件；goalLine 逐场恒定、HHAD 开奖组合
   与事件逐场对账实证）。d_JC = devig3(hhad)_leg − devig3(had)_union；
   世界对照 d_sharp = 同事件 srct 恒等腿中位 − 1x2 并集；δ = d_JC −
   d_sharp。桥=票 06 物化件（linked 全集；score_check='mismatch' 行保留
   主判、剔除臂复核敏感性）。主判=δ 联赛分层双侧 z（不连贯方向无先验）。
7. **季窗**：读数面 1718–2526（1x2 面满季起点=2017-18）；2627 进行季
   排除、零门零 p 只作供给监测计数（E-52 §9-⑧ 先例）。
8. **读数统计**：H-X1 主判=符号得分 sign(d)·(y−π_1x2) 的联赛分层 z
   （H1：分歧方向预测腿获胜方向）；字面符号检验（同号计数二项）与
   Bernoulli 方差得分 z 共报。H-X5=E-40 仪器逐字（softmax(log q+βz)、
   MAP τ∈{0.05,0.10,0.20}、28 日 expanding refit；z 标准化统计量冻结于
   开发窗 1718–2122；主判=池化 ΔLL 单侧 t+DM+RPS 共报）。
9. **供给门**：假设级 n≥200（§4 照守）；BH 双报走库内
   ``evaluation.multiple_testing.bh_with_supply_filter``（m_full=5），
   no-show（n<200 或面缺席）p=1.0 入族。
10. **经济量级（§3 判决参照 >0.5pp）**：X1=符号得分均值 pp；X2=缺口闭合
    均值 pp；X3=逐书 |e_b| 均值 pp；X4=|δ| 均值 pp；X5=ΔLL nats+平均
    |Δp̂| pp 双报。σ_d/MDE₈₀（系数=Φ⁻¹(1−0.05/5)+Φ⁻¹(0.8)≈3.168）只入
    功效不入判据。

只读纪律：语料 duckdb 桥 read_only、temp 目录指向本 worktree .scratch
（家目录树零写入）；桥库 sqlite 只读借读。
"""

from __future__ import annotations

import gzip
import json
import math
import sqlite3
import statistics
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats
from scipy.optimize import minimize

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# ---------------------------------------------------------------- 冻结常量

CORPUS_DUCKDB = "/Users/chevy/goalx-data/duckdb/corpus.duckdb"
#: 票 06 物化件（feature-mining 研究库；只读借读——主库与家目录零写入）
BRIDGE_DB = "/Users/chevy/Desktop/code/goalx-wt-fm23/data/goalx-research.db"
#: JC bronze SP 面（家目录语料，只读）
JC_BRONZE = "/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz"

#: 分析日截线（UTC 2026-11-15T00:00Z=北京 08:00；已赛场次自筛）
ANALYSIS_DATE = datetime(2026, 11, 15, 0, 0, tzinfo=UTC)

DAY_MS = 86_400_000
#: 双锚（主变量=收盘；H-X2 早锚=T−24h，备案 §4）
ANCHORS: tuple[tuple[str, int], ...] = (("t24h", -DAY_MS), ("close", 0))

#: 恒等线（srct 正线主让口径）+ 混合腿（±0.25/±0.75——平局半结算非严格
#: 恒等，只作覆盖描述）
IDENTITY_LINES_SRCT: tuple[float, ...] = (0.5, -0.5)
MIXED_LINES_SRCT: tuple[float, ...] = (0.25, -0.25, 0.75, -0.75)

#: 供给门槛（§4 照守）：假设级 n≥200；2627 排除（备案 §7）
SUPPLY_FLOOR = 200
SEASON_MAX = "2025-26"
SEASON_2627 = "2026-27"

#: BH 族（§2：m_full=5，BH 双报）
ALPHA = 0.05
M_FULL = 5

#: 共识/市场地板（备案 §1/§2）
CONSENSUS_MIN_BOOKS_1X2 = 5
AH_MARKET_MIN_BOOKS = 3

#: top-8 书（票 05 同集，1x2 space）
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

#: H-X5 仪器常量（E-40 逐字）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)
REFIT_STEP_DAYS = 28
DEV_SEASONS: tuple[str, ...] = (
    "2017-18",
    "2018-19",
    "2019-20",
    "2020-21",
    "2021-22",
)
#: MDE₈₀ 系数（σ_d 只入功效：z_{1−0.05/5}+z_{0.8}）
MDE80_K = float(stats.norm.ppf(1.0 - ALPHA / M_FULL) + stats.norm.ppf(0.80))

IDENT_TOL = 1e-9


# ---------------------------------------------------------------- 纯函数缝


def devig_binary(hw: float, aw: float) -> float | None:
    """AH 两向去水（简单归一；E-53 同式）：π_home = 1/(1+hw) 归一。

    水位=每 1 单位桩的净赢（L-29 ②：赢 +hw/输 −1 → 十进赔率 1+hw）。
    无效水位（≤0/非有限）→ None（哨兵行不冒充）。
    """
    if not (math.isfinite(hw) and math.isfinite(aw)) or hw <= 0.0 or aw <= 0.0:
        return None
    rh, ra = 1.0 / (1.0 + hw), 1.0 / (1.0 + aw)
    return rh / (rh + ra)


def devig3(h: float, d: float, a: float) -> tuple[float, float, float] | None:
    """1x2 三向简单归一（E-53 同式；本地复制保持研究脚本零生产路径依赖）。

    哨兵价（≤1.0 或非有限）→ None。
    """
    if not all(math.isfinite(x) and x > 1.0 for x in (h, d, a)):
        return None
    rh, rd, ra = 1.0 / h, 1.0 / d, 1.0 / a
    total = rh + rd + ra
    return (rh / total, rd / total, ra / total)


def on_half_ladder(line: float) -> bool:
    """半线判定（x.5：4L≡2 mod 4；结算恒二值无 push）。"""
    return abs(line * 4.0 - round(line * 4.0)) < IDENT_TOL and round(line * 4.0) % 4 == 2


def on_quarter_ladder(line: float) -> bool:
    """0.25 阶梯判定。"""
    return abs(line * 4.0 - round(line * 4.0)) < IDENT_TOL


def ah_home_cover(hg: int, ag: int, srct_line: float) -> int | None:
    """AH 主队结算二值（srct 正线主让：覆盖=净胜差−线>0；E-53 同式）。

    半线必二值（无 push）；边际 → None（防御留痕）。
    """
    m = hg - ag - srct_line
    if abs(m) < IDENT_TOL:
        return None
    return 1 if m > 0 else 0


def outcome_1x2(hg: int, ag: int) -> int:
    """1X2 结果（0=主胜 1=平 2=客胜）。"""
    if hg > ag:
        return 0
    if hg == ag:
        return 1
    return 2


def leg_outcome(srct_line: float, leg: str, hg: int, ag: int) -> int | None:
    """恒等腿结算二值（同结算事件逐场对账的读出端；构造红线）。

    - srct +0.5 主腿（欧洲 −0.5）≡ 1x2 主胜；
    - srct −0.5 客腿（欧洲 +0.5）≡ 1x2 客胜；
    - srct −0.5 主腿 ≡ 主胜∪平；srct +0.5 客腿 ≡ 平∪客胜（X4 对照腿）。
    """
    if leg not in ("home", "away"):
        raise ValueError(f"leg ∈ home/away：{leg}")
    home_cover = ah_home_cover(hg, ag, srct_line)
    if home_cover is None:
        return None
    if leg == "home":
        return home_cover
    return 1 - home_cover


def jc_hhad_equiv(srct_line: float, leg: str) -> tuple[float, str]:
    """srct 恒等腿 → JC |L|=1 等价（goal_line, jc_leg）。

    JC L：主胜 ⟺ (hg−ag)+L>0 ⟺ 欧洲主队线 L−0.5 ⟺ srct 线 0.5−L。
    srct −0.5 主腿（双机会主）→ L=+1 主胜；srct +0.5 客腿（双机会客）→
    L=−1 负。恒等面外（|L|≥2 需净胜差、L=0 即 had 自身）不在本面。
    """
    if (srct_line, leg) == (-0.5, "home"):
        return (1, "home")
    if (srct_line, leg) == (0.5, "away"):
        return (-1, "away")
    raise ValueError(f"非 X4 恒等对照腿：srct {srct_line:+.1f} {leg}")


def jc_union_idx(goal_line: int, leg: str) -> tuple[int, int] | None:
    """JC |L|=1 腿的 1x2 并集分量下标（(主并集腿, 对侧) ∈ π 三元组下标）。

    L=+1 主胜 ≡ {π_H+π_D}→(0,1)；L=−1 负 ≡ {π_D+π_A}→(1,2)。其余 → None。
    """
    if leg == "home" and goal_line == 1:
        return (0, 1)
    if leg == "away" and goal_line == -1:
        return (1, 2)
    return None


def jc_hhad_leg_idx(goal_line: int, leg: str) -> int | None:
    """JC hhad 三向 devig 后的腿分量下标（0=胜 1=平 2=负）。"""
    if leg == "home" and goal_line == 1:
        return 0
    if leg == "away" and goal_line == -1:
        return 2
    return None


def jc_expected_settled(leg: str, y_leg: int) -> str | tuple[str, str]:
    """腿事件结算 → HHAD 开奖组合期望集（实证核验；L=±1 组合全可判定归属）。

    L=+1 主胜腿（受让一球）：y=1（主胜或平）→ 胜 H；y=0（客胜）→ 平 D
    （客净胜 1）或 负 A（客净胜 ≥2）。L=−1 负腿（主让一球）：y=1（平或
    客胜）→ 平 D 或 负 A；y=0（主胜）→ 平 D（主净胜 1）或 胜 H（≥2）。
    """
    if leg == "home":
        return "H" if y_leg == 1 else ("D", "A")
    return ("D", "A") if y_leg == 1 else ("D", "H")


def median_plain(vals: list[float]) -> float | None:
    """普通中位（概率等连续量）。"""
    return statistics.median(vals) if vals else None


def leg_prob(leg: str, med_home_cover: float) -> float:
    """腿概率口径（correctness F1 修复钉）：devig_binary 返回**主队覆盖**
    概率——主腿直读、客腿取补。恒等面两用：+0.5 主腿（=主胜）与 −0.5
    客腿（=客胜）；X4 对照腿 −0.5 主腿（=主胜∪平）与 +0.5 客腿（=平∪
    客胜）同式。漏取补=事件错配（客腿 corr≈−0.91 的来源），回归钉在
    01 覆盖账逐腿 corr>0 门。
    """
    if leg not in ("home", "away"):
        raise ValueError(f"leg ∈ home/away：{leg}")
    return med_home_cover if leg == "home" else 1.0 - med_home_cover


def pearson_corr(xs: list[float], ys: list[float]) -> float | None:
    """Pearson 相关（F1 回归门的读数端；n<2 或零方差 → None）。"""
    n = len(xs)
    if n < 2 or len(ys) != n:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0.0 or syy <= 0.0:
        return None
    return sxy / math.sqrt(sxx * syy)


def stratified_z(vals: np.ndarray, strata: np.ndarray) -> dict[str, Any]:
    """分层均值 z（层=联赛；比例权重分层估计量，层间方差剔除；备案 §8）。

    n<2 或 SE=0 → p=1.0（E-32 修订 C 语义，fail-closed）。
    """
    n = int(len(vals))
    if n < 2:
        return {"n": n, "p": 1.0, "note": "n<2——p=1.0 入族"}
    labels, inv = np.unique(strata, return_inverse=True)
    g = int(labels.size)
    mean = float(vals.mean())
    cnts = np.bincount(inv, minlength=g)
    mean_l = np.bincount(inv, weights=vals, minlength=g) / cnts
    var_l = np.bincount(inv, weights=(vals - mean_l[inv]) ** 2, minlength=g) / np.maximum(
        cnts - 1, 1
    )
    w = cnts / n
    se = float(math.sqrt(float(np.sum(w**2 * var_l / np.maximum(cnts, 1)))))
    out: dict[str, Any] = {
        "n": n,
        "n_strata": g,
        "mean": mean,
        "se": se,
        "sigma_d": float(np.std(vals, ddof=1)),
        "mde80": MDE80_K * se,
        "mean_per_stratum": {str(labels[i]): float(mean_l[i]) for i in range(g)},
    }
    if se == 0.0:
        out.update({"p": 1.0, "note": "SE=0（d 恒同）——p=1.0 入族（E-32 修订 C）"})
        return out
    z = mean / se
    out["z"] = z
    return out


def paired_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """配对 ΔLL 主判（d=prev−new 正=改善；单侧 t+DM(1)；E-40 逐字）。

    σ_d/MDE₈₀ 只入功效（备案 §10）。
    """
    d = prev - new
    n = int(len(d))
    if n < 2:
        return {
            "n": n,
            "mean": float(d.mean()) if n else None,
            "p_t": 1.0,
            "note": "n<2——p=1.0 入族",
        }
    mean = float(d.mean())
    sd = float(np.std(d, ddof=1))
    se = sd / math.sqrt(n)
    out: dict[str, Any] = {
        "n": n,
        "mean": mean,
        "se": se,
        "sigma_d": sd,
        "mde80": MDE80_K * se,
    }
    if se == 0.0:
        out.update({"p_t": 1.0, "note": "SE=0——p=1.0 入族（E-32 修订 C）"})
        return out
    t = mean / se
    out["t"] = t
    out["p_t"] = float(1.0 - stats.t.cdf(t, n - 1))
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        out["dm"] = mean / math.sqrt(var_dm)
        out["p_dm"] = float(stats.norm.sf(out["dm"]))
    else:
        out["dm"] = None
        out["p_dm"] = 1.0
    return out


def binom_sign_test(k: int, n: int) -> float:
    """字面符号检验（H0: p=0.5，单侧 H1: 同号率>0.5；n=0 → p=1.0）。"""
    if n == 0:
        return 1.0
    return float(stats.binomtest(k, n, 0.5, alternative="greater").pvalue)


# ------------------------------------------------- H-X5 仪器（E-40 逐字）


def probs_1x2(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂ = softmax(log q + g(z))；g_k=Σ_f β_{f,k} z_f（β_a=−β_h−β_d）。"""
    beta = theta.reshape(z.shape[1], 2)
    g = np.zeros((len(q), 3))
    g[:, 0] = z @ beta[:, 0]
    g[:, 1] = z @ beta[:, 1]
    g[:, 2] = -(z @ beta[:, 0]) - (z @ beta[:, 1])
    s = np.log(q) + g
    s -= s.max(axis=1, keepdims=True)
    p = np.exp(s)
    return p / p.sum(axis=1, keepdims=True)


def fit_map_1x2(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[np.ndarray, bool]:
    """MAP=NLL+Σβ²/(2τ²)（目标/梯度同除 n 单调重标定——E-53 备案同款）。"""
    n, f = z.shape
    theta0 = np.zeros(f * 2)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = probs_1x2(q, z, theta)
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
        return (nll + prior) / n, grad.ravel() / n

    result = minimize(
        objective, theta0, jac=True, method="L-BFGS-B", options={"maxiter": 500}
    )
    return result.x, bool(result.success)


def monthly_folds(
    rows: list[dict[str, Any]], start_ms: int, end_ms: int
) -> list[dict[str, Any]]:
    """28 日 expanding 前沿折（train=kickoff 严格早于折点；E-40 逐字）。"""
    folds: list[dict[str, Any]] = []
    point = start_ms
    step = REFIT_STEP_DAYS * DAY_MS
    while point + step <= end_ms:
        nxt = point + step
        folds.append(
            {
                "cut_ms": point,
                "train": [r for r in rows if r["kms"] < point],
                "eval": [r for r in rows if point <= r["kms"] < nxt],
            }
        )
        point = nxt
    return folds


# ---------------------------------------------------------------- 面行类型


@dataclass
class LegRow:
    """市场级恒等腿读出行（H-X1/X2/X5 共池，块按假设取用）。

    line=+0.5 leg=home：主胜腿；line=−0.5 leg=away：客胜腿（均收盘窗）。
    X4 世界对照腿（pi_dc/pi_x2_dc）：同报价反侧双机会腿（−0.5 主 / +0.5 客）。
    """

    sid: str
    league: str
    season: str
    kms: int
    line: float
    leg: str
    y: int
    outcome: int  # 1x2 三向结果（0=主胜 1=平 2=客胜；H-X5 仪器目标）
    q3: tuple[float, float, float]  # 1x2 top-8 收盘共识三向（H-X5 基线）
    pi_ah_close: float
    pi_x2_close: float
    n_ah_close: int
    n_x2_close: int
    pi_dc: float | None = None  # X4：双机会腿 AH 市场概率
    n_dc: int = 0
    pi_x2_dc: float | None = None  # X4：1x2 并集概率
    # H-X2 固定面板双锚（缺席=None → 不入 X2 面）
    pi_ah_t24: float | None = None
    pi_ah_close_fp: float | None = None
    pi_x2_t24: float | None = None
    pi_x2_close_fp: float | None = None
    n_ah_t24: int = 0
    n_x2_t24: int = 0


@dataclass
class BookRow:
    """逐书恒等腿读出行（H-X1 共报/H-X3 风格面）。"""

    sid: str
    book: str
    league: str
    season: str
    kms: int
    line: float
    leg: str
    y: int
    pi_b: float
    med_ah: float
    d_b: float  # π_b − π_1x2 市场腿（逐书 parity 分歧）


@dataclass
class JcRow:
    """H-X4 JC 恒等面行。"""

    sid: str
    jc_match_id: str
    league: str
    season: str
    goal_line: int  # ±1
    leg: str  # "home"（L=+1 主胜）| "away"（L=−1 负）
    d_jc: float
    d_sharp: float | None  # 世界对照（同事件 AH 恒等腿中位−1x2 并集）
    score_check: str | None
    y_leg: int | None


@dataclass
class AssemblyAccount:
    """装配账（覆盖账原料；全程只计数不裁决）。"""

    universe_settled_all: int = 0
    season_excluded_2627: int = 0
    face_settled: int = 0
    no_ah_stream: int = 0
    no_x2_stream: int = 0
    no_x2_consensus: int = 0
    x2_consensus_ok: int = 0
    x2_consensus_t24_ok: int = 0
    ah_identity_book_rows: int = 0
    leg_rows: int = 0
    leg_rows_t24: int = 0
    book_rows: int = 0
    jc_linked_total: int = 0
    jc_abs1: int = 0
    jc_world_joined: int = 0
    jc_fixture_missing: int = 0
    srct_identity_assert_failures: int = 0
    jc_settlement_agree: int = 0
    jc_settlement_disagree: int = 0
    jc_settlement_undetermined: int = 0
    jc_settlement_no_result: int = 0
    close_line_matches: dict[str, int] = field(default_factory=dict)
    jc_bronze_counts: dict[str, int] = field(default_factory=dict)
    # F1 回归门读数（逐腿事件同向：corr(π_AH 腿, π_1x2 腿)>0；客腿漏取补≈−0.91 必红）
    corr_leg_home: float | None = None
    corr_leg_away: float | None = None
    # 季窗实况（F6：面实际季范围——1x2 面 1617 起部分覆盖、1718 起满季）
    face_season_min: str | None = None
    face_season_max: str | None = None


def analysis_ms() -> int:
    return int(ANALYSIS_DATE.timestamp() * 1000)


# ---------------------------------------------------------------- 数据装载（全程只读）


def connect_corpus(tmp_dir: Path) -> duckdb.DuckDBPyConnection:
    """语料桥只读连接（temp 目录指向 worktree——家目录树零写入）。"""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(CORPUS_DUCKDB, read_only=True)
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET memory_limit='24GB'")
    con.execute("SET threads=8")
    return con


def _kickoff_cte(analysis: int) -> str:
    return f"""
        k AS (
            SELECT sid, league, season, home_goals, away_goals,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
              AND home_goals IS NOT NULL AND away_goals IS NOT NULL
              AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {analysis}
        )
    """


def fetch_fixtures(
    con: duckdb.DuckDBPyConnection,
) -> tuple[dict[str, dict[str, Any]], int, int]:
    """已赛 universe（2627 排除只计数——零门零 p 监测，备案 §7）。"""
    rows = con.execute(
        f"""
        SELECT sid, league, season, home_goals, away_goals,
               epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
        FROM fixture_universe
        WHERE kickoff IS NOT NULL AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {analysis_ms()}
        """
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    n2627 = 0
    for sid, league, season, hg, ag, kms in rows:
        if str(season) == SEASON_2627:
            n2627 += 1
            continue
        out[str(sid)] = {
            "league": str(league),
            "season": str(season),
            "hg": int(hg),
            "ag": int(ag),
            "kms": int(kms),
        }
    return out, len(rows), n2627


def fetch_ah_anchors(
    con: duckdb.DuckDBPyConnection,
) -> dict[str, dict[str, dict[str, dict[str, float | None]]]]:
    """AH 双锚：per (sid, book) 各锚 (line, hw, aw)。

    published_at ≤ 锚界（含等于）按 (t, source_order) 后行胜——E-53 同式。
    返回 {sid: {anchor: {book: {line,hw,aw}}}}。
    """
    flt = "line := line, hw := home_water, aw := away_water"
    ordkey = "struct_pack(t := tms, so := source_order)"
    bounds = ",\n".join(
        f"arg_max(struct_pack({flt}), {ordkey}) FILTER (WHERE tms <= kms - {-off}) AS a_{name}"
        for name, off in ANCHORS
    )
    sql = f"""
        WITH {_kickoff_cte(analysis_ms())}, ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms,
                   e.source_order, e.line, e.home_water, e.away_water
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = 'ah' AND e.published_at IS NOT NULL
        )
        SELECT sid, bookmaker_id,
               {bounds}
        FROM ev GROUP BY sid, bookmaker_id, kms
    """  # noqa: S608 — 常量插值仅锚偏移/分析日截线，无用户输入
    out: dict[str, dict[str, dict[str, dict[str, float | None]]]] = {}
    for sid, book, *anchors in con.execute(sql).fetchall():
        per = out.setdefault(str(sid), {name: {} for name, _ in ANCHORS})
        for (name, _), a in zip(ANCHORS, anchors, strict=True):
            if a is not None:
                per[name][str(book)] = {
                    "line": None if a["line"] is None else float(a["line"]),
                    "hw": None if a["hw"] is None else float(a["hw"]),
                    "aw": None if a["aw"] is None else float(a["aw"]),
                }
    return out


def resolve_top8(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """top-8 书名 → bookmaker_id（close_alignment._resolve_books 同式，fail-loud）。"""
    rows = con.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = '1x2'"
    ).fetchall()
    by_name: dict[str, list[str]] = {}
    for name, book_id in rows:
        if name is not None:
            by_name.setdefault(str(name), []).append(str(book_id))
    resolved: dict[str, str] = {}
    for name in TOP8_BOOK_NAMES:
        hits = by_name.get(name, [])
        if len(hits) != 1:
            msg = f"top-8 书解析失败：{name} → {hits}（歧义/未命中=fail-loud）"
            raise RuntimeError(msg)
        resolved[name] = hits[0]
    return resolved


def fetch_1x2_anchors(
    con: duckdb.DuckDBPyConnection, book_ids: list[str]
) -> dict[str, dict[str, dict[str, tuple[float, float, float]]]]:
    """1x2 top-8 双锚：per (sid, book) 各锚 (h,d,a) 三元组。"""
    flt = "h := odds_home, d := odds_draw, a := odds_away"
    ordkey = "struct_pack(t := tms, so := source_order)"
    bounds = ",\n".join(
        f"arg_max(struct_pack({flt}), {ordkey}) FILTER (WHERE tms <= kms - {-off}) AS a_{name}"
        for name, off in ANCHORS
    )
    sql = f"""
        WITH {_kickoff_cte(analysis_ms())}, ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms,
                   e.source_order, e.odds_home, e.odds_draw, e.odds_away
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = '1x2' AND e.published_at IS NOT NULL
              AND e.bookmaker_id IN (SELECT unnest(?))
        )
        SELECT sid, bookmaker_id,
               {bounds}
        FROM ev GROUP BY sid, bookmaker_id, kms
    """  # noqa: S608 — 常量插值同上；书清单=模块常量解析
    out: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
    for sid, book, *anchors in con.execute(sql, [book_ids]).fetchall():
        per = out.setdefault(str(sid), {name: {} for name, _ in ANCHORS})
        for (name, _), a in zip(ANCHORS, anchors, strict=True):
            if a is not None and None not in (a["h"], a["d"], a["a"]):
                per[name][str(book)] = (float(a["h"]), float(a["d"]), float(a["a"]))
    return out


# ---------------------------------------------------------------- JC 面（bronze 直读 + 桥借读）


def load_bridge() -> dict[str, dict[str, Any]]:
    """票 06 身份桥：jc_match_id → {sid, league, season, score_check}（linked 全集）。"""
    rconn = sqlite3.connect(f"file:{BRIDGE_DB}?mode=ro", uri=True)
    try:
        rows = rconn.execute(
            """
            SELECT jc_match_id, sid, league_srct, season, score_check
            FROM jc_srct_identity WHERE status = 'linked'
            """
        ).fetchall()
    finally:
        rconn.close()
    return {
        str(jc_id): {
            "sid": str(sid),
            "league": str(league),
            "season": str(season),
            "score_check": str(sc) if sc is not None else None,
        }
        for jc_id, sid, league, season, sc in rows
    }


def _last_odds(entries: list[dict[str, Any]]) -> tuple[float, float, float] | None:
    """JC 变价列表末笔 (h,d,a) 十进价（缺腿/非有限/哨兵 → None）。"""
    if not entries:
        return None
    e = entries[-1]
    try:
        h, d, a = float(e["h"]), float(e["d"]), float(e["a"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(x) and x > 1.0 for x in (h, d, a)):
        return None
    return (h, d, a)


def _jc_goal_line(entries: list[dict[str, Any]]) -> int | None:
    """hhad 让球线（逐场恒定已实证；异常多变 → None 防御留痕）。"""
    gls = {e.get("goalLine") for e in entries}
    if len(gls) != 1:
        return None
    raw = next(iter(gls))
    try:
        return int(str(raw))
    except (TypeError, ValueError):
        return None


def _jc_hhad_settled(match_results: list[dict[str, Any]]) -> str | None:
    """matchResultList 的 HHAD 开奖组合（H/D/A；缺席 → None）。"""
    for r in match_results or []:
        if str(r.get("code")) == "HHAD":
            comb = str(r.get("combination") or "")
            if comb in ("H", "D", "A"):
                return comb
            return None
    return None


def stream_jc_face(
    bridge: dict[str, dict[str, Any]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """JC bronze 单遍流读 → |goalLine|=1 恒等面原料。

    返回 ({(jc_match_id, leg): row}, 计数账)。leg: "home"=L+1 主胜、
    "away"=L−1 负（had 并集等价腿）。HHAD 开奖组合随行（goalLine 语义
    实证核验用——report-only，不作准入键）。
    """
    face: dict[tuple[str, str], dict[str, Any]] = {}
    acc = {
        "bronze_records": 0,
        "bridge_joined": 0,
        "season_excluded_2627": 0,
        "hhad_absent": 0,
        "hhad_other_line": 0,
        "had_missing": 0,
        "odds_invalid": 0,
    }
    with open(JC_BRONZE, "rb") as fh:
        with gzip.open(fh, mode="rt", encoding="utf-8") as uz:
            for line in uz:
                line = line.strip()
                if not line:
                    continue
                acc["bronze_records"] += 1
                rec = json.loads(line)
                jc_id = str(rec.get("sid"))
                meta = bridge.get(jc_id)
                if meta is None:
                    continue
                acc["bridge_joined"] += 1
                if meta["season"] > SEASON_MAX:
                    acc["season_excluded_2627"] += 1
                    continue
                payload = rec.get("payload") or {}
                odds = payload.get("oddsHistory") or {}
                hhad = odds.get("hhadList") or []
                had = odds.get("hadList") or []
                if not hhad:
                    acc["hhad_absent"] += 1
                    continue
                gl = _jc_goal_line(hhad)
                if gl is None or abs(gl) != 1:
                    acc["hhad_other_line"] += 1
                    continue
                leg = "home" if gl == 1 else "away"
                had_odds = _last_odds(had)
                hhad_odds = _last_odds(hhad)
                if had_odds is None:
                    acc["had_missing"] += 1
                    continue
                if hhad_odds is None:
                    acc["odds_invalid"] += 1
                    continue
                d3h = devig3(*had_odds)
                d3a = devig3(*hhad_odds)
                if d3h is None or d3a is None:
                    acc["odds_invalid"] += 1
                    continue
                idx_u = jc_union_idx(gl, leg)
                idx_l = jc_hhad_leg_idx(gl, leg)
                assert idx_u is not None and idx_l is not None  # |L|=1 恒等腿（构造保证）
                d_jc = d3a[idx_l] - (d3h[idx_u[0]] + d3h[idx_u[1]])
                face[(jc_id, leg)] = {
                    "sid": meta["sid"],
                    "league": meta["league"],
                    "season": meta["season"],
                    "score_check": meta["score_check"],
                    "goal_line": gl,
                    "d_jc": d_jc,
                    "hhad_settled": _jc_hhad_settled(
                        payload.get("matchResultList") or []
                    ),
                }
    return face, acc


# ---------------------------------------------------------------- 面装配


def assemble(
    tmp_dir: Path,
) -> tuple[list[LegRow], list[BookRow], list[JcRow], dict[str, Any]]:
    """装配三面（市场腿/逐书/JC）+ 装配账。

    恒等面核验两层（F5 口径）：srct 侧=线符号约定自检（同源同式，防
    约定回归）；**独立源对账**=JC 侧 HHAD 开奖组合 vs srct 比分推导的
    同结算事件（goalLine 语义实证）。逐腿事件同向门（corr>0）由
    01_coverage 对 corr_leg_* fail-loud（F1 回归绊线）。违例>0=停上报。
    """
    con = connect_corpus(tmp_dir)
    try:
        fixtures, universe_rows, n2627 = fetch_fixtures(con)
        resolved = resolve_top8(con)
        ah = fetch_ah_anchors(con)
        x2 = fetch_1x2_anchors(con, list(resolved.values()))
    finally:
        con.close()
    acc = AssemblyAccount()
    acc.universe_settled_all = universe_rows
    acc.season_excluded_2627 = n2627
    acc.face_settled = len(fixtures)

    leg_rows: list[LegRow] = []
    book_rows: list[BookRow] = []
    dc_by_sid: dict[tuple[str, str], tuple[float, float, int]] = {}  # (sid, jc_leg)
    line_match_counts: dict[str, int] = {}

    def x2_probs(
        triples: list[tuple[float, float, float]],
    ) -> tuple[tuple[float, float, float], int] | None:
        """逐书 devig3 → 逐向中位概率（地板 ≥5；备案 §1）。"""
        probs = [p for t in triples if (p := devig3(*t)) is not None]
        if len(probs) < CONSENSUS_MIN_BOOKS_1X2:
            return None
        meds = tuple(
            median_plain([p[i] for p in probs]) for i in range(3)  # type: ignore[arg-type]
        )
        return meds, len(probs)  # type: ignore[return-value]

    for sid, fix in fixtures.items():
        ahs = ah.get(sid)
        x2s = x2.get(sid)
        if ahs is None:
            acc.no_ah_stream += 1
            continue
        if x2s is None:
            acc.no_x2_stream += 1
            continue
        # 线符号约定自检（F5：srct 侧=正线主让约定的逐场自检——同源比分
        # 同式互证，**非**独立对账；独立源对账=JC 侧 HHAD 开奖组合 vs
        # srct 比分事件（下方 jc_settlement_*），作真正的恒等面核验）
        for line, legname, expect in (
            (0.5, "home", 1 if fix["hg"] > fix["ag"] else 0),
            (-0.5, "away", 1 if fix["ag"] > fix["hg"] else 0),
        ):
            if leg_outcome(line, legname, fix["hg"], fix["ag"]) != expect:
                acc.srct_identity_assert_failures += 1
        cons_close = x2_probs(list(x2s["close"].values()))
        if cons_close is None:
            acc.no_x2_consensus += 1
            continue
        acc.x2_consensus_ok += 1
        cons_t24 = x2_probs(list(x2s["t24h"].values()))
        if cons_t24 is not None:
            acc.x2_consensus_t24_ok += 1

        # 收盘线场量（任意 1 书在场即计 1 场；恒等+混合线，覆盖账）
        close_line_keys = {
            f"{v['line']:+.2f}"
            for v in ahs["close"].values()
            if v["line"] is not None and on_quarter_ladder(v["line"])
        }
        for key in close_line_keys:
            line_match_counts[key] = line_match_counts.get(key, 0) + 1

        # AH 恒等线市场腿原料（收盘）：{line: [(book, π_home_cover)]}
        pi_by_line: dict[float, list[tuple[str, float]]] = {}
        for book, v in ahs["close"].items():
            ln = v["line"]
            if ln is None or not on_half_ladder(ln):
                continue
            p = devig_binary(v["hw"] or 0.0, v["aw"] or 0.0)
            if p is None or not 0.0 < p < 1.0:
                continue
            pi_by_line.setdefault(ln, []).append((book, p))
            if ln in IDENTITY_LINES_SRCT:
                acc.ah_identity_book_rows += 1

        def market_leg(line: float) -> tuple[float | None, int]:
            rows_ = pi_by_line.get(line)
            if not rows_ or len(rows_) < AH_MARKET_MIN_BOOKS:
                return None, len(rows_ or [])
            return median_plain([p for _, p in rows_]), len(rows_)

        # 主腿面：+0.5 home（≡1x2 主胜）；客腿面：−0.5 away（≡1x2 客胜）
        for line, legname, x2_idx in ((0.5, "home", 0), (-0.5, "away", 2)):
            med, n_ah = market_leg(line)
            if med is None:
                continue
            y = 1 if outcome_1x2(fix["hg"], fix["ag"]) == (0 if legname == "home" else 2) else 0
            pi_x2 = cons_close[0][x2_idx]
            pi_leg = leg_prob(legname, med)  # F1：客腿取补（devig=主队覆盖概率）
            row = LegRow(
                sid=sid, league=fix["league"], season=fix["season"], kms=fix["kms"],
                line=line, leg=legname, y=y, outcome=outcome_1x2(fix["hg"], fix["ag"]),
                q3=cons_close[0],
                pi_ah_close=pi_leg, pi_x2_close=pi_x2,
                n_ah_close=n_ah, n_x2_close=cons_close[1],
            )
            # X4 世界对照腿（同报价反侧双机会，leg_prob 同口径）：+0.5 面 →
            # 客腿（服务 JC L=−1 负行，并集 π_D+π_A）；−0.5 面 → 主腿（服务
            # L=+1 主胜行，并集 π_H+π_D）。jc_hhad_equiv 同映射（测试钉）。
            if line == 0.5:
                row.pi_dc = leg_prob("away", med)
                row.pi_x2_dc = cons_close[0][1] + cons_close[0][2]
                dc_by_sid[(sid, "away")] = (row.pi_dc, row.pi_x2_dc, n_ah)
            else:
                row.pi_dc = leg_prob("home", med)
                row.pi_x2_dc = cons_close[0][0] + cons_close[0][1]
                dc_by_sid[(sid, "home")] = (row.pi_dc, row.pi_x2_dc, n_ah)
            row.n_dc = n_ah
            # H-X2 固定面板双锚（AH：恒等线两锚均在场；1x2：两锚均有效）
            if cons_t24 is not None:
                panel_t24: list[float] = []
                panel_close: list[float] = []
                for book, v in ahs["close"].items():
                    if v["line"] != line:
                        continue
                    t = ahs["t24h"].get(book)
                    if t is None or t["line"] != line:
                        continue
                    pc = devig_binary(v["hw"] or 0.0, v["aw"] or 0.0)
                    pt = devig_binary(t["hw"] or 0.0, t["aw"] or 0.0)
                    if pc is None or pt is None:
                        continue
                    panel_close.append(leg_prob(legname, pc))
                    panel_t24.append(leg_prob(legname, pt))
                x2_panel_books = [
                    b
                    for b, t in x2s["t24h"].items()
                    if b in x2s["close"]
                    and devig3(*x2s["close"][b]) is not None
                    and devig3(*t) is not None
                ]
                if len(panel_t24) >= AH_MARKET_MIN_BOOKS and len(x2_panel_books) >= CONSENSUS_MIN_BOOKS_1X2:
                    fp_t24 = x2_probs([x2s["t24h"][b] for b in x2_panel_books])
                    fp_close = x2_probs([x2s["close"][b] for b in x2_panel_books])
                    assert fp_t24 is not None and fp_close is not None
                    med_t = median_plain(panel_t24)
                    med_c = median_plain(panel_close)
                    if med_t is not None and med_c is not None:
                        row.pi_ah_t24 = med_t
                        row.pi_ah_close_fp = med_c
                        row.pi_x2_t24 = fp_t24[0][x2_idx]
                        row.pi_x2_close_fp = fp_close[0][x2_idx]
                        row.n_ah_t24 = len(panel_t24)
                        row.n_x2_t24 = len(x2_panel_books)
                        acc.leg_rows_t24 += 1
            leg_rows.append(row)
            # 逐书行（同面同线；X1 共报/X3 风格面）——med_ah 同取补（F1）
            for book, p in pi_by_line.get(line, []):
                pi_b = leg_prob(legname, p)
                book_rows.append(
                    BookRow(
                        sid=sid, book=book, league=fix["league"], season=fix["season"],
                        kms=fix["kms"], line=line, leg=legname, y=y,
                        pi_b=pi_b, med_ah=pi_leg, d_b=pi_b - pi_x2,
                    )
                )
            acc.leg_rows += 1

    # —— JC 面（H-X4）——
    bridge = load_bridge()
    acc.jc_linked_total = len(bridge)
    jc_face, jc_acc = stream_jc_face(bridge)
    acc.jc_bronze_counts = jc_acc
    jc_rows: list[JcRow] = []
    for (jc_id, leg), row in sorted(jc_face.items()):
        acc.jc_abs1 += 1
        fix = fixtures.get(row["sid"])
        y_leg: int | None = None
        if fix is not None:
            # L=+1 主胜 ≡ {主胜∪平}；L=−1 负 ≡ {平∪客胜}
            if leg == "home":
                y_leg = 1 if fix["hg"] >= fix["ag"] else 0
            else:
                y_leg = 1 if fix["ag"] >= fix["hg"] else 0
        else:
            acc.jc_fixture_missing += 1
        # HHAD 开奖组合 vs 事件（实证核验 report-only：999 占位/改判=透镜不作门）
        settled = row["hhad_settled"]
        if settled is None or y_leg is None:
            acc.jc_settlement_no_result += 1
        else:
            expected: str | tuple[str, str] = jc_expected_settled(leg, y_leg)
            ok = settled == expected if isinstance(expected, str) else settled in expected
            if ok:
                acc.jc_settlement_agree += 1
            else:
                acc.jc_settlement_disagree += 1
        # 世界对照（X4 恒等事件：d_sharp=π_dc−π_x2_dc；按 JC 腿别取对照）
        dc = dc_by_sid.get((row["sid"], leg))
        d_sharp = None if dc is None else dc[0] - dc[1]
        jc_rows.append(
            JcRow(
                sid=row["sid"], jc_match_id=jc_id, league=row["league"],
                season=row["season"], goal_line=row["goal_line"], leg=leg,
                d_jc=row["d_jc"], d_sharp=d_sharp, score_check=row["score_check"],
                y_leg=y_leg,
            )
        )
        if dc is not None:
            acc.jc_world_joined += 1

    # F1 回归门读数 + 季窗实况（F6）
    acc.corr_leg_home = pearson_corr(
        [r.pi_ah_close for r in leg_rows if r.leg == "home"],
        [r.pi_x2_close for r in leg_rows if r.leg == "home"],
    )
    acc.corr_leg_away = pearson_corr(
        [r.pi_ah_close for r in leg_rows if r.leg == "away"],
        [r.pi_x2_close for r in leg_rows if r.leg == "away"],
    )
    face_seasons = {r.season for r in leg_rows}
    acc.face_season_min = min(face_seasons) if face_seasons else None
    acc.face_season_max = max(face_seasons) if face_seasons else None

    account = acc.__dict__.copy()
    account["close_line_matches"] = line_match_counts
    return leg_rows, book_rows, jc_rows, account
