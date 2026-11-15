#!/usr/bin/env python3
"""票 26（feature-mining）· E-59 风格残差异常——冻结协议单次历史回放分析脚本。

圣经（逐字执行、零协议改动）：prereg
``docs/plans/feature-mining-20261115/research/26-e59-style-anomaly-prereg.md``
（2026-11-15 协调者冻结；μ̂ PIT 构造/残差/反转/四假设/判决词两向全在内）。
本脚本是冻结设计的实现；判据/门槛/窗口零改动，任何与 §1–§4 的偏差=
立即停止上报。数据面=票 05 book_close_alignment 重建（worktree 本地
``data/goalx-research-fm26.db``，``book-close-align --full``）+ E-52 执行
先例（LOO 共识/一阶偏差 d_t 同式复用，票 17 replay.py 口径）。

执行序：

1. fail-loud 复现门（§4「同 E-52 执行」）：重建面金值逐位对账（face
   8,470,926 / invalid 64 / 边界 20,941 / top-8×14 最小格 ≥0.987）+
   恒等式内检（Σ_o d≡0、Σ_o a≡0、归一）。
2. μ̂ PIT 构造（§1 铁律）：对每 (书,联赛) 格，μ̂=该格**过去季**一阶偏差
   的均值（expanding；≥2 个有数据的过去季才出残差；首两季只建基线）；
   异常 a=d−μ̂（d=该书该场对 LOO 共识的一阶偏差，E-52 同式）。
   比赛级聚合：ā_t=各书异常的截尾均值；反转计数 rev_t=异常符号与自身
   性格符号相反的书数（K≥3 护栏同 09 先例）。
3. 四假设验证窗单次读数（§2，m_full=4 BH 双报走 multiple_testing.py）：
   H-A1 ā 作特征块 vs top-8 收盘共识基线（E-40 仪器形态：λ 网格
   {0.05,0.10,0.20} 搜索窗逐季向前 CV、z 标准化搜索窗冻结、配对 ΔLL
   单侧场聚类 SE+plain t/DM(1)/RPS 共报、MDE₈₀=2.802·SE）；
   H-A2 a_H>0 与赛果主胜（符号检验+分层 z，14 联赛分层）；
   H-A3 rev_t≥3 反转事件（二元比较：事件组 vs 非事件组主胜校准残差
   两样本 z；供给门 n≥200 事件）；H-A4 异常书价格→后续共识移动方向
   （LOO 共识 τ_b→收盘 H 向漂移与异常方向一致的符号检验；E-06 红线：
   收盘在此是结果变量非条件基线）。确认窗只对 BH 幸存者读一次
   （E-40 §4.2 两段式形态；H-A2/A3/A4 的确认为描述性随报，判决键只在
   验证窗 BH——prereg §3）。
4. 判决词两向（§3 预冻结）：任一假设 BH adj≤0.05（方向如预注册）⇒
   「风格残差异常=候选信号」登记转验证票（下注层不自动开）；全阴 ⇒
   E-52 升级「一阶+二阶双层阴性」，书商分歧族收档重开走 L-30。
5. 功效补齐（§4：σ_d 复用 E-52 实测带 + 异常 σ 单独补，只入功效不入
   判据）；2627 进行季供给计数转监测（零门零 p）。

实现约定备案（prereg 显式未钉死处的选择，逐条；「未列项随推荐值」；
均不动门槛/判据/窗口）：

1. **窗切分**：E-52 三窗边界不动（搜索 1718–2122/验证 2223–2324/确认
   2425–2526）；μ̂ PIT 后残差自 1920 季起可用（首两季只建基线），搜索窗
   实际可用=残差季 ∩ E-52 搜索窗={1920,2021,2122}（3 季）——标准化/λ CV
   只用该面；验证/确认窗与 E-52 逐位同界（读数可直接与 E-52 对账）。
2. **方向维**：μ̂/a 为三向向量（Σ_o a≡0 继承）；判读方向维=H（主队向，
   H-A2 的注册语义），rev_t 计数与 H-A4 漂移同取 H 向——全文一致。
3. **top-8 收盘共识基线**（H-A1/A2/A3 的 p̄）：top-8 书收盘**原始赔率**
   三元组（odds>1.0 筛后）≥5 书 → 逐向**中位**赔率 → 简单归一（票 09
   §8-6「1x2 共识定标=top-8 中位」+ E-55/E-58 同款实现件；E-45「avgc
   简单归一」的中位化同型）。中位含该书自身（特征 ā 为场级聚合，无
   自泄结构；中位对单书稳健）。
4. **ā_t 截尾均值**：对称 20% 截尾（每侧 ⌊0.2·K⌋ 本；K=3 时退化为普通
   均值）；K_t≥3 才产 ā_t/rev_t（09 先例 K=3 护栏）。
5. **H-A2 两统计**：分层 z（14 联赛层 O/E/V 合并 z，E=Σp̄_H、V=Σp̄_H(1−
   p̄_H)，单侧 H1 z>0）=主判 p；符号检验=同面二项检验（W=主胜数 vs
   市场校准零 q̄=p̄_H 池化均值，精确 binom sf）共报——裸 0.5 零会掺
   主胜基率（~44%），以市场校准零保「条件在当前市场概率后」口径。
6. **H-A3 二元比较**：事件=rev_t≥3 的场（K≥3 场面内）；比较量=逐场主胜
   校准残差 r=1[y=H]−p̄_H；统计=事件组 vs 非事件组两样本 z（合并方差，
   双侧——「偏离」无预注册方向）；事件组联赛分层 O/E/V 随报。供给门
   =验证窗事件数 n≥200（假设级 n 地板，E-58 备案 7 同款；不足=no-show
   p=1.0 入族机械留痕）。
7. **H-A4 漂移构造**：τ_b=该书收盘观测时点（面 published_at）；共识=全场
   书面（与 d/a 的共识口径同源）**排除该书**；固定书集 S_b={c≠b：c 在
   τ_b 前已有完整三元组且有面收盘行}（|S_b|≥5，票 05/09 共识地板；固定
   书集消书商进出台阶伪影——09 §1 护栏同源）；漂移=mean_{c∈S_b}
   (pH_c(收盘)−pH_c(τ_b))；成功=sign(漂移)==sign(a_H)（平局漂移按符号
   检验惯例剔除计数随报）；主判=精确二项符号检验 H0 P=0.5 单侧。事件流
   =corpus ``odds_change_event``（market 1x2、完整三元组、odds>1.0、
   published ≤ kickoff、(t, source_order) 序——面收盘 arg_max 同键）。
8. **供给/BH**：四假设供给指标=假设级 n（A1/A2=行、A3=事件、A4=非平局
   行），地板 200 统一（E-58 备案 7）；``bh_with_supply_filter`` 双分母，
   m_full=4 逐字（prereg §2）。
9. **确认窗读取**：仅 BH（过滤口径）幸存者、每窗只读一次；H-A1 为 E-40
   仪器机械段（冻结 (μ,σ,λ*) 复读，z>2 同向）；H-A2/A3/A4 同式复读
   z/差（只报不判——prereg §3 判决键=验证窗 BH）。
10. **d/LOO/装载**：E-52 replay.py 装载器逐式（全书面均值共识、去自身、
    简单归一主锚；odds>1.0/已赛 join 比分/kickoff<读数日/1617/2627 排除、
    共识 ≥5 书）；本脚本去 Shin/边界/敏感臂（prereg §4 未列臂=不跑）。

用法：``uv run python docs/plans/feature-mining-20261115/research/26-e59-anomaly/anomaly.py
[--db data/goalx-research-fm26.db] [--reports-dir docs/plans/feature-mining-20261115/reports]``
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import sqlite3
import sys
from dataclasses import dataclass, field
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
# 冻结常量（prereg §1–§4 逐字 + E-52 同款面金值；不得调整）
# ---------------------------------------------------------------------------

#: 面季（E-52 同款三窗边界；1617 断档与 2627 进行季排除）
SEARCH_SEASONS: tuple[str, ...] = ("2017-18", "2018-19", "2019-20", "2020-21", "2021-22")
VAL_SEASONS: tuple[str, ...] = ("2022-23", "2023-24")
CONF_SEASONS: tuple[str, ...] = ("2024-25", "2025-26")
ALL_SEASONS: tuple[str, ...] = SEARCH_SEASONS + VAL_SEASONS + CONF_SEASONS
SEASON_2627 = "2026-27"

#: 搜索窗内残差可用季（μ̂ 需 ≥2 过去季：首两季 1718/1819 只建基线）
RESIDUAL_SEASONS: tuple[str, ...] = ("2019-20", "2020-21", "2021-22")
RESIDUAL_START_IDX = 2  # ALL_SEASONS 索引（首两季只建基线不判读，§1 铁律）
PIT_MIN_PAST_SEASONS = 2  # ≥2 个**有数据**的过去季才出残差

#: 读数日（§4 已赛自筛；E-52 同日读数）
ANALYSIS_DATE_ISO = "2026-11-15T00:00:00.000+00:00"

#: 门槛（prereg §2/§4 + 先例逐字）
BH_ALPHA = 0.05  # BH q=0.05（m_full=4 双报）
SUPPLY_FLOOR = 200  # 假设级 n 地板（H-A3 供给门 n≥200 事件/格；E-58 备案 7 同款）
CONSENSUS_MIN_BOOKS = 5  # 共识可用性地板（场内有效书 ≥5；票 05/09/E-52 同款）
K_MIN_BOOKS = 3  # K≥3 护栏（09 先例；场级聚合最低书数=rev 事件门）
TRIM_FRACTION = 0.20  # ā_t 对称截尾比例（推荐值；K=3 退化为普通均值）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # E-40 冻结网格（H-A1 λ）
CONFIRM_Z_GATE = 2.0  # H-A1 确认窗 z>2（E-40 §4.2 形态）
MDE80_K = 2.802  # MDE₈₀ 系数（E-40/E-05 判读口径逐字沿用）
E05_REFERENCE_NATS = 0.0087  # E-05 Δlog-loss 同族参照

#: E-52 实测 σ_d 带（pp；票 17 报告 §3——功效参照带复用，§4）
E52_SD_BAND_PP: dict[str, dict[str, float]] = {
    "search": {"H": 1.61, "D": 0.83, "A": 1.47},
    "validation": {"H": 1.53, "D": 0.80, "A": 1.47},
    "confirmation": {"H": 1.34, "D": 0.70, "A": 1.24},
}

#: 复现门金值（§4「同 E-52 执行」；票 05 面金值——重建面逐位对账）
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
IDENT_TOL = 1e-10  # Σ_o d≡0/Σ_o a≡0 浮点容差（概率单位）
_STREAM_BATCH = 500_000
_EVENT_BATCH = 200_000
_H_DIR = 0  # 判读方向维=H（备案 §2）


def _season_idx(name: str) -> int:
    return ALL_SEASONS.index(name)


WINDOW_IDX = {
    "search": tuple(_season_idx(s) for s in RESIDUAL_SEASONS),
    "validation": tuple(_season_idx(s) for s in VAL_SEASONS),
    "confirmation": tuple(_season_idx(s) for s in CONF_SEASONS),
}


# ---------------------------------------------------------------------------
# 纯函数缝（单测面）
# ---------------------------------------------------------------------------


def trimmed_mean(vals: np.ndarray, fraction: float) -> float:
    """对称截尾均值（每侧 ⌊fraction·n⌋ 本；fraction=0.2、n=3 退化为普通均值）。"""
    n = vals.size
    k = int(fraction * n)
    if 2 * k >= n:
        raise SystemExit(f"截尾比例过大：fraction={fraction} n={n}（两侧截尽）")
    s = np.sort(vals)
    return float(s[k : n - k].mean())


def median_of(vals: list[float]) -> float:
    """中位（偶数取中间两数均值；E-55 consensus_odds.med 同式）。"""
    xs = sorted(vals)
    n = len(xs)
    return xs[n // 2] if n % 2 else 0.5 * (xs[n // 2 - 1] + xs[n // 2])


def consensus_from_odds(triples: list[tuple[float, float, float]]) -> np.ndarray | None:
    """top-8 收盘原始赔率三元组集 → 逐向中位赔率 → 简单归一（备案 §3）。

    不足 5 书=None（基线不可得——供给机械剔除留痕）。
    """
    if len(triples) < CONSENSUS_MIN_BOOKS:
        return None
    med = np.array([median_of([t[j] for t in triples]) for j in range(3)])
    inv = 1.0 / med
    return inv / inv.sum()


def pit_baselines(
    d: np.ndarray, cells: np.ndarray, seasons: np.ndarray, n_seasons: int
) -> tuple[np.ndarray, np.ndarray]:
    """μ̂ PIT 构造（§1 铁律；纯函数——PIT 断言测试的钉死面）。

    返回 (mu_hat, has_residual)：
    - mu_hat[i] = 该行所在格**过去季**（season < 本行季）d 的 expanding 均值；
    - has_residual[i] = 过去有 ≥PIT_MIN_PAST_SEASONS 个**有数据**季，且本行
      季 ≥RESIDUAL_START_IDX（首两季只建基线是其退化情形：0/1 个过去季
      恒不满足）。
    未来季数据不进入任何 μ̂（断言测试：突变未来行 → 早期残差逐位不变）。
    """
    n_cells = int(cells.max()) + 1
    cnt = np.zeros((n_cells, n_seasons), dtype=np.int64)
    sum_d = np.zeros((n_cells, n_seasons, 3))
    np.add.at(cnt, (cells, seasons), 1)
    for j in range(3):
        np.add.at(sum_d[:, :, j], (cells, seasons), d[:, j])
    cnt_pos = (cnt > 0).astype(np.int64)
    cum_cnt = np.cumsum(cnt, axis=1) - cnt  # 过去季累计（不含本季）
    cum_sum = np.cumsum(sum_d, axis=1) - sum_d
    past_data_seasons = np.cumsum(cnt_pos, axis=1) - cnt_pos
    mu_season = np.where(
        (cum_cnt > 0)[:, :, None],
        cum_sum / np.maximum(cum_cnt, 1)[:, :, None],
        np.nan,
    )
    mu_hat = mu_season[cells, seasons]
    ok = past_data_seasons[cells, seasons] >= PIT_MIN_PAST_SEASONS
    ok &= seasons >= RESIDUAL_START_IDX  # 首两季只建基线（§1 铁律字面）
    return mu_hat, ok


def cond_probs(log_baseline: np.ndarray, z_feat: np.ndarray, lam: float) -> np.ndarray:
    """条件化概率 q'_o ∝ p̄_o·exp(λ·z_o)（E-40/E-52 同式）。"""
    lg = log_baseline + lam * z_feat
    lg = lg - lg.max(axis=1, keepdims=True)
    ex = np.exp(lg)
    return ex / ex.sum(axis=1, keepdims=True)


