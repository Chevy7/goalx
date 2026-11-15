#!/usr/bin/env python3
"""票 17（feature-mining）· E-52 书商分歧族——冻结协议单次历史回放分析脚本。

圣经（逐字执行、零协议改动）：prereg
``docs/plans/feature-mining-20261115/research/10-bookmaker-divergence-prereg-draft.md``
§0–§6 + §9 冻结裁决（2026-11-15，十二项全按草案推荐落定）。本脚本是
冻结设计的实现；判据/门槛/窗口零改动，任何与 §1–§6 的偏差=立即停止上报。

执行序（§0.3 fail-loud 复现门为读数前置）：

1. 复现门：重建面 ``coverage_account`` 金值逐位对账（face 行数 8.47M 级、
   top-8×14 最小格覆盖 ≥0.987、invalid_odds_rows=64、边界组恰等 kickoff
   20,941 对）+ §1.5 恒等式内检（Σ_o d≡0 逐场逐书、two-way 分解可逆）。
2. 供给/覆盖账（§3.2 执行票逐格钉 n，落 ``supply_cells.csv``）+ §8-5
   放行的一次性功效读数（s_d/s_LL/κ/ICC——**只入功效不入判据**）。
3. 三窗 5/2/2 单次回放（§3.1 一读不回头，两段式 holdout：验证窗读数与
   gate 判定先行落盘、确认窗仅对幸存者读一次——E-40 §4.2 形态）：
   H-D1 发现（|t|>3 名义+≥4/5 季同号）→验证（冻结方向单侧 BH q=0.05+
   两季同号硬条件）→确认（z>2+同号）；H-D2 条件信息（E-40 仪器同款
   条件化门，m=1）；H-D3 本地优势 A1 主判（索引族英系三书×英超英冠
   m=6；全格 top-8×14 m=112 敏感性）；H-D4 已裁推迟⑥族不跑（§9-⑦）。
4. 敏感性臂（只报不判）：Shin 去水归一（E-45 触发条款式双读——主锚结论
   以简单归一为准）；边界组排除（恰等 kickoff 行剔除，§0.2-4）；Pinnacle
   微偏自检（§1.5，只报数不设门）。
5. 2627 进行季：主判排除、零门零 p，仅供给计数转监测（§9-⑧）。

实现约定备案（prereg 显式未钉死处的选择，逐条；均不动门槛/窗口/判据）：

1. **two-way 分解**=对格均值的无权重分解 ``ε̂=d̄_bl−d̄_b.−d̄_.l+d̄_..``
   （8 书×14 联赛格面，逐窗/逐季重算——§1.2「closed-form 可逆」的标准
   读法；ε̂ 同时是行级 d 的线性对照 Σcᵣdᵣ，两算路互为内检，lesson #31）。
2. **聚类口径**：搜索窗 t=ε̂/SE（季聚类 CR1 三明治，G/(G−1) 修正）；
   验证/确认窗 z=ε̂/SE（场聚类——同场跨书行共享赛果与共识结构，
   §1.3「场级 robust SE」；正态单侧 p）。方向持续性（≥4/5 季同号、验证
   窗两季同号硬条件）用逐季重算分解的 ε̂ 与发现窗 ε̂ 同号判定。
3. **H-D2 条件化形式**（§2「冻结方向的 ε 与/或 d」Latitude 取 d=签约
   偏差向量逐行值——含 ε 的格级常数信息+场级变差，m=1 池化）：
   ``q'_o ∝ p̄^LOO_o·exp(λ·z_o(d))``，z=搜索窗逐方向均值/SD 冻结
   （E-40 Standardizer 同构；常数=搜索窗**全窗**口径，CV 折内不逐折重算
   ——仿射常数不改 λ 间损失排序，现值 CV 单调下 λ* 不受影响）；
   λ 网格 {0.05,0.10,0.20}=E-40 冻结网格，
   搜索窗内逐季向前 CV 选 λ*（并列取更小——E-40 备案同款），验证/确认
   冻结沿用。主判=池化配对 ΔLL=LL(LOO 共识)−LL(共识+偏差)（正=改善）
   单侧、场聚类 SE（§3.3-F2 单元=(场,书)对按场聚类）；共报 plain t
   （E-40 主形式）/DM(滞后 1)/RPS 差/MDE₈₀=2.802·SE（E-40 §5.1 口径）。
4. **轮级单家族**（§4.1）：同轮全部 gated p（F1 候选+F2 一条+F3 索引
   6 格）并入单家族 BH 双分母（``bh_with_supply_filter``；供给指标=
   验证窗格 n，地板 200=EM-1 逐字；no-show p=1.0 入族；p 改写探针随车）。
   全格 112 敏感性族单独报不并入。确认窗幸存者 z>2 不再入 BH（EM-1/
   路线 A 形态）。RW/BH 双报口径照 ``evaluation/multiple_testing.py``
   （BH 双分母 m_full/m_filtered）。
5. **F3 格统计**=格内配对 LL 差（LL_b−LL_LOOcons）单样本 t（每场一对，
   场聚类≡plain t），单侧 H1 mean<0；确认窗幸存者 z<−2 且均值同号。
   §2「全格 top-8×14×主方向」读法：A1 为分布级统计（对实现赛果的整三向
   log-loss），方向维在 A1 内自然坍缩为一读——m=112=8 书×14 联赛各一检验。
6. **敏感性臂**=冻结协议在替换归一/替换面下的整体重读（臂内 λ* 在臂
   自身搜索窗重选——选择只用搜索窗数据，无前视；臂同样两段式：确认窗
   只对臂幸存者读）。

用法：``uv run python docs/plans/feature-mining-20261115/research/17-e52-replay/replay.py
[--db data/goalx-research-fm17.db] [--reports-dir docs/plans/feature-mining-20261115/reports]``
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data import close_alignment as ca  # noqa: E402
from goalx_backend.data.corpus_duckdb import corpus_duckdb_path  # noqa: E402
from goalx_backend.evaluation.multiple_testing import (  # noqa: E402
    Candidate,
    DualDenominatorBH,
    bh_with_supply_filter,
)

# ---------------------------------------------------------------------------
# 冻结常量（prereg §1–§5 逐字；不得调整）
# ---------------------------------------------------------------------------

#: 三窗切分（§3.1；1617 断档与 2627 进行季排除，§9-⑧）
SEARCH_SEASONS: tuple[str, ...] = ("2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
VAL_SEASONS: tuple[str, ...] = ("2022-23", "2023-24")
CONF_SEASONS: tuple[str, ...] = ("2024-25", "2025-26")
WINDOW_SEASONS = {
    "search": SEARCH_SEASONS,
    "validation": VAL_SEASONS,
    "confirmation": CONF_SEASONS,
}
ALL_SEASONS: tuple[str, ...] = SEARCH_SEASONS + VAL_SEASONS + CONF_SEASONS
SEASON_2627 = "2026-27"

#: 读数日（§0.2-2 已赛自筛：kickoff 早于分析日）
ANALYSIS_DATE_ISO = "2026-11-15T00:00:00.000+00:00"

#: 门槛（§9-⑨ 冻结逐字）
DISCOVERY_T_GATE = 3.0  # 发现 |t|>3（名义；格内方向×3 内部校正见 §1.3）
PERSIST_MIN, PERSIST_OF = 4, 5  # 搜索窗 ≥4/5 季同号
BH_ALPHA = 0.05  # 验证窗 BH q=0.05
CONFIRM_Z_GATE = 2.0  # 确认窗单侧 z>2 且同号（EM-1 语义）
SUPPLY_FLOOR = {"search": 200, "validation": 200, "confirmation": 100}  # EM-1 逐字（场）
CONSENSUS_MIN_BOOKS = 5  # §1.1 共识可用性地板（场内有效书 ≥5）
MDE80_K = 2.802  # MDE₈₀ 系数（E-40/E-05 判读口径逐字沿用）
E05_REFERENCE_NATS = 0.0087  # E-05 Δlog-loss 同族参照（§3.3 判读口径）
RHO_BAND: tuple[float, ...] = (0.005, 0.02, 0.05)  # §9-④ ρ 情景带（E-23 锚）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # E-40 冻结网格（H-D2 λ）

#: H-D3 索引族（§2：corpus 内唯一有本地先验的映射，m=6）
INDEX_BOOKS: tuple[str, ...] = ("Bet 365", "William Hill", "Ladbrokes")
INDEX_LEAGUES: tuple[str, ...] = ("英超", "英冠")

#: 复现门金值（§0.3；票 05 面金值——重建面逐位对账）
GOLD_FACE_ROWS = 8_470_926  # 8.47M 级（本重建面钉值）
GOLD_FACE_ROWS_TOL = 50_000  # 「级」容差（语料前向生长护栏；超差=停）
GOLD_INVALID_ODDS_ROWS = 64
GOLD_BOUNDARY_ROWS = 20_941
GOLD_MIN_CELL_COVERAGE = 0.987
GOLD_N_LEAGUES = 14

DIRECTIONS = ("H", "D", "A")
N_BOOKS = len(ca.TOP8_BOOK_NAMES)
N_LEAGUES = GOLD_N_LEAGUES
N_CELLS = N_BOOKS * N_LEAGUES
IDENT_TOL = 1e-10  # Σ_o d≡0 浮点容差（概率单位）
_STREAM_BATCH = 500_000
_SHIN_BISECT_ITERS = 100  # 向量二分迭代（z 精度 ≪1e-12，确定性）


# ---------------------------------------------------------------------------
# 纯函数缝（单测面）
# ---------------------------------------------------------------------------


def shin_probs(h: np.ndarray, d: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Shin 去水（向量化；E-40 run_route_a.shin_probs 同式——二分解 z）。

    p_i=(√(z²+4(1−z)·r_i²/Σr)−z)/(2(1−z))，r_i=1/o_i 原始隐含概率
    （E-40 实现 ``r*r/total`` 逐字——平方项在原始隐含概率上）；z 由
    Σp=1 二分解出。无 overround（Σ1/o≤1）退化为简单归一（与主锚连续）。
    """
    raw = np.stack([1.0 / h, 1.0 / d, 1.0 / a], axis=1)
    total = raw.sum(axis=1)
    out = np.empty_like(raw)
    flat = total <= 1.0 + 1e-12
    if flat.any():
        out[flat] = raw[flat] / total[flat, None]
    act = ~flat
    if act.any():
        r = raw[act]
        tot = total[act, None]
        term = r * r / tot

        def probs_at(z: np.ndarray) -> np.ndarray:
            zz = z[:, None]
            return (np.sqrt(zz * zz + 4.0 * (1.0 - zz) * term) - zz) / (2.0 * (1.0 - zz))

        lo = np.zeros(r.shape[0])
        hi = np.full(r.shape[0], 0.9999)
        for _ in range(_SHIN_BISECT_ITERS):
            mid = (lo + hi) / 2.0
            over = probs_at(mid).sum(axis=1) > 1.0
            lo = np.where(over, mid, lo)
            hi = np.where(over, hi, mid)
        probs = probs_at((lo + hi) / 2.0)
        out[act] = probs / probs.sum(axis=1, keepdims=True)
    return out