def one_sided_p(stat: float, sign: int) -> float:
    """冻结方向单侧 p（sign=+1：H1 stat>0）。"""
    return float(stats.norm.sf(sign * stat))


def clustered_mean_reading(delta: np.ndarray, clusters: np.ndarray) -> dict[str, Any]:
    """均值+聚类 SE（CR1 G/(G−1)）+单侧 z（H1 mean>0；E-52 同式）。"""
    labels, inv = np.unique(clusters, return_inverse=True)
    g = labels.size
    if g < 2 or delta.size < 2:
        raise SystemExit("聚类面不足——SE 不可算，停止上报")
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


def plain_t_reading(delta: np.ndarray) -> dict[str, Any]:
    """plain 配对 t（E-40 主形式共报；H1 mean>0）。"""
    n = delta.size
    mean = float(delta.mean())
    se = float(np.std(delta, ddof=1) / math.sqrt(n))
    if se == 0.0:
        return {"n": n, "mean": mean, "se": se, "t": None, "p_t": 1.0}
    t = mean / se
    return {"n": n, "mean": mean, "se": se, "t": t, "p_t": float(stats.t.sf(t, n - 1))}


def dm1_reading(delta: np.ndarray) -> dict[str, Any]:
    """DM(滞后 1) 共报（E-40/E-52 同式；正=改善方向）。"""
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
    """逐行 RPS 均值（E-40/E-52 同式，共报口径）。"""
    ch = prob[:, 0]
    cd = prob[:, 0] + prob[:, 1]
    oh = (outcome == 0).astype(float)
    od = (outcome <= 1).astype(float)
    return float(np.mean(0.5 * ((ch - oh) ** 2 + (cd - od) ** 2)))


def stratified_z(y: np.ndarray, probs: np.ndarray, strata: np.ndarray) -> dict[str, Any]:
    """分层 z（H-A2 主判/H-A3 事件组随报；E=Σp̄、V=Σp̄(1−p̄)，单侧 H1 z>0）。"""
    labels = np.unique(strata)
    o_tot = e_tot = v_tot = 0.0
    per_stratum: dict[str, dict[str, float]] = {}
    for lab in labels:
        sel = strata == lab
        n_l = int(sel.sum())
        o = float(y[sel].sum())
        e = float(probs[sel].sum())
        v = float((probs[sel] * (1.0 - probs[sel])).sum())
        o_tot, e_tot, v_tot = o_tot + o, e_tot + e, v_tot + v
        per_stratum[str(lab)] = {
            "n": n_l,
            "o": o,
            "e": e,
            "v": v,
            "rate_obs": o / n_l,
            "rate_exp": e / n_l,
        }
    if v_tot <= 0.0:
        raise SystemExit("分层方差为零——统计不可算，停止上报")
    z = (o_tot - e_tot) / math.sqrt(v_tot)
    return {
        "n": int(y.size),
        "n_strata": int(labels.size),
        "o": o_tot,
        "e": e_tot,
        "v": v_tot,
        "z": z,
        "p": one_sided_p(z, 1),
        "per_stratum": per_stratum,
    }


def calibrated_binomial(y: np.ndarray, probs: np.ndarray) -> dict[str, Any]:
    """符号检验（H-A2 共报）：W=主胜数 vs 市场校准零 q̄=p̄ 池化均值（备案 §5）。"""
    n = int(y.size)
    w = int(y.sum())
    q_bar = float(probs.mean())
    if not 0.0 < q_bar < 1.0:
        return {"n": n, "w": w, "q_bar": q_bar, "p": 1.0, "note": "退化零（q̄∉(0,1)）"}
    return {
        "n": n,
        "w": w,
        "q_bar": q_bar,
        "expected_w": n * q_bar,
        "p": float(stats.binom.sf(w - 1, n, q_bar)),
    }


def two_sample_z(r1: np.ndarray, r0: np.ndarray) -> dict[str, Any]:
    """两样本 z（H-A3 主判；合并方差，双侧——「偏离」无预注册方向）。"""
    n1, n0 = r1.size, r0.size
    if n1 < 2 or n0 < 2:
        raise SystemExit("两样本面不足——停止上报")
    m1, m0 = float(r1.mean()), float(r0.mean())
    s2 = ((n1 - 1) * r1.var(ddof=1) + (n0 - 1) * r0.var(ddof=1)) / (n1 + n0 - 2)
    if s2 <= 0.0:
        raise SystemExit("合并方差为零——两样本 z 不可算，停止上报")
    se = math.sqrt(s2 * (1.0 / n1 + 1.0 / n0))
    z = (m1 - m0) / se
    return {
        "n_event": n1,
        "n_nonevent": n0,
        "mean_event": m1,
        "mean_nonevent": m0,
        "diff": m1 - m0,
        "se": se,
        "z": z,
        "p_two_sided": float(2.0 * stats.norm.sf(abs(z))),
    }


def sign_test_p(w: int, n: int) -> float:
    """精确二项符号检验（H-A4 主判；H0 P=0.5，单侧 H1 P>0.5）。"""
    if n <= 0:
        return 1.0
    return float(stats.binom.sf(w - 1, n, 0.5))