def two_way_interaction(cell_means: np.ndarray) -> np.ndarray:
    """无权重 two-way 均值分解交互项（§1.2；closed-form 可逆）。"""
    return (
        cell_means
        - cell_means.mean(axis=1, keepdims=True)
        - cell_means.mean(axis=0, keepdims=True)
        + cell_means.mean()
    )


def contrast_weights(book_idx: int, league_idx: int, n_books: int, n_leagues: int) -> np.ndarray:
    """ε̂ 线性对照的格权重矩阵 w（ε̂_target=Σ_bl w_bl·d̄_bl）。"""
    w = np.full((n_books, n_leagues), 1.0 / (n_books * n_leagues))
    w[book_idx, :] -= 1.0 / n_leagues
    w[:, league_idx] -= 1.0 / n_books
    w[book_idx, league_idx] += 1.0
    return w


#: 112 目标格 × 112 源格 对照权重矩阵（行 t=contrast_weights(t).ravel()）
W_MATRIX: np.ndarray = np.vstack(
    [
        contrast_weights(b, l, N_BOOKS, N_LEAGUES).ravel()
        for b in range(N_BOOKS)
        for l in range(N_LEAGUES)
    ]
)


def eps_stats(
    vals: np.ndarray, cells: np.ndarray, clusters: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """112 格 (ε̂, SE, t/z)——聚类粒度由 clusters 标签决定（备案 §2）。

    ε̂ 双算路互检：two_way_interaction(格均值) ≡ W_MATRIX@格均值（恒等式
    内检，lesson #31）。SE=CR1 聚类三明治（G/(G−1) 小样本修正）。
    """
    cnts = np.bincount(cells, minlength=N_CELLS)
    if np.any(cnts == 0):
        raise SystemExit(
            f"分析面有 {int(np.count_nonzero(cnts == 0))} 空格——供给账异常，停止上报"
        )
    means = np.bincount(cells, weights=vals, minlength=N_CELLS) / cnts
    eps = two_way_interaction(means.reshape(N_BOOKS, N_LEAGUES)).ravel()
    if not np.allclose(W_MATRIX @ means, eps, atol=1e-12, rtol=0.0):
        raise SystemExit("ε̂ 双算路不一致（分解恒等式内检失败）")
    labels, inv = np.unique(clusters, return_inverse=True)
    g = labels.size
    if g < 2:
        raise SystemExit("聚类数 <2——SE 不可算，停止上报")
    resid = vals - means[cells]
    r_mat = np.zeros((N_CELLS, g))
    np.add.at(r_mat, (cells, inv), resid / cnts[cells])
    agg = W_MATRIX @ r_mat  # (112 目标格, G)
    se = np.sqrt(np.einsum("tg,tg->t", agg, agg) * g / (g - 1))
    return eps, se, eps / se


def per_season_eps(
    vals: np.ndarray, cells: np.ndarray, seasons: np.ndarray
) -> np.ndarray:
    """逐季重算分解的 ε̂（seasons×112；同号判定用——备案 §2）。"""
    uniq = np.unique(seasons)
    rows = np.zeros((uniq.size, N_CELLS))
    for si, season in enumerate(uniq):
        sel = seasons == season
        cnts = np.bincount(cells[sel], minlength=N_CELLS)
        if np.any(cnts == 0):
            raise SystemExit(f"季 {season} 有空格——供给账异常，停止上报")
        sums = np.bincount(cells[sel], weights=vals[sel], minlength=N_CELLS)
        rows[si] = two_way_interaction((sums / cnts).reshape(N_BOOKS, N_LEAGUES)).ravel()
    return rows


def one_sided_p(stat: float, sign: int) -> float:
    """冻结方向单侧 p（sign=+1：H1 ε>0；sign=−1：H1 ε<0）。"""
    return float(stats.norm.sf(sign * stat))


def cond_probs(log_baseline: np.ndarray, z_feat: np.ndarray, lam: float) -> np.ndarray:
    """H-D2 条件化概率 q'_o ∝ p̄_o·exp(λ·z_o)（log-odds 线性移位后归一）。"""
    lg = log_baseline + lam * z_feat
    lg = lg - lg.max(axis=1, keepdims=True)
    ex = np.exp(lg)
    return ex / ex.sum(axis=1, keepdims=True)


def clustered_mean_reading(delta: np.ndarray, clusters: np.ndarray) -> dict[str, Any]:
    """均值+聚类 SE+单侧 z（H-D2 主判统计；H1 mean>0；CR1 修正）。"""
    labels, inv = np.unique(clusters, return_inverse=True)
    g = labels.size
    if g < 2 or delta.size < 2:
        raise SystemExit("H-D2 面聚类不足——停止上报")
    mean = float(delta.mean())
    agg = np.bincount(inv, weights=delta - mean)
    se = math.sqrt(float(np.dot(agg, agg)) * g / (g - 1)) / delta.size
    z = mean / se
    return {
        "n": int(delta.size),
        "n_clusters": int(g),
        "mean": mean,
        "se_cl": se,
        "z": z,
        "p_cl": one_sided_p(z, 1),
    }


def dm1_reading(delta: np.ndarray) -> dict[str, Any]:
    """DM(滞后 1) 共报（E-40 paired_reading 同式；正=改善方向）。"""
    n = delta.size
    mean = float(delta.mean())
    e = delta - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm <= 0.0:
        return {"dm": None, "p_dm": 1.0}
    dm = mean / math.sqrt(var_dm)
    return {"dm": dm, "p_dm": float(stats.norm.sf(dm))}


def rps_mean(prob: np.ndarray, outcome: np.ndarray) -> float:
    """逐行 RPS 均值（E-40 rps_vec 同式，共报口径）。"""
    ch = prob[:, 0]
    cd = prob[:, 0] + prob[:, 1]
    oh = (outcome == 0).astype(float)
    od = (outcome <= 1).astype(float)
    return float(np.mean(0.5 * ((ch - oh) ** 2 + (cd - od) ** 2)))


def plain_t_reading(delta: np.ndarray) -> dict[str, Any]:
    """plain 配对 t（E-40 主判形式，此处共报；H1 mean>0）。"""
    n = delta.size
    mean = float(delta.mean())
    se = float(np.std(delta, ddof=1) / math.sqrt(n))
    if se == 0.0:
        return {"n": n, "mean": mean, "se": se, "t": None, "p_t": 1.0}
    t = mean / se
    return {"n": n, "mean": mean, "se": se, "t": t, "p_t": float(stats.t.sf(t, n - 1))}


def cell_ll_stats(
    delta: np.ndarray, cells: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """F3 格统计：格内 (n, mean, se, t)——每场一对，plain t。"""
    cnts = np.bincount(cells, minlength=N_CELLS)
    if np.any(cnts == 0):
        raise SystemExit("F3 面有空格——供给账异常，停止上报")
    means = np.bincount(cells, weights=delta, minlength=N_CELLS) / cnts
    ss = np.bincount(cells, weights=(delta - means[cells]) ** 2, minlength=N_CELLS)
    se = np.sqrt(ss / (cnts - 1) / cnts)
    # SE=0（格内配对差恒同的退化格）→ t 折 0（fail-closed；E-32 修订 C
    # 「不可计算者 p=1.0」同语义——退化格不得借零分母放大）
    with np.errstate(divide="ignore", invalid="ignore"):
        stat = np.where(se > 0, means / np.where(se > 0, se, 1.0), 0.0)
    return cnts, means, se, stat


def cell_sd(vals: np.ndarray, cells: np.ndarray) -> np.ndarray:
    """逐格 SD（向量化 bincount 二阶矩）。"""
    cnts = np.bincount(cells, minlength=N_CELLS)
    means = np.bincount(cells, weights=vals, minlength=N_CELLS) / cnts
    ss = np.bincount(cells, weights=(vals - means[cells]) ** 2, minlength=N_CELLS)
    return np.sqrt(ss / np.maximum(cnts - 1, 1))


def season_icc(vals: np.ndarray, cells: np.ndarray, seasons: np.ndarray) -> np.ndarray:
    """逐格单因素随机效应 ICC（季为簇；MoM 估计，E-23 修订 1 同式）。"""
    uniq, inv = np.unique(seasons, return_inverse=True)
    g = uniq.size
    out = np.zeros(N_CELLS)
    for cell in range(N_CELLS):
        sel = cells == cell
        v, s = vals[sel], inv[sel]
        n = int(v.size)
        sums = np.bincount(s, weights=v, minlength=g)
        cnts = np.bincount(s, minlength=g)
        with np.errstate(invalid="ignore", divide="ignore"):
            s_mean = sums / cnts
        gm = v.mean()
        msb = float(np.nansum(cnts * (s_mean - gm) ** 2) / (g - 1))
        msw = float(np.sum((v - s_mean[s]) ** 2) / (n - g))
        n0 = (n - float(np.sum(cnts**2)) / n) / (g - 1)
        denom = msb + (n0 - 1) * msw
        out[cell] = (msb - msw) / denom if denom > 0 else 0.0
    return out


def jsonify(obj: Any) -> Any:
    """numpy → JSON 安全类型（递归）。"""
    if isinstance(obj, dict):
        return {str(k): jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonify(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return jsonify(obj.tolist())
    return obj


# ---------------------------------------------------------------------------
# 数据装载（全程只读；§0.2 消费红线读侧自守）
# ---------------------------------------------------------------------------


@dataclass
class Panel:
    """分析面板：top-8 行 + 指定归一协议下的 (书概率, LOO 共识)。"""

    book_idx: np.ndarray
    league_idx: np.ndarray
    season_idx: np.ndarray
    cell_idx: np.ndarray
    match_code: np.ndarray
    kickoff: np.ndarray
    outcome: np.ndarray
    boundary: np.ndarray
    p: np.ndarray  # (n,3) 书去水归一概率
    loo: np.ndarray  # (n,3) LOO 共识（同协议）
    league_names: tuple[str, ...]
    label: str

    def d(self, direction: int) -> np.ndarray:
        """§1.1 偏差 d_{b,m,o}=p̂−p̄^LOO（概率单位）。"""
        return self.p[:, direction] - self.loo[:, direction]

    def window(self, name: str) -> np.ndarray:
        idx = [ALL_SEASONS.index(s) for s in WINDOW_SEASONS[name]]
        return np.isin(self.season_idx, idx)

    def league_of(self, cell: int) -> str:
        return self.league_names[cell % N_LEAGUES]

    def book_of(self, cell: int) -> str:
        return ca.TOP8_BOOK_NAMES[cell // N_LEAGUES]


def _kickoff_iso(ms: int) -> str:
    """epoch ms → UTC ISO（面 kickoff_utc 同格式；日界字符串比较用）。"""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class LoadedFace:
    """装载产物：面板 + 场级共识账 + 水印 + 2627 监测计数。"""

    main: Panel
    shin: Panel
    k_cnt: np.ndarray
    k_nb: np.ndarray
    s_nb: np.ndarray
    league_names: tuple[str, ...]
    watermark: str | None
    last_full_run_at: str | None
    monitor_2627: dict[str, Any]


def load_face(db_path: Path, duck_con: duckdb.DuckDBPyConnection) -> LoadedFace:
    """流式装载面（§0.2 红线自守：odds>1.0；已赛+分析日自筛；共识 ≥5 书）。

    共识=场内全部有效书（766 书面）去水归一概率均值；LOO 去自身；1617/
    2627 季不入面板（2627 零门零 p 监测计数）。Shin 面板同装载（E-45 臂）。
    """
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        state = rconn.execute(
            "SELECT watermark_observed_at, last_full_run_at FROM book_close_state WHERE id=1"
        ).fetchone()
        watermark = str(state[0]) if state else None
        last_full = str(state[1]) if state else None
        face_leagues = sorted(
            str(r[0]) for r in rconn.execute("SELECT DISTINCT league FROM book_close_alignment")
        )
        if len(face_leagues) != GOLD_N_LEAGUES:
            raise SystemExit(f"面联赛数 {len(face_leagues)} ≠ 金值 {GOLD_N_LEAGUES}")
        resolved, unmatched = ca._resolve_books(duck_con, ca.TOP8_BOOK_NAMES)
        if unmatched:
            raise SystemExit(f"top-8 书解析失败：{unmatched}")
        top8_ids = {resolved[name]: i for i, name in enumerate(ca.TOP8_BOOK_NAMES)}

        rows = duck_con.execute(
            """
            SELECT sid, season, home_goals, away_goals,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai')
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
              AND league IN (SELECT unnest(?))
            """,
            [list(ca.CORPUS_SCOPE_LEAGUES)],
        ).fetchall()
        elig: dict[str, tuple[int, int, int]] = {}  # sid -> (season_idx, outcome, kickoff_ms)
        for sid, season, hg, ag, kms in rows:
            if hg is None or ag is None:
                continue  # 已赛自筛（join 比分）
            if str(season) not in ALL_SEASONS:
                continue  # 1617 断档/2627 进行季不入面板（§3.1/§9-⑧）
            kms_i = int(kms)
            if _kickoff_iso(kms_i) >= ANALYSIS_DATE_ISO:
                continue  # kickoff 早于分析日（§0.2-2）
            outcome = 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2)
            elig[str(sid)] = (ALL_SEASONS.index(str(season)), outcome, kms_i)

        league_to_idx = {name: i for i, name in enumerate(face_leagues)}
        match_codes = sorted(elig)
        match_code_of = {sid: i for i, sid in enumerate(match_codes)}
        n_match = len(match_codes)
        k_cnt = np.zeros(n_match, dtype=np.int64)
        k_nb = np.zeros(n_match, dtype=np.int64)
        s_simple = np.zeros((n_match, 3))
        s_shin = np.zeros((n_match, 3))
        s_nb = np.zeros((n_match, 3))
        monitor_rows = 0
        monitor_sids: set[str] = set()

        keep: dict[str, list[Any]] = {
            k: []
            for k in ("book", "league", "season", "match", "kick", "outcome", "boundary", "ph", "phs")
        }

        cur = rconn.execute(
            """
            SELECT sid, bookmaker_id, league, season, kickoff_utc,
                   odds_home, odds_draw, odds_away, published_at
            FROM book_close_alignment
            """
        )
        while True:
            batch = cur.fetchmany(_STREAM_BATCH)
            if not batch:
                break
            oh = np.array([r[5] for r in batch], dtype=float)
            od = np.array([r[6] for r in batch], dtype=float)
            oa = np.array([r[7] for r in batch], dtype=float)
            valid = (oh > 1.0) & (od > 1.0) & (oa > 1.0)  # §0.2-1 价质过滤
            in26 = np.array([r[3] == SEASON_2627 for r in batch], dtype=bool)
            m26 = np.flatnonzero(in26 & valid)
            if m26.size:
                monitor_rows += int(m26.size)
                monitor_sids.update(str(batch[i][0]) for i in m26)
            vmask = np.array(
                [str(r[0]) in match_code_of for r in batch], dtype=bool
            ) & valid
            if not vmask.any():
                continue
            vsel = np.flatnonzero(vmask)
            mcode = np.array([match_code_of[str(batch[i][0])] for i in vsel], dtype=np.int64)
            boundary = np.array([batch[i][8] == batch[i][4] for i in vsel], dtype=bool)
            inv = np.stack([1.0 / oh[vsel], 1.0 / od[vsel], 1.0 / oa[vsel]], axis=1)
            ph = inv / inv.sum(axis=1, keepdims=True)  # §1.1 简单归一主锚
            phs = shin_probs(oh[vsel], od[vsel], oa[vsel])  # E-45 敏感性臂
            k_cnt += np.bincount(mcode, minlength=n_match)
            nb = ~boundary
            k_nb += np.bincount(mcode[nb], minlength=n_match)
            for j in range(3):
                s_simple[:, j] += np.bincount(mcode, weights=ph[:, j], minlength=n_match)
                s_shin[:, j] += np.bincount(mcode, weights=phs[:, j], minlength=n_match)
                s_nb[:, j] += np.bincount(mcode[nb], weights=ph[nb, j], minlength=n_match)
            bidx = np.array([top8_ids.get(str(batch[i][1]), -1) for i in vsel], dtype=np.int64)
            tmask = bidx >= 0
            if tmask.any():
                t = vsel[tmask]
                keep["book"].append(bidx[tmask])
                keep["league"].append(
                    np.array([league_to_idx[str(batch[i][2])] for i in t], dtype=np.int64)
                )
                keep["season"].append(
                    np.array([elig[str(batch[i][0])][0] for i in t], dtype=np.int64)
                )
                keep["match"].append(mcode[tmask])
                keep["kick"].append(
                    np.array([elig[str(batch[i][0])][2] for i in t], dtype=np.int64)
                )
                keep["outcome"].append(
                    np.array([elig[str(batch[i][0])][1] for i in t], dtype=np.int64)
                )
                keep["boundary"].append(boundary[tmask])
                keep["ph"].append(ph[tmask])
                keep["phs"].append(phs[tmask])
    finally:
        rconn.close()

    book = np.concatenate(keep["book"])
    league = np.concatenate(keep["league"])
    season = np.concatenate(keep["season"])
    match = np.concatenate(keep["match"])
    kick = np.concatenate(keep["kick"])
    outcome = np.concatenate(keep["outcome"])
    boundary = np.concatenate(keep["boundary"])
    ph = np.vstack(keep["ph"])
    phs = np.vstack(keep["phs"])
    cell = book * N_LEAGUES + league

    # 共识可用性地板（§1.1：场内有效书 ≥5）
    ok = k_cnt[match] >= CONSENSUS_MIN_BOOKS
    book, league, season = book[ok], league[ok], season[ok]
    match, cell = match[ok], cell[ok]
    kick, outcome, boundary = kick[ok], outcome[ok], boundary[ok]
    ph, phs = ph[ok], phs[ok]
    loo = (s_simple[match] - ph) / (k_cnt[match] - 1)[:, None]
    loo_shin = (s_shin[match] - phs) / (k_cnt[match] - 1)[:, None]

    main = Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=kick,
        outcome=outcome,
        boundary=boundary,
        p=ph,
        loo=loo,
        league_names=tuple(face_leagues),
        label="main（简单归一主锚）",
    )
    shin = Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=kick,
        outcome=outcome,
        boundary=boundary,
        p=phs,
        loo=loo_shin,
        league_names=tuple(face_leagues),
        label="shin（Shin 去水敏感性臂）",
    )
    return LoadedFace(
        main=main,
        shin=shin,
        k_cnt=k_cnt,
        k_nb=k_nb,
        s_nb=s_nb,
        league_names=tuple(face_leagues),
        watermark=watermark,
        last_full_run_at=last_full,
        monitor_2627={
            "season": SEASON_2627,
            "valid_odds_rows": monitor_rows,
            "distinct_sids": len(monitor_sids),
            "note": "主判排除、零门零 p，转前向监测（§9-⑧）",
        },
    )


def panel_drop_boundary(face: LoadedFace) -> Panel:
    """边界组排除臂面板（§0.2-4）：恰等 kickoff 行自面剔除（含共识重算）。"""
    panel = face.main
    row_ok = ~panel.boundary
    row_ok &= face.k_nb[panel.match_code] >= CONSENSUS_MIN_BOOKS
    m, p = panel.match_code[row_ok], panel.p[row_ok]
    loo_nb = (face.s_nb[m] - p) / (face.k_nb[m] - 1)[:, None]
    return Panel(
        book_idx=panel.book_idx[row_ok],
        league_idx=panel.league_idx[row_ok],
        season_idx=panel.season_idx[row_ok],
        cell_idx=panel.cell_idx[row_ok],
        match_code=m,
        kickoff=panel.kickoff[row_ok],
        outcome=panel.outcome[row_ok],
        boundary=panel.boundary[row_ok],
        p=p,
        loo=loo_nb,
        league_names=panel.league_names,
        label="boundary-drop（边界组排除敏感性臂，简单归一）",
    )


# ---------------------------------------------------------------------------
# 复现门（§0.3）与恒等式内检（§1.5）
# ---------------------------------------------------------------------------


def reproduction_gate(db_path: Path, duck_con: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """票 05 coverage_account 金值逐位对账（fail-loud：不复现=SystemExit）。"""
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        account = ca.coverage_account(rconn, duck_con)
        boundary = int(
            rconn.execute(
                "SELECT COUNT(*) FROM book_close_alignment WHERE published_at = kickoff_utc"
            ).fetchone()[0]
        )
    finally:
        rconn.close()
    face = account["face"]
    checks: list[tuple[str, bool, str]] = [
        (
            "face_rows_8.47M",
            abs(face["rows"] - GOLD_FACE_ROWS) <= GOLD_FACE_ROWS_TOL,
            f"rows={face['rows']}（金值级 {GOLD_FACE_ROWS}±{GOLD_FACE_ROWS_TOL}）",
        ),
        (
            "invalid_odds_rows",
            face["invalid_odds_rows"] == GOLD_INVALID_ODDS_ROWS,
            f"invalid={face['invalid_odds_rows']}（金值 {GOLD_INVALID_ODDS_ROWS}）",
        ),
        (
            "boundary_rows",
            boundary == GOLD_BOUNDARY_ROWS,
            f"boundary={boundary}（金值 {GOLD_BOUNDARY_ROWS}）",
        ),
        (
            "top8x14_min_cell",
            account["min_cell"] is not None
            and float(account["min_cell"]["coverage"]) >= GOLD_MIN_CELL_COVERAGE,
            f"min_cell={account['min_cell']}（线 ≥{GOLD_MIN_CELL_COVERAGE}）",
        ),
        (
            "leagues_14",
            len(account["leagues"]) == GOLD_N_LEAGUES,
            f"leagues={len(account['leagues'])}",
        ),
        (
            "books_unmatched_empty",
            not account["books_unmatched"],
            f"unmatched={account['books_unmatched']}",
        ),
    ]
    failed = [c for c in checks if not c[1]]
    report: dict[str, Any] = {name: {"ok": ok, "detail": detail} for name, ok, detail in checks}
    report["coverage_min_cell"] = account["min_cell"]
    if failed:
        raise SystemExit(
            "复现门失败（prereg §0.3：不复现=立即停止上报，禁止换设计自修）："
            + "; ".join(f"{n}：{d}" for n, _, d in failed)
        )
    return report


def identity_checks(panel: Panel) -> dict[str, Any]:
    """§1.5 恒等式内检（违例即停）：Σ_o d≡0、归一、分解可逆/双算路一致。"""
    d_all = panel.p - panel.loo
    max_abs_sum = float(np.max(np.abs(d_all.sum(axis=1))))
    if max_abs_sum > IDENT_TOL:
        raise SystemExit(f"恒等式 Σ_o d≡0 违例：max|Σd|={max_abs_sum:.3e}")
    prob_dev = float(
        max(
            np.max(np.abs(panel.p.sum(axis=1) - 1.0)),
            np.max(np.abs(panel.loo.sum(axis=1) - 1.0)),
        )
    )
    if prob_dev > IDENT_TOL:
        raise SystemExit(f"归一恒等式违例：max|Σp−1|={prob_dev:.3e}")
    mask = panel.window("search")
    for direction in range(3):
        vals = panel.d(direction)[mask]
        cells = panel.cell_idx[mask]
        means = (
            np.bincount(cells, weights=vals, minlength=N_CELLS)
            / np.bincount(cells, minlength=N_CELLS)
        )
        eps = two_way_interaction(means.reshape(N_BOOKS, N_LEAGUES))
        if not (
            np.allclose(eps.sum(axis=1), 0.0, atol=1e-12)
            and np.allclose(eps.sum(axis=0), 0.0, atol=1e-12)
            and np.allclose(W_MATRIX @ means, eps.ravel(), atol=1e-12, rtol=0.0)
        ):
            raise SystemExit("two-way 分解可逆性内检失败（§1.2 closed-form）")
    return {
        "max_abs_sum_d": max_abs_sum,
        "max_abs_prob_sum_dev": prob_dev,
        "decomposition_invertible": True,
    }


# ---------------------------------------------------------------------------
# 供给/覆盖账（§3.2 执行票逐格钉 n）
# ---------------------------------------------------------------------------


def supply_account(panel: Panel, k_cnt: np.ndarray) -> dict[str, Any]:
    """逐格 n（搜索/验证/确认，场）+ 共识可用性分布 + 地板对照。

    k_cnt=场内有效书数（全部书商，共识分母——§1.1 可用性地板读数）。
    """
    cells: list[dict[str, Any]] = []
    counts: dict[str, np.ndarray] = {}
    for window in ("search", "validation", "confirmation"):
        mask = panel.window(window)
        counts[window] = np.bincount(panel.cell_idx[mask], minlength=N_CELLS)
    k_per_match = k_cnt[np.unique(panel.match_code)]
    for cell in range(N_CELLS):
        cells.append(
            {
                "book": panel.book_of(cell),
                "league": panel.league_of(cell),
                "n_search": int(counts["search"][cell]),
                "n_validation": int(counts["validation"][cell]),
                "n_confirmation": int(counts["confirmation"][cell]),
            }
        )
    return {
        "cells": cells,
        "n_window_rows": {
            w: int(np.count_nonzero(panel.window(w)))
            for w in ("search", "validation", "confirmation")
        },
        "n_matches_panel": int(np.unique(panel.match_code).size),
        "k_stats": {
            "note": "场内有效书数（全部书商，共识分母）分布",
            "min": int(k_per_match.min()),
            "p05": float(np.percentile(k_per_match, 5)),
            "median": float(np.median(k_per_match)),
            "max": int(k_per_match.max()),
        },
        "floors": dict(SUPPLY_FLOOR),
        "fail_search": [c for c in cells if c["n_search"] < SUPPLY_FLOOR["search"]],
        "fail_validation": [c for c in cells if c["n_validation"] < SUPPLY_FLOOR["validation"]],
        "fail_confirmation": [
            c for c in cells if c["n_confirmation"] < SUPPLY_FLOOR["confirmation"]
        ],
        "n_validation_min_cell": int(min(c["n_validation"] for c in cells)),
        "n_validation_median_cell": float(np.median([c["n_validation"] for c in cells])),
    }


def write_supply_csv(supply: dict[str, Any], path: Path) -> None:
    """逐格 n 表落 research 文件（§8-5：执行票覆盖账逐格钉 n）。"""
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["book", "league", "n_search", "n_validation", "n_confirmation"],
            lineterminator="\n",
        )
        writer.writeheader()
        for row in supply["cells"]:
            writer.writerow(row)


# ---------------------------------------------------------------------------
# 功效补齐（§3.3/§8-5：一次性历史读数——只入功效不入判据）
# ---------------------------------------------------------------------------


def power_readout(panel: Panel, supply: dict[str, Any], m_total: int) -> dict[str, Any]:
    """s_d/s_LL/κ/ICC/δ_min 一次性读数（fail-loud 落账，不作判据）。"""
    out: dict[str, Any] = {"s_d_pp": {}, "s_LL_nats": {}, "kappa": {}, "icc": {}, "delta_min": {}}
    for window in ("search", "validation", "confirmation"):
        mask = panel.window(window)
        out["s_d_pp"][window] = {
            DIRECTIONS[direction]: float(np.std(panel.d(direction)[mask], ddof=1))
            for direction in range(3)
        }
    diffs = ll_pairs(panel)
    out["s_LL_nats"] = {
        "pooled_sd": float(np.std(diffs, ddof=1)),
        "cell_sd_median": float(np.median(cell_sd(diffs, panel.cell_idx))),
        "cell_n_min": int(np.bincount(panel.cell_idx, minlength=N_CELLS).min()),
        "cell_n_median": float(np.median(np.bincount(panel.cell_idx, minlength=N_CELLS))),
    }
    mask = panel.window("search")
    cells = panel.cell_idx[mask]
    seasons = panel.season_idx[mask]
    kappas: list[float] = []
    iccs: list[float] = []
    for direction in range(3):
        vals = panel.d(direction)[mask]
        _, se_cl, _ = eps_stats(vals, cells, seasons)
        se_iid = cell_sd(vals, cells) / np.sqrt(np.bincount(cells, minlength=N_CELLS))
        kappas.extend((se_cl / se_iid).tolist())
        iccs.extend(season_icc(vals, cells, seasons).tolist())
    n_bar_season = supply["n_validation_median_cell"] / 2  # 验证窗每季均场数
    out["kappa"] = {
        "definition": "季聚类 SE / iid SE（搜索窗，112 格×3 向）",
        "median": float(np.median(kappas)),
        "p10": float(np.percentile(kappas, 10)),
        "p90": float(np.percentile(kappas, 90)),
        "rho_band_kappa_at_median_cell": {
            str(rho): float(np.sqrt(1 + (n_bar_season - 1) * rho)) for rho in RHO_BAND
        },
    }
    out["icc"] = {
        "definition": "逐格季内相关 ICC（单因素随机效应 MoM；E-23 修订 1 锚）",
        "median": float(np.median(iccs)),
        "p90": float(np.percentile(iccs, 90)),
    }
    s_d_med = float(np.median([v for w in out["s_d_pp"].values() for v in w.values()]))
    n_val_min = supply["n_validation_min_cell"]
    for alpha_star, tag in (
        (BH_ALPHA, "nominal"),
        (BH_ALPHA / max(m_total, 1), "bonferroni_m_total"),
    ):
        zz = float(stats.norm.ppf(1 - alpha_star)) + 0.84
        out["delta_min"][f"F1_pp_{tag}"] = {
            "z_term": zz,
            "min_cell_validation_pp": zz * s_d_med * out["kappa"]["median"] / math.sqrt(n_val_min),
        }
        out["delta_min"][f"F3_nats_{tag}"] = {
            "z_term": zz,
            "min_cell_validation_nats": zz
            * out["s_LL_nats"]["cell_sd_median"]
            * out["kappa"]["median"]
            / math.sqrt(n_val_min),
        }
    return out


def ll_pairs(panel: Panel) -> np.ndarray:
    """F3/F2 配对 LL 差原料：LL_b−LL_LOOcons（nats；F2 用同一对臂分量）。"""
    o = panel.outcome
    rows = np.arange(o.size)
    return -np.log(panel.p[rows, o]) + np.log(panel.loo[rows, o])


# ---------------------------------------------------------------------------
# H-D1 / H-D2 / H-D3 冻结判据链（面板无关——主锚与敏感性臂共用）
# ---------------------------------------------------------------------------


def run_hd1_discovery(panel: Panel) -> dict[str, Any]:
    """发现窗（§1.3/§2）：格内 max-|t| 方向、|t|>3 名义+≥4/5 季同号+供给地板。"""
    mask = panel.window("search")
    cells = panel.cell_idx[mask]
    seasons = panel.season_idx[mask]
    n_search = np.bincount(cells, minlength=N_CELLS)
    per_dir = {}
    season_eps = {}
    for direction in range(3):
        vals = panel.d(direction)[mask]
        eps, _, stat = eps_stats(vals, cells, seasons)
        per_dir[direction] = (eps, stat)
        season_eps[direction] = per_season_eps(vals, cells, seasons)
    n_seasons = int(np.unique(seasons).size)
    candidates: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    for cell in range(N_CELLS):
        if n_search[cell] < SUPPLY_FLOOR["search"]:
            removed.append(
                {
                    "book": panel.book_of(cell),
                    "league": panel.league_of(cell),
                    "n_search": int(n_search[cell]),
                }
            )
            continue
        best = max(range(3), key=lambda dd: abs(per_dir[dd][1][cell]))
        t_max = float(per_dir[best][1][cell])
        eps_hat = float(per_dir[best][0][cell])
        sign = 1 if eps_hat >= 0 else -1
        same = int(np.count_nonzero(np.sign(season_eps[best][:, cell]) == sign))
        if abs(t_max) > DISCOVERY_T_GATE and same >= PERSIST_MIN:
            candidates.append(
                {
                    "key": f"F1|{panel.book_of(cell)}|{panel.league_of(cell)}|{DIRECTIONS[best]}",
                    "cell": cell,
                    "direction": best,
                    "sign": sign,
                    "n_search": int(n_search[cell]),
                    "eps_search_pp": eps_hat * 100,
                    "t_search": t_max,
                    "seasons_same_sign": f"{same}/{n_seasons}",
                }
            )
    return {
        "candidates": candidates,
        "removed_search_supply": removed,
        "n_candidates": len(candidates),
        "n_seasons": n_seasons,
    }


def run_hd1_validation(panel: Panel, discovery: dict[str, Any]) -> None:
    """验证窗（§1.3）：冻结方向单侧场聚类 z + 两季同号硬条件（就地补字段）。"""
    mask = panel.window("validation")
    cells = panel.cell_idx[mask]
    matches = panel.match_code[mask]
    seasons = panel.season_idx[mask]
    n_val = np.bincount(cells, minlength=N_CELLS)
    val_eps: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    season_sign: dict[int, np.ndarray] = {}
    for direction in range(3):
        vals = panel.d(direction)[mask]
        eps, se, _ = eps_stats(vals, cells, matches)
        val_eps[direction] = (eps, se)
        season_sign[direction] = np.sign(per_season_eps(vals, cells, seasons))
    for cand in discovery["candidates"]:
        cell, direction, sign = cand["cell"], cand["direction"], cand["sign"]
        cand["n_validation"] = int(n_val[cell])
        if n_val[cell] == 0:
            cand.update(p=1.0, val_z=None, hard_condition=False, two_seasons_same_sign=False)
            continue
        eps, se = val_eps[direction]
        z = float(eps[cell] / se[cell])
        signs = season_sign[direction][:, cell]
        cand.update(
            eps_validation_pp=float(eps[cell] * 100),
            se_validation_pp=float(se[cell] * 100),
            ci95_validation_pp=[
                float((eps[cell] - 1.96 * se[cell]) * 100),
                float((eps[cell] + 1.96 * se[cell]) * 100),
            ],
            val_z=z,
            p=one_sided_p(z, sign),
            two_seasons_same_sign=bool(np.all(signs == sign)) and signs.size == 2,
        )
        cand["hard_condition"] = bool(cand["two_seasons_same_sign"])


def run_hd1_confirmation(panel: Panel, survivors: list[dict[str, Any]]) -> None:
    """确认窗一次触碰（z>2+同号，EM-1 形态不入 BH；供给地板 100）。"""
    mask = panel.window("confirmation")
    cells = panel.cell_idx[mask]
    matches = panel.match_code[mask]
    n_conf = np.bincount(cells, minlength=N_CELLS)
    cache: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    for s in survivors:
        cell, direction, sign = s["cell"], s["direction"], s["sign"]
        s["n_confirmation"] = int(n_conf[cell])
        if n_conf[cell] < SUPPLY_FLOOR["confirmation"]:
            s["confirmation"] = "supply_removed（n_conf<100 机械留痕，不判读）"
            s["confirmed"] = False
            continue
        if direction not in cache:
            eps, se, _ = eps_stats(panel.d(direction)[mask], cells, matches)
            cache[direction] = (eps, se)
        eps, se = cache[direction]
        z = float(eps[cell] / se[cell])
        same = bool(np.sign(eps[cell]) == sign)
        s.update(
            eps_confirmation_pp=float(eps[cell] * 100),
            se_confirmation_pp=float(se[cell] * 100),
            conf_z=z,
            conf_same_sign=same,
        )
        s["confirmed"] = bool(sign * z > CONFIRM_Z_GATE and same)


def run_hd2_validation(panel: Panel) -> dict[str, Any]:
    """H-D2 验证窗（E-40 仪器同款；§2：池化配对 ΔLL 单侧 m=1）。

    确认窗不在此触碰（两段式：幸存者由轮级家族判定后另读——E-40 §4.2）。
    """
    mask_s = panel.window("search")
    d_s = panel.p[mask_s] - panel.loo[mask_s]
    mu = d_s.mean(axis=0)
    sd = d_s.std(axis=0, ddof=1)
    z_all = (panel.p - panel.loo - mu) / sd  # 冻结标准化（搜索窗统计）

    def paired(window: str, lam: float) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        mask = panel.window(window)
        rows = np.flatnonzero(mask)
        o = panel.outcome[mask]
        base = -np.log(panel.loo[mask][np.arange(o.size), o])
        q = cond_probs(np.log(panel.loo[mask]), z_all[mask], lam)
        adj = -np.log(q[np.arange(o.size), o])
        order = np.lexsort((panel.book_idx[mask], panel.match_code[mask], panel.kickoff[mask]))
        return rows, o, base - adj, order

    # λ* 选择：搜索窗内逐季向前 CV（备案 §3/§6；并列取更小 λ）
    rows_s = np.flatnonzero(mask_s)
    o_s = panel.outcome[mask_s]
    season_s = panel.season_idx[mask_s]
    cv_losses: dict[float, list[float]] = {lam: [] for lam in TAU_GRID}
    for season in sorted(np.unique(season_s))[1:]:  # 向前 CV：首季无先验不评
        sel = season_s == season
        oo = o_s[sel]
        lg = np.log(panel.loo[rows_s[sel]])
        zf = z_all[rows_s[sel]]
        for lam in TAU_GRID:
            q = cond_probs(lg, zf, lam)
            cv_losses[lam].append(float(np.mean(-np.log(q[np.arange(oo.size), oo]))))
    lam_star = min(TAU_GRID, key=lambda lam: (float(np.mean(cv_losses[lam])), lam))

    rows_v, o_v, delta, order = paired("validation", lam_star)
    q_v = cond_probs(np.log(panel.loo[rows_v]), z_all[rows_v], lam_star)
    reading = clustered_mean_reading(delta, panel.match_code[rows_v])
    return {
        "lambda_star": lam_star,
        "cv_mean_loss": {str(k): float(np.mean(v)) for k, v in cv_losses.items()},
        "z_mu_search": mu.tolist(),
        "z_sd_search": sd.tolist(),
        "validation": {
            "n": reading["n"],
            "n_matches": reading["n_clusters"],
            "mean_delta_nats": reading["mean"],
            "se_clustered_nats": reading["se_cl"],
            "z": reading["z"],
            "p_clustered": reading["p_cl"],
            "mde80_nats": MDE80_K * reading["se_cl"],
            "plain_t": plain_t_reading(delta),
            "dm1": dm1_reading(delta[order]),
            "rps_baseline": rps_mean(panel.loo[rows_v], o_v),
            "rps_adjusted": rps_mean(q_v, o_v),
        },
    }


def run_hd2_confirmation(panel: Panel, lam_star: float, mu: list[float], sd: list[float]) -> dict[str, Any]:
    """H-D2 确认窗（仅验证幸存者读一次；z>2+同向 EM-1 形态）。"""
    mask = panel.window("confirmation")
    rows = np.flatnonzero(mask)
    o = panel.outcome[mask]
    z_all = (panel.p - panel.loo - np.array(mu)) / np.array(sd)
    base = -np.log(panel.loo[mask][np.arange(o.size), o])
    q = cond_probs(np.log(panel.loo[mask]), z_all[mask], lam_star)
    adj = -np.log(q[np.arange(o.size), o])
    delta = base - adj
    reading = clustered_mean_reading(delta, panel.match_code[rows])
    return {
        "n": reading["n"],
        "n_matches": reading["n_clusters"],
        "mean_delta_nats": reading["mean"],
        "se_clustered_nats": reading["se_cl"],
        "z": reading["z"],
        "p_clustered": reading["p_cl"],
        "confirmed": bool(reading["z"] > CONFIRM_Z_GATE),
        "mde80_nats": MDE80_K * reading["se_cl"],
    }


def run_hd3_validation(panel: Panel) -> dict[str, Any]:
    """H-D3 验证窗：索引族 6 格（主判）+全格 112 敏感性（BH 双分母，只报）。"""
    mask = panel.window("validation")
    diffs = ll_pairs(panel)[mask]
    cells = panel.cell_idx[mask]
    cnts, means, se, t = cell_ll_stats(diffs, cells)
    idx_books = [ca.TOP8_BOOK_NAMES.index(b) for b in INDEX_BOOKS]
    idx_leagues = [i for i, ln in enumerate(panel.league_names) if ln in INDEX_LEAGUES]

    def row(cell: int) -> dict[str, Any]:
        return {
            "key": f"F3|{panel.book_of(cell)}|{panel.league_of(cell)}",
            "cell": cell,
            "n": int(cnts[cell]),
            "mean_nats": float(means[cell]),
            "se_nats": float(se[cell]),
            "t": float(t[cell]),
            "p": float(stats.t.cdf(t[cell], cnts[cell] - 1)),
            "ci95_nats": [
                float(means[cell] - 1.96 * se[cell]),
                float(means[cell] + 1.96 * se[cell]),
            ],
            "mde80_nats": MDE80_K * float(se[cell]),
        }

    index = [row(b * N_LEAGUES + l) for b in idx_books for l in idx_leagues]
    full_rows = [
        {
            "key": f"F3full|{panel.book_of(c)}|{panel.league_of(c)}",
            "p": float(stats.t.cdf(t[c], cnts[c] - 1)),
            "n": int(cnts[c]),
        }
        for c in range(N_CELLS)
    ]
    return {"index": index, "full_grid": bh_report(full_rows)}


def run_hd3_confirmation(panel: Panel, cells: list[int]) -> list[dict[str, Any]]:
    """H-D3 确认窗（仅 BH 幸存格读一次：z<−2 且均值同号）。"""
    mask = panel.window("confirmation")
    diffs = ll_pairs(panel)[mask]
    cells_arr = panel.cell_idx[mask]
    cnts, means, se, t = cell_ll_stats(diffs, cells_arr)
    n_conf_all = np.bincount(panel.cell_idx[mask], minlength=N_CELLS)
    out = []
    for cell in cells:
        n = int(n_conf_all[cell])
        if n < SUPPLY_FLOOR["confirmation"]:
            out.append(
                {
                    "key": f"F3|{panel.book_of(cell)}|{panel.league_of(cell)}",
                    "cell": cell,
                    "n_confirmation": n,
                    "confirmation": "supply_removed（n_conf<100 机械留痕，不判读）",
                    "confirmed": False,
                }
            )
            continue
        out.append(
            {
                "key": f"F3|{panel.book_of(cell)}|{panel.league_of(cell)}",
                "cell": cell,
                "n_confirmation": n,
                "mean_nats": float(means[cell]),
                "se_nats": float(se[cell]),
                "z": float(t[cell]),
                "confirmed": bool(t[cell] < -CONFIRM_Z_GATE),
            }
        )
    return out


def bh_report(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """BH+预注册供给过滤双分母（multiple_testing.py；地板=验证窗场 n 200）。"""
    cands = [Candidate(key=r["key"], p=float(r["p"]), supply=float(r.get("n", 0))) for r in rows]
    dual: DualDenominatorBH = bh_with_supply_filter(
        cands, supply_ok=lambda c: c.supply >= SUPPLY_FLOOR["validation"], alpha=BH_ALPHA
    )
    return {
        "alpha": dual.alpha,
        "m_full": dual.m_full,
        "m_filtered": dual.m_filtered,
        "adj_p_full": dict(dual.adj_p_full),
        "adj_p_filtered": dict(dual.adj_p_filtered),
        "survivors": sorted(dual.survivors),
        "survivors_full": sorted(dual.survivors_full),
        "removed": [(r.key, r.supply, r.note) for r in dual.removed],
    }


def run_chain(panel: Panel) -> dict[str, Any]:
    """冻结判据链整跑（面板无关）：发现→验证→轮级家族→确认（仅幸存者）。

    两段式 holdout：确认窗只对验证窗 BH 幸存者（F1 另需两季同号硬条件）
    读一次——E-40 §4.2 形态的机械保证。
    """
    hd1 = run_hd1_discovery(panel)
    run_hd1_validation(panel, hd1)
    hd2 = run_hd2_validation(panel)
    hd3 = run_hd3_validation(panel)
    family_rows: list[dict[str, Any]] = [
        {"key": c["key"], "p": c["p"], "n": c["n_validation"]} for c in hd1["candidates"]
    ]
    family_rows.append(
        {"key": "F2|pooled", "p": hd2["validation"]["p_clustered"], "n": hd2["validation"]["n"]}
    )
    family_rows.extend({"key": r["key"], "p": r["p"], "n": r["n"]} for r in hd3["index"])
    family = bh_report(family_rows)
    survivors = set(family["survivors"])

    # 确认窗（仅幸存者；F1 须另过硬条件——两季同号）
    hd1_survivors = [
        c for c in hd1["candidates"] if c["key"] in survivors and c["hard_condition"]
    ]
    hd1_bh_only = [c["key"] for c in hd1["candidates"] if c["key"] in survivors]
    if hd1_survivors:
        run_hd1_confirmation(panel, hd1_survivors)
    f2_confirmed = None
    if "F2|pooled" in survivors:
        f2_confirmed = run_hd2_confirmation(
            panel, hd2["lambda_star"], hd2["z_mu_search"], hd2["z_sd_search"]
        )
    f3_cells = [r["cell"] for r in hd3["index"] if r["key"] in survivors]
    f3_confirmed = run_hd3_confirmation(panel, f3_cells) if f3_cells else []
    return {
        "panel": panel.label,
        "hd1": hd1,
        "hd2": hd2,
        "hd2_confirmation": f2_confirmed,
        "hd3": hd3,
        "hd3_confirmation": f3_confirmed,
        "family": family,
        "hd1_bh_survivor_keys": hd1_bh_only,
    }


# ---------------------------------------------------------------------------
# 判决词（§6 两向+只测不押）与 Pinnacle 自检（§1.5）
# ---------------------------------------------------------------------------


def verdicts(chain: dict[str, Any]) -> dict[str, Any]:
    """§6 判决词组装（枚举词逐字；F2/F3 阴性=无效/无法识别分立）。"""
    survivors = set(chain["family"]["survivors"])
    hd1_confirmed = [
        c for c in chain["hd1"]["candidates"] if c.get("confirmed") is True
    ]
    f1_word = (
        "方向A：书×联赛交互偏移为可复现结构候选（≥1 格三窗全过）"
        if hd1_confirmed
        else "方向B：已搜索空间内未发现（top-8×14×收盘横断面内零幸存）"
    )
    ref = E05_REFERENCE_NATS
    f2 = chain["hd2"]["validation"]
    if "F2|pooled" in survivors:
        if chain["hd2_confirmation"] and chain["hd2_confirmation"]["confirmed"]:
            f2_word = "成立：控制共识收盘后签约偏差向量对逐场 1X2 log-loss 有显著改善（验证 BH+确认 z>2）"
        else:
            f2_word = "验证窗幸存、确认窗未通过（EM-1：确认窗失败即死）"
    else:
        f2_word = (
            f"无效（已搜索空间内未发现；MDE₈₀={f2['mde80_nats']:.5f} < E-05 参照 {ref} nats）"
            if f2["mde80_nats"] < ref
            else f"无法识别（功效不足附 MDE：MDE₈₀={f2['mde80_nats']:.5f} ≥ 参照 {ref}）"
        )
    f3_confirmed_cells = [r for r in chain["hd3_confirmation"] if r.get("confirmed")]
    idx_rows = chain["hd3"]["index"]
    if f3_confirmed_cells:
        f3_word = f"成立：索引族 {len(f3_confirmed_cells)} 格三窗全过（本地书优势候选）"
    else:
        ineffective = [r for r in idx_rows if r["mde80_nats"] < ref]
        underpowered = [r for r in idx_rows if r["mde80_nats"] >= ref]
        parts = []
        if len(ineffective) == len(idx_rows):
            parts.append(f"无效（已搜索空间内未发现；6 格 MDE₈₀ 全部 < E-05 参照 {ref}）")
        else:
            if ineffective:
                parts.append(f"无效 {len(ineffective)} 格（MDE<参照）")
            if underpowered:
                names = "+".join(r["key"].split("|")[1] for r in underpowered)
                parts.append(f"无法识别 {len(underpowered)} 格（MDE≥参照：{names}）")
        f3_word = "；".join(parts)
    return {
        "F1": f1_word,
        "F1_confirmed_cells": [c["key"] for c in hd1_confirmed],
        "F2": f2_word,
        "F3": f3_word,
        "F3_confirmed_cells": [r["key"] for r in f3_confirmed_cells],
        "只测不押": (
            "零 EV 候选、零三窗 EV 门（D-06/§6）；跨书分歧即使为信息，翻译到 JC 可购面"
            "须过 E-13 同构警告（JC 单边报价+13% 抽水）与逐票 breakeven δ 量纲"
        ),
        "survivors": sorted(survivors),
    }


def pinnacle_check(panel: Panel) -> dict[str, Any]:
    """§1.5 Pinnacle 微偏自检（只报数不设门）。"""
    pin = ca.TOP8_BOOK_NAMES.index("Pinnacle")
    rows = {}
    for direction in range(3):
        absd = np.abs(panel.d(direction))
        rows[DIRECTIONS[direction]] = {
            name: float(absd[panel.book_idx == b].mean())
            for b, name in enumerate(ca.TOP8_BOOK_NAMES)
        }
    rank = {
        d: sorted(v, key=v.get).index("Pinnacle") + 1  # 升序：1=最小  # type: ignore[arg-type]
        for d, v in rows.items()
    }
    return {
        "mean_abs_d_pp_by_book": {
            d: {k: v * 100 for k, v in books.items()} for d, books in rows.items()
        },
        "pinnacle_rank_1smallest_8largest": rank,
        "expectation": "sharp 面效度：Pinnacle 偏差幅度应列 top-8 最小档（§1.5 只报不设门）",
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=str(_REPO_ROOT / "data/goalx-research-fm17.db"), help="研究库路径"
    )
    parser.add_argument(
        "--reports-dir",
        default=str(
            _REPO_ROOT / "docs/plans/feature-mining-20261115/reports"
        ),
    )
    parser.add_argument(
        "--supply-csv",
        default=str(
            Path(__file__).resolve().parent / "supply_cells.csv"
        ),
    )
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    if not db_path.exists():
        raise SystemExit(f"研究库不存在：{db_path}（先 book-close-align --full 重建）")
    settings = get_settings()
    bridge = corpus_duckdb_path(settings.corpus_root)
    duck_con = duckdb.connect(str(bridge), read_only=True)

    def say(msg: str) -> None:
        print(msg, flush=True)

    try:
        say("[0/7] fail-loud 复现门（prereg §0.3）……")
        gate = reproduction_gate(db_path, duck_con)
        say(f"      门过：{', '.join(k for k in gate if isinstance(gate[k], dict))}")

        say("[1/7] 面装载（odds>1.0 / 已赛+分析日 / 共识 ≥5 书；1617/2627 排除）……")
        face = load_face(db_path, duck_con)
        say(
            f"      主面板 top-8 行 {face.main.p.shape[0]}（场 {np.unique(face.main.match_code).size}"
            f"）；2627 监测 {face.monitor_2627}"
        )
        identity = identity_checks(face.main)
        identity_shin = identity_checks(face.shin)
        say(f"      恒等式内检过：{identity}")

        say("[2/7] 供给/覆盖账（§3.2 逐格钉 n）……")
        supply = supply_account(face.main, face.k_cnt)
        write_supply_csv(supply, Path(args.supply_csv))
        say(
            f"      窗行数 {supply['n_window_rows']}；验证窗最小格 n="
            f"{supply['n_validation_min_cell']}（地板 {SUPPLY_FLOOR['validation']}）；"
            f"地板未达：search {len(supply['fail_search'])} / validation "
            f"{len(supply['fail_validation'])} / confirmation {len(supply['fail_confirmation'])}"
        )

        say("[3/7] 主锚三窗回放（两段式：验证读数→gate→确认仅幸存者）……")
        chain = run_chain(face.main)
        m_total = chain["family"]["m_full"]
        say(
            f"      轮级家族 m_full={m_total}"
            f"（F1 候选 {chain['hd1']['n_candidates']}+F2 1+F3 6）"
        )
        verdict = verdicts(chain)
        for line in (verdict["F1"], verdict["F2"], verdict["F3"]):
            say(f"      {line}")

        say("[4/7] 功效补齐一次性读数（§8-5：只入功效不入判据）……")
        power = power_readout(face.main, supply, m_total)
        say(
            f"      κ 中位 {power['kappa']['median']:.3f}；ICC 中位 {power['icc']['median']:.4f}"
            f"；δ_min 见 JSON"
        )

        say("[5/7] 敏感性臂（只报不判）：Shin / 边界排除……")
        shin_chain = run_chain(face.shin)
        boundary_panel = panel_drop_boundary(face)
        boundary_chain = run_chain(boundary_panel)
        say(
            f"      Shin 臂：F1 候选 {shin_chain['hd1']['n_candidates']}/幸存 "
            f"{len(shin_chain['family']['survivors'])}；边界臂：F1 候选 "
            f"{boundary_chain['hd1']['n_candidates']}/幸存 {len(boundary_chain['family']['survivors'])}"
        )

        say("[6/7] Pinnacle 微偏自检（§1.5 只报不设门）……")
        pinnacle = pinnacle_check(face.main)
        say(f"      Pinnacle |d| 排名（1=最小）：{pinnacle['pinnacle_rank_1smallest_8largest']}")

        say("[7/7] 落盘……")
        payload = {
            "ticket": "17-e52-replay",
            "read_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
            "analysis_date": ANALYSIS_DATE_ISO,
            "prereg": "docs/plans/feature-mining-20261115/research/10-bookmaker-divergence-prereg-draft.md#§9",
            "face_pins": {
                "watermark_observed_at": face.watermark,
                "last_full_run_at": face.last_full_run_at,
                "gold": {
                    "face_rows": GOLD_FACE_ROWS,
                    "invalid_odds_rows": GOLD_INVALID_ODDS_ROWS,
                    "boundary_rows": GOLD_BOUNDARY_ROWS,
                },
            },
            "reproduction_gate": gate,
            "identity_checks": identity,
            "identity_checks_shin_arm": identity_shin,
            "monitor_2627": face.monitor_2627,
            "supply": {k: v for k, v in supply.items() if k != "cells"},
            "power": power,
            "chain_main": chain,
            "verdicts": verdict,
            "chain_shin_arm": shin_chain,
            "chain_boundary_arm": boundary_chain,
            "pinnacle_check": pinnacle,
            "frozen_gates": {
                "windows": WINDOW_SEASONS,
                "discovery_t": DISCOVERY_T_GATE,
                "persistence": f"{PERSIST_MIN}/{PERSIST_OF}",
                "bh_alpha": BH_ALPHA,
                "confirm_z": CONFIRM_Z_GATE,
                "supply_floors": SUPPLY_FLOOR,
                "consensus_min_books": CONSENSUS_MIN_BOOKS,
                "index_family": [f"{b}×{l}" for b in INDEX_BOOKS for l in INDEX_LEAGUES],
            },
        }
        out_json = reports_dir / "17-e52-replay.json"
        out_txt = reports_dir / "17-raw-output.txt"
        with out_json.open("w", encoding="utf-8") as f:
            json.dump(jsonify(payload), f, ensure_ascii=False, indent=2)
        with out_txt.open("w", encoding="utf-8") as f:
            f.write(_summary_text(payload))
        say(f"      JSON {out_json}")
        say(f"      TXT {out_txt}")
        say(f"      供给表 {args.supply_csv}")
    finally:
        duck_con.close()
    return 0


def _summary_text(payload: dict[str, Any]) -> str:
    """stdout/落盘摘要（全部数字 n/t/CI 随行）。"""
    chain = payload["chain_main"]
    lines = [
        f"E-52 历史回放读数摘要（读数日 {payload['analysis_date']}；面板 {chain['panel']}）",
        f"复现门：{json.dumps(payload['reproduction_gate'], ensure_ascii=False)}",
        f"恒等式内检：{json.dumps(payload['identity_checks'], ensure_ascii=False)}",
        f"供给（窗行数）：{json.dumps(payload['supply']['n_window_rows'], ensure_ascii=False)}",
        f"2627 监测：{json.dumps(payload['monitor_2627'], ensure_ascii=False)}",
        f"H-D1 发现候选 {chain['hd1']['n_candidates']}（移除供给 {len(chain['hd1']['removed_search_supply'])}）",
    ]
    for c in chain["hd1"]["candidates"]:
        lines.append(
            f"  {c['key']}：n_search={c['n_search']} ε̂={c['eps_search_pp']:+.4f}pp t={c['t_search']:+.2f} "
            f"同号 {c['seasons_same_sign']}｜验证 n={c.get('n_validation')} z={c.get('val_z')} "
            f"p={c.get('p')} 同号两季={c.get('two_seasons_same_sign')}"
            f"｜确认 n={c.get('n_confirmation')} z={c.get('conf_z')} confirmed={c.get('confirmed')}"
        )
    v = chain["hd2"]["validation"]
    lines.append(
        f"H-D2（λ*={chain['hd2']['lambda_star']}）：n={v['n']}（场 {v['n_matches']}） "
        f"Δ={v['mean_delta_nats']:+.6f} SE_cl={v['se_clustered_nats']:.6f} z={v['z']:+.3f} "
        f"p={v['p_clustered']:.4g} MDE80={v['mde80_nats']:.6f}｜plain t={v['plain_t'].get('t')} "
        f"p={v['plain_t'].get('p_t'):.4g}｜DM(1)={v['dm1'].get('dm')} p={v['dm1'].get('p_dm'):.4g}"
    )
    if chain["hd2_confirmation"]:
        c2 = chain["hd2_confirmation"]
        lines.append(
            f"H-D2 确认窗：n={c2['n']} Δ={c2['mean_delta_nats']:+.6f} z={c2['z']:+.3f} "
            f"confirmed={c2['confirmed']}"
        )
    lines.append("H-D3 索引族（验证窗）：")
    for r in chain["hd3"]["index"]:
        lines.append(
            f"  {r['key']}：n={r['n']} mean={r['mean_nats']:+.6f} SE={r['se_nats']:.6f} "
            f"t={r['t']:+.3f} p={r['p']:.4g} CI95=[{r['ci95_nats'][0]:+.6f},{r['ci95_nats'][1]:+.6f}] "
            f"MDE80={r['mde80_nats']:.6f}"
        )
    for r in chain["hd3_confirmation"]:
        lines.append(
            f"  确认｜{r['key']}：n={r.get('n_confirmation')} z={r.get('z')} "
            f"confirmed={r.get('confirmed')} {r.get('confirmation', '')}"
        )
    fam = chain["family"]
    lines.append(
        f"轮级家族 BH：m_full={fam['m_full']} m_filtered={fam['m_filtered']} "
        f"幸存（过滤口径）={fam['survivors']}｜全分母口径={fam['survivors_full']}"
    )
    lines.append(f"判决：F1 {payload['verdicts']['F1']}")
    lines.append(f"      F2 {payload['verdicts']['F2']}")
    lines.append(f"      F3 {payload['verdicts']['F3']}")
    for arm_name, arm in (
        ("Shin 臂", payload["chain_shin_arm"]),
        ("边界排除臂", payload["chain_boundary_arm"]),
    ):
        lines.append(
            f"{arm_name}（只报不判）：F1 候选 {arm['hd1']['n_candidates']}/BH 幸存 "
            f"{len(arm['family']['survivors'])}；F2 p={arm['hd2']['validation']['p_clustered']:.4g}"
        )
    lines.append(
        f"Pinnacle 自检（1=最小）：{json.dumps(payload['pinnacle_check']['pinnacle_rank_1smallest_8largest'], ensure_ascii=False)}"
    )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