def jsonify(obj: Any) -> Any:
    """numpy → JSON 安全类型（递归；NaN→None 只出现在无残差格诊断位）。"""
    if isinstance(obj, dict):
        return {str(k): jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonify(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj) if np.isfinite(obj) else None
    if isinstance(obj, np.ndarray):
        return jsonify(obj.tolist())
    return obj


# ---------------------------------------------------------------------------
# 数据装载（全程只读；E-52 消费红线读侧自守）
# ---------------------------------------------------------------------------


@dataclass
class Panel:
    """top-8 分析面板：书概率 + LOO 共识 + 原始赔率 + 收盘时点。"""

    book_idx: np.ndarray
    league_idx: np.ndarray
    season_idx: np.ndarray
    cell_idx: np.ndarray
    match_code: np.ndarray
    kickoff: np.ndarray
    outcome: np.ndarray
    boundary: np.ndarray
    pub_ms: np.ndarray  # 收盘观测时点（面 published_at，epoch ms；H-A4 τ_b）
    p: np.ndarray  # (n,3) 书去水归一概率（简单归一主锚）
    odds: np.ndarray  # (n,3) 原始收盘赔率（top-8 中位共识基线用）
    loo: np.ndarray  # (n,3) 全书面 LOO 共识（E-52 同式）
    league_names: tuple[str, ...]
    label: str

    def d(self, direction: int) -> np.ndarray:
        """一阶偏差 d_{b,m,o}=p̂−p̄^LOO（§1；E-52 同式）。"""
        return self.p[:, direction] - self.loo[:, direction]

    def window(self, name: str) -> np.ndarray:
        return np.isin(self.season_idx, WINDOW_IDX[name])

    def league_of(self, cell: int) -> str:
        return self.league_names[cell % N_LEAGUES]

    def book_of(self, cell: int) -> str:
        return ca.TOP8_BOOK_NAMES[cell // N_LEAGUES]


def _kickoff_iso(ms: int) -> str:
    """epoch ms → UTC ISO（面 kickoff_utc 同格式；日界字符串比较用）。"""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class LoadedFace:
    """装载产物：top-8 面板 + 水印 + 2627 监测计数 + 场号映射。"""

    main: Panel
    watermark: str | None
    last_full_run_at: str | None
    monitor_2627: dict[str, Any]
    sid_of_match: list[str]


def load_face(db_path: Path, duck_con: duckdb.DuckDBPyConnection) -> LoadedFace:
    """流式装载面（E-52 replay.py load_face 逐式 + pub_ms/odds 保留）。

    红线自守：odds>1.0；已赛 join 比分+kickoff<读数日；1617/2627 季不入
    面板（2627 零门零 p 监测计数）；共识=场内全部有效书（766 书面）简单
    归一概率均值、LOO 去自身；场内有效书 ≥5。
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
        resolved, unmatched = ca._resolve_books(duck_con, ca.TOP8_BOOK_NAMES)  # noqa: SLF001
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
                continue  # 1617 断档/2627 进行季不入面板
            kms_i = int(kms)
            if _kickoff_iso(kms_i) >= ANALYSIS_DATE_ISO:
                continue  # kickoff 早于分析日（读数日自筛）
            outcome = 0 if int(hg) > int(ag) else (1 if int(hg) == int(ag) else 2)
            elig[str(sid)] = (ALL_SEASONS.index(str(season)), outcome, kms_i)

        league_to_idx = {name: i for i, name in enumerate(face_leagues)}
        match_codes = sorted(elig)
        sid_of_match = list(match_codes)
        match_code_of = {sid: i for i, sid in enumerate(match_codes)}
        n_match = len(match_codes)
        k_cnt = np.zeros(n_match, dtype=np.int64)
        s_simple = np.zeros((n_match, 3))

        keep: dict[str, list[Any]] = {
            k: []
            for k in (
                "book",
                "league",
                "season",
                "match",
                "kick",
                "outcome",
                "boundary",
                "pub",
                "ph",
                "odds",
            )
        }
        monitor_rows = 0
        monitor_sids: set[str] = set()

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
            vmask = np.array([str(r[0]) in match_code_of for r in batch], dtype=bool) & valid
            if not vmask.any():
                continue
            vsel = np.flatnonzero(vmask)
            mcode = np.array([match_code_of[str(batch[i][0])] for i in vsel], dtype=np.int64)
            boundary = np.array([batch[i][8] == batch[i][4] for i in vsel], dtype=bool)
            pub_ms = np.array(
                [
                    int(datetime.fromisoformat(str(batch[i][8])).timestamp() * 1000)
                    for i in vsel
                ],
                dtype=np.int64,
            )
            inv = np.stack([1.0 / oh[vsel], 1.0 / od[vsel], 1.0 / oa[vsel]], axis=1)
            ph = inv / inv.sum(axis=1, keepdims=True)  # §1.1 简单归一主锚
            k_cnt += np.bincount(mcode, minlength=n_match)
            for j in range(3):
                s_simple[:, j] += np.bincount(mcode, weights=ph[:, j], minlength=n_match)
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
                keep["pub"].append(pub_ms[tmask])
                keep["ph"].append(ph[tmask])
                keep["odds"].append(np.stack([oh[t], od[t], oa[t]], axis=1))
    finally:
        rconn.close()

    book = np.concatenate(keep["book"])
    league = np.concatenate(keep["league"])
    season = np.concatenate(keep["season"])
    match = np.concatenate(keep["match"])
    kick = np.concatenate(keep["kick"])
    outcome = np.concatenate(keep["outcome"])
    boundary = np.concatenate(keep["boundary"])
    pub_ms = np.concatenate(keep["pub"])
    ph = np.vstack(keep["ph"])
    odds = np.vstack(keep["odds"])
    cell = book * N_LEAGUES + league

    ok = k_cnt[match] >= CONSENSUS_MIN_BOOKS  # 共识可用性地板（场内有效书 ≥5）
    book, league, season = book[ok], league[ok], season[ok]
    match, cell = match[ok], cell[ok]
    kick, outcome, boundary = kick[ok], outcome[ok], boundary[ok]
    pub_ms, ph, odds = pub_ms[ok], ph[ok], odds[ok]
    loo = (s_simple[match] - ph) / (k_cnt[match] - 1)[:, None]

    main = Panel(
        book_idx=book,
        league_idx=league,
        season_idx=season,
        cell_idx=cell,
        match_code=match,
        kickoff=kick,
        outcome=outcome,
        boundary=boundary,
        pub_ms=pub_ms,
        p=ph,
        odds=odds,
        loo=loo,
        league_names=tuple(face_leagues),
        label="main（简单归一主锚；top-8 行）",
    )
    return LoadedFace(
        main=main,
        watermark=watermark,
        last_full_run_at=last_full,
        monitor_2627={
            "season": SEASON_2627,
            "valid_odds_rows": monitor_rows,
            "distinct_sids": len(monitor_sids),
            "note": "主判排除、零门零 p，转前向监测（§4）",
        },
        sid_of_match=sid_of_match,
    )


# ---------------------------------------------------------------------------
# 复现门（§4 fail-loud）与恒等式内检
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
            "复现门失败（§4 同 E-52 执行：不复现=立即停止上报，禁止换设计自修）："
            + "; ".join(f"{n}：{d}" for n, _, d in failed)
        )
    return report


def identity_checks(panel: Panel, a: np.ndarray | None = None) -> dict[str, Any]:
    """恒等式内检（违例即停）：Σ_o d≡0、Σ_o a≡0（残差继承）、归一。"""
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
    out: dict[str, Any] = {
        "max_abs_sum_d": max_abs_sum,
        "max_abs_prob_sum_dev": prob_dev,
    }
    if a is not None:
        a_sum = float(np.max(np.abs(a.sum(axis=1))))
        if a_sum > IDENT_TOL:
            raise SystemExit(f"恒等式 Σ_o a≡0 违例：max|Σa|={a_sum:.3e}")
        out["max_abs_sum_a"] = a_sum
    return out


# ---------------------------------------------------------------------------
# 变量构造（§1：μ̂/残差/ā/rev）
# ---------------------------------------------------------------------------


@dataclass
class AnomalyFace:
    """残差变量面：残差行 + 场级聚合 + μ̂ 统计。"""

    a: np.ndarray  # (n_res,3) 残差 a=d−μ̂（仅 has_residual 行）
    rows: np.ndarray  # 残差行在面板中的行号（升序）
    mu_hat: np.ndarray  # (n_res,3) 行级 μ̂（性格基线）
    a_bar: dict[int, np.ndarray]  # match_code -> ā_t（3 向量；K≥3 场）
    k_res: dict[int, int]  # match_code -> K_t（残差书数）
    rev: dict[int, int]  # match_code -> rev_t（H 向反转书数）
    res_rows_by_match: dict[int, list[int]] = field(default_factory=dict)  # 残差行分组


def build_anomaly(panel: Panel) -> AnomalyFace:
    """μ̂ PIT 构造 + 残差 + 场级聚合（§1 逐字；纯 E-52 面板消费）。"""
    d_all = panel.p - panel.loo  # (n,3)
    mu_hat, ok = pit_baselines(d_all, panel.cell_idx, panel.season_idx, len(ALL_SEASONS))
    rows = np.flatnonzero(ok)
    a = d_all[rows] - mu_hat[rows]
    # PIT 双算路内检：抽 32 行暴力重算 μ̂（只扫该格过去季行）逐位对账
    rng = np.random.default_rng(20261126)
    probe = rng.choice(rows, size=min(32, rows.size), replace=False)
    for i in probe:
        cell, season = panel.cell_idx[i], panel.season_idx[i]
        sel = (panel.cell_idx == cell) & (panel.season_idx < season)
        assert np.unique(panel.season_idx[sel]).size >= PIT_MIN_PAST_SEASONS
        brute = d_all[sel].mean(axis=0)
        if not np.allclose(brute, mu_hat[i], atol=1e-15, rtol=0.0):
            raise SystemExit(f"PIT 双算路不一致（行 {i}）：μ̂ 主路/暴力路不匹配")
    a_bar: dict[int, np.ndarray] = {}
    k_res: dict[int, int] = {}
    rev: dict[int, int] = {}
    res_rows_by_match: dict[int, list[int]] = {}
    order = np.argsort(panel.match_code[rows], kind="stable")
    sorted_rows = rows[order]
    sorted_matches = panel.match_code[sorted_rows]
    bounds = np.flatnonzero(np.r_[True, sorted_matches[1:] != sorted_matches[:-1]])
    groups = np.split(np.arange(sorted_rows.size), bounds[1:])
    for g in groups:
        m = int(sorted_matches[g[0]])
        k = int(g.size)
        k_res[m] = k
        res_rows_by_match[m] = [int(x) for x in sorted_rows[g]]
        if k < K_MIN_BOOKS:
            continue  # K≥3 护栏：不足 3 本不产场级聚合（09 先例）
        block = a[g]  # (k,3)
        a_bar[m] = np.array([trimmed_mean(block[:, j], TRIM_FRACTION) for j in range(3)])
        sign_a = np.sign(block[:, _H_DIR])
        sign_mu = np.sign(mu_hat[sorted_rows[g]][:, _H_DIR])
        rev[m] = int(np.count_nonzero((sign_a * sign_mu) < 0))
    return AnomalyFace(
        a=a,
        rows=rows,
        mu_hat=mu_hat[rows],
        a_bar=a_bar,
        k_res=k_res,
        rev=rev,
        res_rows_by_match=res_rows_by_match,
    )


def match_baseline_consensus(panel: Panel) -> dict[int, np.ndarray]:
    """场级 top-8 收盘共识 p̄（原始赔率逐向中位→简单归一；≥5 书，备案 §3）。"""
    out: dict[int, np.ndarray] = {}
    order = np.argsort(panel.match_code, kind="stable")
    sorted_match = panel.match_code[order]
    bounds = np.flatnonzero(np.r_[True, sorted_match[1:] != sorted_match[:-1]])
    for b0, b1 in zip(bounds, np.r_[bounds[1:], sorted_match.size], strict=True):
        m = int(sorted_match[b0])
        sel = order[b0:b1]
        triples = [tuple(map(float, panel.odds[i])) for i in sel]
        cons = consensus_from_odds(triples)
        if cons is not None:
            out[m] = cons
    return out


# ---------------------------------------------------------------------------
# H-A1（E-40 仪器形态）：λ* 选择 + 验证/确认窗读数
# ---------------------------------------------------------------------------


def _ha1_window_matches(
    panel: Panel, anomaly: AnomalyFace, baseline: dict[int, np.ndarray], window: str
) -> dict[int, int]:
    """H-A1 面场集：窗内、K≥3、基线可得 → match→代表行（任意残差行）。"""
    mask = panel.window(window)
    out: dict[int, int] = {}
    for m, rows in anomaly.res_rows_by_match.items():
        if m not in anomaly.a_bar or m not in baseline:
            continue
        i = rows[0]
        if mask[i]:
            out[m] = i
    return out


def ha1_select_lambda(
    panel: Panel,
    anomaly: AnomalyFace,
    baseline: dict[int, np.ndarray],
) -> tuple[float, np.ndarray, np.ndarray, dict[str, Any]]:
    """搜索窗（残差季 3 季）：z 标准化冻结 + λ* 逐季向前 CV（并列取更小）。

    标准化=搜索窗 ā 逐向均值/SD（E-52 H-D2 Standardizer 同构）；CV 评季=
    搜索窗第 2 季起（首季无先验不评——E-52 同款）。
    """
    wmatches = _ha1_window_matches(panel, anomaly, baseline, "search")
    if not wmatches:
        raise SystemExit("H-A1 搜索窗为空——供给异常，停止上报")
    abar = np.vstack([anomaly.a_bar[m] for m in wmatches])
    mu = abar.mean(axis=0)
    sd = abar.std(axis=0, ddof=1)
    if np.any(sd <= 0):
        raise SystemExit("H-A1 搜索窗 ā SD≤0——统计不可算，停止上报")
    seasons_sorted = sorted(WINDOW_IDX["search"])
    cv_losses: dict[float, list[float]] = {t: [] for t in TAU_GRID}
    for season in seasons_sorted[1:]:
        rows = [(m, i) for m, i in wmatches.items() if panel.season_idx[i] == season]
        if not rows:
            raise SystemExit("H-A1 CV 评季为空——供给异常，停止上报")
        for t in TAU_GRID:
            losses = []
            for m, i in rows:
                q = cond_probs(
                    np.log(baseline[m][None, :]),
                    ((anomaly.a_bar[m] - mu) / sd)[None, :],
                    t,
                )[0]
                losses.append(-math.log(q[int(panel.outcome[i])]))
            cv_losses[t].append(float(np.mean(losses)))
    lam_star = min(TAU_GRID, key=lambda t: (float(np.mean(cv_losses[t])), t))
    diag = {
        "cv_mean_loss": {str(t): float(np.mean(v)) for t, v in cv_losses.items()},
        "z_mu_search": mu.tolist(),
        "z_sd_search": sd.tolist(),
        "n_search_matches": len(wmatches),
    }
    return lam_star, mu, sd, diag


def ha1_read_window(
    panel: Panel,
    anomaly: AnomalyFace,
    baseline: dict[int, np.ndarray],
    window: str,
    lam_star: float,
    mu: np.ndarray,
    sd: np.ndarray,
) -> dict[str, Any]:
    """H-A1 指定窗读数（validation/confirmation 各只调用一次；一读不回头）。

    单元=(场,书)对按场聚类（E-52 §3.3-F2 同款；ā/p̄ 为场级、行内复制，
    聚类 SE 吸收场内复制——等效按 K_t 加权的场级读数）。
    """
    if window not in ("validation", "confirmation"):
        raise SystemExit(f"ha1_read_window 非法窗：{window}")
    wmatches = _ha1_window_matches(panel, anomaly, baseline, window)
    if not wmatches:
        raise SystemExit(f"H-A1 {window} 窗为空——供给异常，停止上报")
    deltas: list[float] = []
    cluster_of: list[int] = []
    base_probs: list[np.ndarray] = []
    adj_probs: list[np.ndarray] = []
    outcomes: list[int] = []
    for m, i in wmatches.items():
        z = (anomaly.a_bar[m] - mu) / sd
        q = cond_probs(np.log(baseline[m])[None, :], z[None, :], lam_star)[0]
        o = int(panel.outcome[i])
        delta = -math.log(baseline[m][o]) + math.log(q[o])
        for _ in anomaly.res_rows_by_match[m]:
            deltas.append(delta)
            cluster_of.append(m)
            base_probs.append(baseline[m])
            adj_probs.append(q)
            outcomes.append(o)
    delta = np.array(deltas)
    reading = clustered_mean_reading(delta, np.array(cluster_of))
    order_idx = np.lexsort((np.array(cluster_of), np.array(outcomes)))
    return {
        "window": window,
        "lambda": lam_star,
        "n": reading["n"],
        "n_matches": reading["n_clusters"],
        "mean_delta_nats": reading["mean"],
        "se_clustered_nats": reading["se_cl"],
        "z": reading["z"],
        "p_clustered": reading["p_cl"],
        "mde80_nats": MDE80_K * reading["se_cl"],
        "plain_t": plain_t_reading(delta),
        "dm1": dm1_reading(delta[order_idx]),
        "rps_baseline": rps_mean(np.vstack(base_probs), np.array(outcomes)),
        "rps_adjusted": rps_mean(np.vstack(adj_probs), np.array(outcomes)),
    }


# ---------------------------------------------------------------------------
# H-A2 / H-A3（验证窗主读数 + 幸存者确认复读）
# ---------------------------------------------------------------------------


def ha2_reading(
    panel: Panel, anomaly: AnomalyFace, baseline: dict[int, np.ndarray], window: str
) -> dict[str, Any]:
    """H-A2：a_H>0 行与赛果主胜（分层 z 主判 + 符号检验共报，备案 §5）。"""
    mask = panel.window(window)
    y: list[int] = []
    probs: list[float] = []
    strata: list[str] = []
    for q, r in enumerate(anomaly.rows):
        if anomaly.a[q, _H_DIR] <= 0:
            continue  # 注册形态：a_t>0（比自己的习惯更看好主队）
        m = int(panel.match_code[r])
        if m not in baseline:
            continue
        if not mask[r]:
            continue
        y.append(int(panel.outcome[r] == 0))
        probs.append(float(baseline[m][0]))
        strata.append(panel.league_names[int(panel.league_idx[r])])
    if not y:
        raise SystemExit(f"H-A2 {window} 窗为空——供给异常，停止上报")
    y_arr, p_arr = np.array(y), np.array(probs)
    reading = stratified_z(y_arr, p_arr, np.array(strata))
    return {
        "window": window,
        "n": reading["n"],
        "stratified_z": {k: v for k, v in reading.items() if k != "per_stratum"},
        "per_league": reading["per_stratum"],
        "sign_test": calibrated_binomial(y_arr, p_arr),
    }


def ha3_reading(
    panel: Panel, anomaly: AnomalyFace, baseline: dict[int, np.ndarray], window: str
) -> dict[str, Any]:
    """H-A3：rev_t≥3 反转事件二元比较（两样本 z 主判 + 事件组分层随报）。"""
    mask = panel.window(window)
    r_event: list[float] = []
    r_nonevent: list[float] = []
    y_ev: list[int] = []
    p_ev: list[float] = []
    strata_ev: list[str] = []
    n_rev_dist: dict[int, int] = {}
    for m, rows in anomaly.res_rows_by_match.items():
        if anomaly.k_res.get(m, 0) < K_MIN_BOOKS or m not in baseline:
            continue
        i0 = rows[0]
        if not mask[i0]:
            continue
        rev = anomaly.rev.get(m, 0)
        n_rev_dist[rev] = n_rev_dist.get(rev, 0) + 1
        resid = float(panel.outcome[i0] == 0) - float(baseline[m][0])
        if rev >= K_MIN_BOOKS:
            r_event.append(resid)
            y_ev.append(int(panel.outcome[i0] == 0))
            p_ev.append(float(baseline[m][0]))
            strata_ev.append(panel.league_names[int(panel.league_idx[i0])])
        else:
            r_nonevent.append(resid)
    if not r_event or not r_nonevent:
        raise SystemExit(f"H-A3 {window} 窗事件/对照面为空——供给异常，停止上报")
    two = two_sample_z(np.array(r_event), np.array(r_nonevent))
    ev_strat = stratified_z(np.array(y_ev), np.array(p_ev), np.array(strata_ev))
    return {
        "window": window,
        "n_events": len(r_event),
        "n_nonevents": len(r_nonevent),
        "rev_distribution": {str(k): v for k, v in sorted(n_rev_dist.items())},
        "two_sample": two,
        "event_group_stratified_z": {k: v for k, v in ev_strat.items() if k != "per_stratum"},
        "event_group_per_league": ev_strat["per_stratum"],
    }


# ---------------------------------------------------------------------------
# H-A4（领先性：异常方向 → 后续共识移动方向）
# ---------------------------------------------------------------------------


@dataclass
class HA4Face:
    """H-A4 面原料：sid→(书→pH 步进函数) + sid→(书→pH 收盘)。"""

    step: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]]
    close: dict[str, dict[str, float]]


def ha4_load_close_rows_by_sid(
    db_path: Path, sids: Any
) -> dict[str, dict[str, float]]:
    """H-A4 场面收盘行：sid → (书 → pH 收盘归一)。全部书面（排除哨兵价）。"""
    out: dict[str, dict[str, float]] = {sid: {} for sid in sids}
    if not out:
        return out
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = rconn.execute(
            "SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away FROM book_close_alignment"
        )
        while True:
            batch = cur.fetchmany(_STREAM_BATCH)
            if not batch:
                break
            for sid, book, oh, od, oa in batch:
                target = out.get(str(sid))
                if target is None:
                    continue
                try:
                    fh, fd, fa = float(oh), float(od), float(oa)
                except (TypeError, ValueError):
                    continue
                if not (fh > 1.0 and fd > 1.0 and fa > 1.0):
                    continue  # 读侧自守：哨兵价行不进共识面
                inv = np.array([1.0 / fh, 1.0 / fd, 1.0 / fa])
                target[str(book)] = float(inv[0] / inv.sum())
    finally:
        rconn.close()
    return out


def _ha4_accum() -> dict[str, Any]:
    """H-A4 流式累积器（逐 sid 核心共用；单测走 HA4Face 面）。"""
    return {
        "wins": 0,
        "n": 0,
        "ties": 0,
        "dropped_supply": 0,
        "drifts": [],
        "a_hs": [],
        "per_league": {},
    }


def _ha4_sid_core(
    rows_spec: list[tuple[str, int, float, str]],
    close_m: dict[str, float] | None,
    step_m: dict[str, tuple[np.ndarray, np.ndarray]] | None,
    acc: dict[str, Any],
) -> None:
    """单 sid 的 H-A4 核心：per (场,书 b) 漂移方向 vs 异常方向。

    rows_spec=[(书名, τ_b ms, a_H, 联赛)]；S_b=τ_b 前已有三元组且有收盘行
    的他书（|S_b|≥5，固定书集消进出台阶伪影）；漂移=mean_{c∈S_b}
    (pH_c(收盘)−pH_c(τ_b))；成功=sign(漂移)==sign(a_H)。平局（零漂移/零
    异常）按符号检验惯例剔除计数。
    """
    if close_m is None or step_m is None or not close_m or not step_m:
        acc["dropped_supply"] += len(rows_spec)
        return
    for book_name, tau, a_h, lg in rows_spec:
        drifts_c: list[float] = []
        for c, ph_close in close_m.items():
            if c == book_name:
                continue  # LOO：排除该书自身（与 d/a 共识口径同源）
            fn = step_m.get(c)
            if fn is None:
                continue
            times, phs = fn
            pos = bisect.bisect_right(times, tau) - 1
            if pos < 0:
                continue  # c 在 τ_b 前无三元组（不入 S_b）
            drifts_c.append(ph_close - float(phs[pos]))
        if len(drifts_c) < CONSENSUS_MIN_BOOKS:
            acc["dropped_supply"] += 1
            continue
        drift = float(np.mean(drifts_c))
        if drift == 0.0 or a_h == 0.0:
            acc["ties"] += 1
            continue
        acc["n"] += 1
        acc["drifts"].append(drift)
        acc["a_hs"].append(a_h)
        bucket = acc["per_league"].setdefault(lg, [0, 0])
        bucket[1] += 1
        if np.sign(drift) == np.sign(a_h):
            acc["wins"] += 1
            bucket[0] += 1


def _ha4_finalize(acc: dict[str, Any], window: str) -> dict[str, Any]:
    """H-A4 读数组装（精确二项符号检验 H0 P=0.5 单侧）。"""
    n = int(acc["n"])
    if n <= 0:
        raise SystemExit(f"H-A4 {window} 窗为空——供给异常，停止上报")
    wins = int(acc["wins"])
    return {
        "window": window,
        "n": n,
        "wins": wins,
        "ties_dropped": int(acc["ties"]),
        "dropped_supply": int(acc["dropped_supply"]),
        "p_sign": sign_test_p(wins, n),
        "rate": wins / n,
        "mean_abs_drift_pp": float(np.mean(np.abs(acc["drifts"])) * 100),
        "mean_abs_a_pp": float(np.mean(np.abs(acc["a_hs"])) * 100),
        "per_league": {
            lg: {"wins": v[0], "n": v[1]} for lg, v in sorted(acc["per_league"].items())
        },
    }


def ha4_reading(
    panel: Panel,
    anomaly: AnomalyFace,
    face4: HA4Face,
    sid_of_match: list[str],
    window: str,
) -> dict[str, Any]:
    """H-A4 面 API 读数（单测路径：HA4Face 直给；生产走 ha4_stream）。

    E-06 红线：收盘在此为结果变量（漂移终点），非条件基线。
    """
    mask = panel.window(window)
    rows_by_sid: dict[str, list[tuple[str, int, float, str]]] = {}
    for q, r in enumerate(anomaly.rows):
        if not mask[r]:
            continue
        m = int(panel.match_code[r])
        rows_by_sid.setdefault(sid_of_match[m], []).append(
            (
                ca.TOP8_BOOK_NAMES[int(panel.book_idx[r])],
                int(panel.pub_ms[r]),
                float(anomaly.a[q, _H_DIR]),
                panel.league_names[int(panel.league_idx[r])],
            )
        )
    acc = _ha4_accum()
    for sid, spec in rows_by_sid.items():
        _ha4_sid_core(spec, face4.close.get(sid), face4.step.get(sid), acc)
    return _ha4_finalize(acc, window)


def ha4_stream(
    duck_con: duckdb.DuckDBPyConnection,
    db_path: Path,
    panel: Panel,
    anomaly: AnomalyFace,
    sid_of_match: list[str],
    window: str,
) -> dict[str, Any]:
    """H-A4 生产路径：事件流**单次扫描逐场结算**（O(单场) 内存）。

    事件资格：market=1x2、完整三元组、odds>1.0、published ≤ kickoff、
    (t, source_order) 序（面收盘 arg_max 同键——同刻并列 source_order
    后行胜）。ORDER BY sid 流式消费，sid 切界即建该场步进函数并结算
    该场全部 (场,书) 行后释放——不落整面步进函数（内存护栏）。
    """
    mask = panel.window(window)
    rows_by_sid: dict[str, list[tuple[str, int, float, str]]] = {}
    for q, r in enumerate(anomaly.rows):
        if not mask[r]:
            continue
        m = int(panel.match_code[r])
        rows_by_sid.setdefault(sid_of_match[m], []).append(
            (
                ca.TOP8_BOOK_NAMES[int(panel.book_idx[r])],
                int(panel.pub_ms[r]),
                float(anomaly.a[q, _H_DIR]),
                panel.league_names[int(panel.league_idx[r])],
            )
        )
    if not rows_by_sid:
        raise SystemExit(f"H-A4 {window} 窗为空——供给异常，停止上报")
    close_rows = ha4_load_close_rows_by_sid(db_path, rows_by_sid.keys())
    acc = _ha4_accum()
    sids = sorted(rows_by_sid)

    times_acc: dict[str, list[int]] = {}
    ph_acc: dict[str, list[float]] = {}
    cur_sid: str | None = None

    def finalize_sid(sid: str) -> None:
        nonlocal times_acc, ph_acc
        step_m: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        for book, times in times_acc.items():
            if not times:
                continue
            arr_t = np.array(times, dtype=np.int64)
            arr_p = np.array(ph_acc[book], dtype=float)
            # 同刻多笔（source_order 序）→ 每刻保留最后一笔（arg_max 同键）
            keep = np.r_[arr_t[1:] != arr_t[:-1], True]
            step_m[book] = (arr_t[keep], arr_p[keep])
        _ha4_sid_core(rows_by_sid.get(sid, []), close_rows.get(sid), step_m, acc)
        times_acc, ph_acc = {}, {}

    cur = duck_con.execute(
        """
        SELECT e.sid, e.bookmaker_id, epoch_ms(e.published_at),
               e.odds_home, e.odds_draw, e.odds_away
        FROM odds_change_event e
        JOIN fixture_universe f ON f.sid = e.sid
        WHERE e.market = '1x2'
          AND e.published_at IS NOT NULL
          AND e.odds_home IS NOT NULL AND e.odds_draw IS NOT NULL AND e.odds_away IS NOT NULL
          AND e.odds_home > 1.0 AND e.odds_draw > 1.0 AND e.odds_away > 1.0
          AND epoch_ms(e.published_at) <= epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai')
          AND e.sid IN (SELECT unnest(?))
        ORDER BY e.sid, e.bookmaker_id, epoch_ms(e.published_at), e.source_order
        """,  # noqa: S608 表/列名全字面量；sids=参数
        [sids],
    )
    while True:
        batch = cur.fetchmany(_EVENT_BATCH)
        if not batch:
            break
        for sid, book, t_ms, oh, od, oa in batch:
            s, b = str(sid), str(book)
            if s != cur_sid:
                if cur_sid is not None:
                    finalize_sid(cur_sid)
                cur_sid = s
                times_acc, ph_acc = {}, {}
            if b not in close_rows.get(s, {}):
                continue  # 非场面收盘书：不入步进面
            if b not in times_acc:
                times_acc[b] = []
                ph_acc[b] = []
            inv = 1.0 / oh + 1.0 / od + 1.0 / oa
            ph_acc[b].append((1.0 / oh) / inv)
            times_acc[b].append(int(t_ms))
    if cur_sid is not None:
        finalize_sid(cur_sid)
    return _ha4_finalize(acc, window)


# ---------------------------------------------------------------------------
# BH 族（m_full=4 双报）与判决词（§3 两向）
# ---------------------------------------------------------------------------

HYPOTHESIS_LABELS: dict[str, str] = {
    "H-A1": "ā 异常条件增量",
    "H-A2": "异常方向→赛果方向",
    "H-A3": "反转事件 rev≥3",
    "H-A4": "异常书领先性",
}


def family_bh(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """m_full=4 单家族 BH 双分母（供给=假设级 n，地板 200 统一，备案 §8）。"""
    cands = [
        Candidate(key=str(r["key"]), p=float(r["p"]), supply=float(r.get("n", 0)))
        for r in rows
    ]
    dual: DualDenominatorBH = bh_with_supply_filter(
        cands, supply_ok=lambda c: c.supply >= SUPPLY_FLOOR, alpha=BH_ALPHA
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


def verdicts(family: dict[str, Any]) -> dict[str, Any]:
    """§3 判决词两向（预冻结）：任一 BH adj≤0.05 ⇒ 候选信号；全阴 ⇒ 双层阴性。"""
    survivors = list(family["survivors"])
    if survivors:
        word = (
            "方向A：风格残差异常=候选信号（"
            + "、".join(f"{k}（{HYPOTHESIS_LABELS[k]}）" for k in survivors)
            + " BH adj≤0.05，方向如预注册）——登记转验证票（下注层不自动开，"
            "任何向选择层迁移另立 prereg 过晋升检查单）"
        )
    else:
        word = (
            "方向B：已搜索空间内未发现（四假设 BH 全阴）——E-52 升级为"
            "「一阶+二阶双层阴性」，书商分歧族收档，重开走 L-30 五类"
        )
    return {
        "verdict": word,
        "direction": "A" if survivors else "B",
        "survivors": survivors,
        "hypothesis_words": {
            k: (
                "BH 幸存（方向如预注册）"
                if k in family["survivors"]
                else (
                    "供给 no-show（n<200，p=1.0 机械留痕）"
                    if any(r[0] == k for r in family["removed"])
                    else "阴性（BH adj>0.05）"
                )
            )
            for k in HYPOTHESIS_LABELS
        },
        "只测不押": (
            "零 EV 候选、零下注面主张（§3：下注层不自动开）；任何向选择层迁移"
            "须另立 prereg 过模板 §3 晋升检查单（含 JC 可购面 E-13 同构警告）"
        ),
        "read_once_note": "单次历史回放一读不回头（§4）；确认窗只对幸存者读一次",
    }


# ---------------------------------------------------------------------------
# 功效补齐（§4：σ_d 复用 E-52 带 + 异常 σ 单独补；只入功效不入判据）
# ---------------------------------------------------------------------------


def power_readout(panel: Panel, anomaly: AnomalyFace, hyps: dict[str, Any]) -> dict[str, Any]:
    """异常 σ 一次性读数 + 各假设 MDE₈₀（实测 SE 闭式；只入功效）。"""
    a = anomaly.a
    seasons = panel.season_idx[anomaly.rows]
    out: dict[str, Any] = {"sigma_a_pp": {}, "e52_sd_band_pp": E52_SD_BAND_PP}
    for window in ("search", "validation", "confirmation"):
        sel = np.isin(seasons, WINDOW_IDX[window])
        out["sigma_a_pp"][window] = {
            DIRECTIONS[j]: float(np.std(a[sel, j], ddof=1)) * 100 for j in range(3)
        }
    abar_stack = np.vstack(list(anomaly.a_bar.values()))
    out["sigma_abar_pp"] = {
        DIRECTIONS[j]: float(np.std(abar_stack[:, j], ddof=1)) * 100 for j in range(3)
    }
    out["mde80"] = {
        "H-A1_nats": hyps.get("H-A1", {}).get("mde80_nats"),
        "H-A2_pp_on_mean": (
            MDE80_K
            * math.sqrt(hyps["H-A2"]["stratified_z"]["v"])
            / hyps["H-A2"]["stratified_z"]["n"]
            * 100
            if "H-A2" in hyps
            else None
        ),
        "H-A3_pp_on_diff": (
            MDE80_K * hyps["H-A3"]["two_sample"]["se"] * 100 if "H-A3" in hyps else None
        ),
        "H-A4_pp_on_rate": (2.8 * 0.5 / math.sqrt(hyps["H-A4"]["n"]) * 100 if "H-A4" in hyps else None),
    }
    out["note"] = "只入功效不入判据（§4）；σ_d 参照带=E-52 票 17 报告 §3 实测"
    return out


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=str(_REPO_ROOT / "data/goalx-research-fm26.db"), help="研究库路径"
    )
    parser.add_argument(
        "--reports-dir",
        default=str(_REPO_ROOT / "docs/plans/feature-mining-20261115/reports"),
    )
    parser.add_argument(
        "--supply-csv",
        default=str(Path(__file__).resolve().parent / "supply_events.csv"),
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
        say("[0/7] fail-loud 复现门（§4 同 E-52 执行）……")
        gate = reproduction_gate(db_path, duck_con)
        say(f"      门过：{', '.join(k for k in gate if isinstance(gate[k], dict))}")

        say("[1/7] 面装载（odds>1.0/已赛+读数日/共识 ≥5 书；1617/2627 排除）……")
        face = load_face(db_path, duck_con)
        panel = face.main
        say(
            f"      top-8 行 {panel.p.shape[0]}（场 {np.unique(panel.match_code).size}）；"
            f"2627 监测 {face.monitor_2627}"
        )

        say("[2/7] μ̂ PIT 构造+残差/反转/聚合变量（§1 铁律；双算路内检）……")
        anomaly = build_anomaly(panel)
        identity = identity_checks(panel, anomaly.a)
        say(
            f"      残差行 {anomaly.rows.size}/{panel.p.shape[0]}（首两季只建基线）；"
            f"ā 场 {len(anomaly.a_bar)}（K≥3）；恒等式 {identity}"
        )

        say("[3/7] 场级 top-8 收盘共识基线（原始赔率中位→归一，≥5 书）……")
        baseline = match_baseline_consensus(panel)
        say(f"      基线可得场 {len(baseline)}/{np.unique(panel.match_code).size}")

        say("[4/7] H-A1 仪器（搜索窗标准化+λ* 向前 CV → 验证窗主读数）……")
        lam_star, mu, sd, lam_diag = ha1_select_lambda(panel, anomaly, baseline)
        ha1_val = ha1_read_window(panel, anomaly, baseline, "validation", lam_star, mu, sd)
        say(
            f"      λ*={lam_star}（CV {lam_diag['cv_mean_loss']}）；验证 n="
            f"{ha1_val['n']}（场 {ha1_val['n_matches']}） Δ={ha1_val['mean_delta_nats']:+.6f}"
            f" z={ha1_val['z']:+.3f} p={ha1_val['p_clustered']:.4g}"
        )

        say("[5/7] H-A2/H-A3 验证窗读数……")
        ha2 = ha2_reading(panel, anomaly, baseline, "validation")
        say(
            f"      H-A2：n={ha2['n']} 分层 z={ha2['stratified_z']['z']:+.3f}"
            f" p={ha2['stratified_z']['p']:.4g}｜符号检验 W={ha2['sign_test']['w']}"
            f"/{ha2['sign_test']['n']} q̄={ha2['sign_test']['q_bar']:.4f}"
            f" p={ha2['sign_test']['p']:.4g}"
        )
        ha3 = ha3_reading(panel, anomaly, baseline, "validation")
        say(
            f"      H-A3：事件 {ha3['n_events']}（rev 分布 {ha3['rev_distribution']}）"
            f" diff={ha3['two_sample']['diff']:+.6f} z={ha3['two_sample']['z']:+.3f}"
            f" p={ha3['two_sample']['p_two_sided']:.4g}"
        )

        say("[6/7] H-A4 事件流拉取+读数（LOO 共识 τ_b→收盘漂移方向；逐场结算）……")
        ha4 = ha4_stream(duck_con, db_path, panel, anomaly, face.sid_of_match, "validation")
        say(
            f"      H-A4：n={ha4['n']}（平局剔 {ha4['ties_dropped']}、供给剔 "
            f"{ha4['dropped_supply']}） 胜率={ha4['rate']:.4f} p={ha4['p_sign']:.4g}"
        )

        say("[6b/7] BH 族（m_full=4 双报）+ 判决词（§3 两向）……")
        family_rows = [
            {"key": "H-A1", "p": ha1_val["p_clustered"], "n": ha1_val["n"]},
            {"key": "H-A2", "p": ha2["stratified_z"]["p"], "n": ha2["n"]},
            {"key": "H-A3", "p": ha3["two_sample"]["p_two_sided"], "n": ha3["n_events"]},
            {"key": "H-A4", "p": ha4["p_sign"], "n": ha4["n"]},
        ]
        family = family_bh(family_rows)
        verdict = verdicts(family)
        say(
            f"      m_full={family['m_full']} m_filtered={family['m_filtered']} "
            f"幸存={family['survivors']}｜{verdict['verdict']}"
        )

        confirmations: dict[str, Any] = {}
        if "H-A1" in family["survivors"]:
            say("[6c/7] H-A1 确认窗一次触碰（幸存者，E-40 §4.2）……")
            confirmations["H-A1"] = ha1_read_window(
                panel, anomaly, baseline, "confirmation", lam_star, mu, sd
            )
            confirmations["H-A1"]["confirmed"] = bool(confirmations["H-A1"]["z"] > CONFIRM_Z_GATE)
            say(
                f"      确认 n={confirmations['H-A1']['n']} "
                f"z={confirmations['H-A1']['z']:+.3f} "
                f"confirmed={confirmations['H-A1']['confirmed']}"
            )
        if "H-A2" in family["survivors"]:
            confirmations["H-A2"] = ha2_reading(panel, anomaly, baseline, "confirmation")
        if "H-A3" in family["survivors"]:
            confirmations["H-A3"] = ha3_reading(panel, anomaly, baseline, "confirmation")
        if "H-A4" in family["survivors"]:
            say("[6d/7] H-A4 确认窗事件流拉取（幸存者，只报不判）……")
            confirmations["H-A4"] = ha4_stream(
                duck_con, db_path, panel, anomaly, face.sid_of_match, "confirmation"
            )

        say("[7/7] 功效补齐（σ_a 单独补+E-52 带参照；只入功效）+ 落盘……")
        hyps = {"H-A1": ha1_val, "H-A2": ha2, "H-A3": ha3, "H-A4": ha4}
        power = power_readout(panel, anomaly, hyps)
        say(
            f"      σ_a(H) 验证窗 {power['sigma_a_pp']['validation']['H']:.3f}pp"
            f"（E-52 s_d 带 1.53pp 参照）；MDE₈₀ 见 JSON"
        )
        k_arr = np.array(
            [anomaly.k_res.get(int(m), 0) for m in np.unique(panel.match_code)], dtype=int
        )
        vals, cnts = np.unique(k_arr, return_counts=True)
        supply_csv = Path(args.supply_csv)
        with supply_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, lineterminator="\n")
            writer.writerow(["hypothesis", "n_validation", "detail"])
            writer.writerow(["H-A1", ha1_val["n"], f"matches={ha1_val['n_matches']}"])
            writer.writerow(["H-A2", ha2["n"], "a_H>0 行"])
            writer.writerow(
                ["H-A3", ha3["n_events"], f"rev 分布 {ha3['rev_distribution']}"]
            )
            writer.writerow(
                [
                    "H-A4",
                    ha4["n"],
                    f"ties={ha4['ties_dropped']} supply_drop={ha4['dropped_supply']}",
                ]
            )
            for lg, v in ha3["event_group_per_league"].items():
                writer.writerow(
                    [f"H-A3|league|{lg}", v["n"], f"O={v['o']:.0f} E={v['e']:.2f}"]
                )

        payload = {
            "ticket": "26-e59-anomaly",
            "read_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
            "analysis_date": ANALYSIS_DATE_ISO,
            "prereg": (
                "docs/plans/feature-mining-20261115/research/26-e59-style-anomaly-prereg.md"
            ),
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
            "monitor_2627": face.monitor_2627,
            "variables": {
                "n_panel_rows": int(panel.p.shape[0]),
                "n_residual_rows": int(anomaly.rows.size),
                "n_abar_matches": len(anomaly.a_bar),
                "pit_rule": (
                    f"μ̂=过去季 expanding 均值；≥{PIT_MIN_PAST_SEASONS} 有数据过去季；"
                    "首两季只建基线"
                ),
                "mu_hat_summary": {
                    "mean_abs_pp_H": float(np.mean(np.abs(anomaly.mu_hat[:, _H_DIR])) * 100),
                    "share_positive_H": float(np.mean(anomaly.mu_hat[:, _H_DIR] > 0)),
                },
                "k_distribution": {str(int(v)): int(c) for v, c in zip(vals, cnts, strict=True)},
            },
            "lambda_selection": lam_diag,
            "hypotheses": hyps,
            "family": family,
            "verdicts": verdict,
            "confirmations": confirmations,
            "power": power,
            "frozen_gates": {
                "windows": {
                    "search_residual": RESIDUAL_SEASONS,
                    "validation": VAL_SEASONS,
                    "confirmation": CONF_SEASONS,
                },
                "pit_min_past_seasons": PIT_MIN_PAST_SEASONS,
                "k_min_books": K_MIN_BOOKS,
                "trim_fraction": TRIM_FRACTION,
                "bh_alpha": BH_ALPHA,
                "m_full": 4,
                "supply_floor": SUPPLY_FLOOR,
                "consensus_min_books": CONSENSUS_MIN_BOOKS,
                "tau_grid": TAU_GRID,
                "confirm_z": CONFIRM_Z_GATE,
            },
        }
        out_json = reports_dir / "26-e59-anomaly.json"
        out_txt = reports_dir / "26-raw-output.txt"
        with out_json.open("w", encoding="utf-8") as f:
            json.dump(jsonify(payload), f, ensure_ascii=False, indent=2)
        with out_txt.open("w", encoding="utf-8") as f:
            f.write(_summary_text(payload))
        say(f"      JSON {out_json}")
        say(f"      TXT {out_txt}")
        say(f"      供给表 {supply_csv}")
    finally:
        duck_con.close()
    return 0


def _summary_text(payload: dict[str, Any]) -> str:
    """stdout/落盘摘要（全部核心数字随行）。"""
    hyps = payload["hypotheses"]
    a1, a2, a3, a4 = hyps["H-A1"], hyps["H-A2"], hyps["H-A3"], hyps["H-A4"]
    fam = payload["family"]
    lines = [
        f"E-59 风格残差异常读数摘要（读数日 {payload['analysis_date']}；单次回放一读不回头）",
        f"复现门：{json.dumps(payload['reproduction_gate'], ensure_ascii=False)}",
        f"恒等式：{json.dumps(payload['identity_checks'], ensure_ascii=False)}",
        (
            f"变量：{json.dumps({k: v for k, v in payload['variables'].items() if k != 'k_distribution'}, ensure_ascii=False)}"
        ),
        f"K 分布：{json.dumps(payload['variables']['k_distribution'], ensure_ascii=False)}",
        f"λ* 选择：{json.dumps(payload['lambda_selection'], ensure_ascii=False)}",
        (
            f"H-A1：n={a1['n']}（场 {a1['n_matches']}） Δ={a1['mean_delta_nats']:+.6f}"
            f" SE_cl={a1['se_clustered_nats']:.6f} z={a1['z']:+.3f} p={a1['p_clustered']:.4g}"
            f" MDE80={a1['mde80_nats']:.6f}｜plain t={a1['plain_t'].get('t')} "
            f"p={a1['plain_t'].get('p_t'):.4g}｜DM(1)={a1['dm1'].get('dm')} "
            f"p={a1['dm1'].get('p_dm'):.4g}｜RPS {a1['rps_baseline']:.6f}/{a1['rps_adjusted']:.6f}"
        ),
        (
            f"H-A2：n={a2['n']} 分层 z={a2['stratified_z']['z']:+.3f}"
            f"（O={a2['stratified_z']['o']:.0f} E={a2['stratified_z']['e']:.0f}）"
            f" p={a2['stratified_z']['p']:.4g}｜符号检验 W={a2['sign_test']['w']}"
            f"/{a2['sign_test']['n']} q̄={a2['sign_test']['q_bar']:.4f} p={a2['sign_test']['p']:.4g}"
        ),
        (
            f"H-A3：事件 {a3['n_events']} 对照 {a3['n_nonevents']} diff="
            f"{a3['two_sample']['diff']:+.6f} z={a3['two_sample']['z']:+.3f}"
            f" p={a3['two_sample']['p_two_sided']:.4g}｜事件组分层 z="
            f"{a3['event_group_stratified_z']['z']:+.3f}"
        ),
        (
            f"H-A4：n={a4['n']} 胜率={a4['rate']:.4f} p={a4['p_sign']:.4g}"
            f"（平局剔 {a4['ties_dropped']} 供给剔 {a4['dropped_supply']}；"
            f"mean|drift|={a4['mean_abs_drift_pp']:.4f}pp mean|a_H|={a4['mean_abs_a_pp']:.4f}pp）"
        ),
        (
            f"BH 族：m_full={fam['m_full']} m_filtered={fam['m_filtered']} "
            f"adj_filtered={json.dumps(fam['adj_p_filtered'], ensure_ascii=False)}"
            f" 幸存={fam['survivors']}｜全分母={fam['survivors_full']}"
        ),
        f"判决：{payload['verdicts']['verdict']}",
    ]
    for k, c in payload["confirmations"].items():
        if k == "H-A1":
            lines.append(
                f"确认｜H-A1：n={c['n']} Δ={c['mean_delta_nats']:+.6f} z={c['z']:+.3f} "
                f"confirmed={c['confirmed']}"
            )
        elif k == "H-A2":
            lines.append(
                f"确认｜H-A2：n={c['n']} z={c['stratified_z']['z']:+.3f} "
                f"p={c['stratified_z']['p']:.4g}"
            )
        elif k == "H-A3":
            lines.append(
                f"确认｜H-A3：事件 {c['n_events']} z={c['two_sample']['z']:+.3f} "
                f"p={c['two_sample']['p_two_sided']:.4g}"
            )
        elif k == "H-A4":
            lines.append(f"确认｜H-A4：n={c['n']} 胜率={c['rate']:.4f} p={c['p_sign']:.4g}")
    lines.append(f"功效：{json.dumps(payload['power']['sigma_a_pp'], ensure_ascii=False)}")
    lines.append(f"2627 监测：{json.dumps(payload['monitor_2627'], ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
