#!/usr/bin/env python3
"""票 34（feature-mining）· E-59 条件对比验证（净全局校准）——冻结协议单次回放脚本。

圣经（逐字执行、零协议改动）：prereg-31
``docs/plans/feature-mining-20261115/research/34-e59-contrast-prereg.md``
（2026-11-15 协调者冻结）。主判：d_H>0 面内 a_H>0 vs a_H≤0 条件对比（净
全局校准后的组间残差差，聚类 CR1 推断单侧 0.05）+Shin/概率规范基线臂；
独立复现臂：AH 半整数恒等腿面同设计（市场半独立）；μ̂ 分年代漂移稳健性
随行（审查 W5）。判决词两向照 prereg：条件对比显著（聚类 adj≤0.05 且 AH
腿同向）⇒「风格残差」升级；不显著 ⇒ E-59 降格为「一阶楔子复合体监测项」
验证收档（2627 前向监测保留）。

先例复用（零改动，importlib 按路径装载审计件）：

- 票 26 ``26-e59-anomaly/anomaly.py``：面装载（load_face）/μ̂ PIT
  （pit_baselines）/残差（build_anomaly）/top-8 中位共识基线
  （match_baseline_consensus）/复现门（reproduction_gate）/恒等式内检
  （identity_checks）。
- 票 30 ``30-e63-parity/e63_lib.py``：AH 半整数恒等腿口径（devig_binary
  主队覆盖概率 + leg_prob 客腿**取补**——E-63 F1 教训）、恒等线（srct
  +0.5 主腿 ≡ 1x2 主胜）、pearson_corr/median_plain。
- ``goalx_backend.odds_math.shin_implied``：Shin 去水正典实现（公平盘
  退化朴素归一）。

实现约定备案（prereg-31 未显式钉死处，逐条；板惯例「未列项随推荐值」，
均不动门槛/判据/判决词）：

1. **判读窗**：主判=验证窗 {2022-23, 2023-24}（E-59 判决键同窗，同设计
   =同窗）；确认窗 {2024-25, 2025-26} 只报不判（E-59 先例）；μ̂ PIT 季
   阶梯 1718–2526 与 E-59 逐字同（1617 断档/2627 进行季排除）。
2. **净全局校准**：对比面（d_H>0 全体行，两组池化）上 intercept-logit
   再校准 q_H=expit(logit(p̄_H)+γ)，score 方程 Σ(y−q)=0 求根（brentq，
   单调唯一）——γ 为两组**公共**位移，不吸组间差；再校准后池化均值残差
   恒为 0（构造绊线，违例即停），组间残差差 Δ=mean(r|a_H>0)−mean(r|
   a_H≤0) 即净校准增量。γ 逐臂重估（主锚/Shin/AH 各自面）；未校准
   Δ_raw 与面级失校 mean(y−p̄) 随报（对账 E-59 判别诊断 +0.756pp/
   +0.24pp 谱系）。
3. **组定义**：d_H>0 严格 >0；a_H>0 vs a_H≤0（≤0 含零，prereg 字面）。
   行单元=(场,书)残差行（E-59 H-A2 同单元），场聚类 CR1 为主判；行
   独立两样本 z（合并方差，单侧 H1 Δ>0）只共报（协调者钉：行独立只共报）。
4. **Shin/概率规范基线臂**：同一对比面同一分组同一推断，基线换
   shin_implied(top-8 中位收盘三元组)（≥5 书地板同主锚）；判据键=主锚
   对比（聚类 p≤0.05）+AH 腿同向（判决词两向字面），Shin 臂随行解读
   （规范依赖性注记，不独立翻判决）。
5. **AH 复现臂（恒等腿面内生重建，市场半独立）**：行=(收盘线恰在恒等
   线的 AH 书,场)；π_b=devig_binary(水位)（主队覆盖概率）；市场基线
   π̄_AH=恒等线书中位（地板 ≥3 书，E-63 备案 2）；d_b=π_b−LOO 均值
   （AH 空间排自身，均值共识=E-59 共识口径同式）；μ̂ PIT 逐字同式
   （(AH 书,联赛) 格、expanding、≥2 有数据过去季、首两季只建基线）；
   a_b=d_b−μ̂；对比面 d_b>0、组 a_b>0 vs ≤0、结局 y=1[主胜]（恒等
   事件）、基线 π̄_AH、同校准同推断。恒等线=srct +0.5 主腿（≡1x2 主胜，
   E-63 冻结口径）；**客腿（srct −0.5）市场概率=1−devig_binary 中位
   （取补，E-63 F1 教训钉死）+逐腿 corr(π_AH 腿, π_1x2 对应向)>0
   fail-loud 门**（门腿=全恒等面逐场对，1x2 侧=E-59 top-8 中位共识，
   违例即停）；srct 线符号自检（+0.5 主腿结算 ≡ 1x2 主胜逐场对账，
   违例>0 即停）。
6. **分年代稳健性（W5）**：验证窗分季（2223/2324）子读数随行 + 确认窗
   随行 + μ̂ 分母组成账（逐季 LOO 共识有效书数均值/面书商数/μ̂ 量级与
   正号率——书商组成跨年代漂移的读侧账）。
7. **供给**：prereg-31 未列供给门（E-63 的 200 地板系其 §4 明文，本票
   无）；组 n 随报，任一组 <200 行=薄对照层注记（不翻判决、只入报告
   判读边界）。
8. **E-06 红线**：收盘共识在本票=市场概率基线（E-59 H-A2 同用法——
   校准检验的条件分布），非任何漂移/领先性读数的目标变量；不涉 H-A4
   形态。
9. **消费红线自守**（E-59 装载器自带）：odds>1.0/已赛 join 比分/kickoff<
   读数日/1617+2627 排除/共识 ≥5 书；AH 侧 published≤kickoff、(t,
   source_order) 序=面收盘 arg_max 同键（E-63 同式）、水位>0 有效。
10. **面重建**：worktree 本地 ``data/goalx-research-fm34.db``
   （``book-close-align --full``）+四道复现门金值逐位（E-52/E-59 同值）；
   语料 duckdb 只读。

用法：``uv run python docs/plans/feature-mining-20261115/research/34-e59-contrast/contrast.py
[--db data/goalx-research-fm34.db] [--reports-dir docs/plans/feature-mining-20261115/reports]``
"""

from __future__ import annotations

import argparse
import importlib.util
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
from scipy.optimize import brentq

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data import close_alignment as ca  # noqa: E402
from goalx_backend.data.corpus_duckdb import corpus_duckdb_path  # noqa: E402
from goalx_backend.odds_math import shin_implied  # noqa: E402

# ---------------------------------------------------------------------------
# 先例件按路径装载（审计码零改动复用；缺件=fail-loud）
# ---------------------------------------------------------------------------


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"先例件装载失败：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


anomaly = _load_module(
    "fm26_anomaly_e59",
    _REPO_ROOT / "docs/plans/feature-mining-20261115/research/26-e59-anomaly/anomaly.py",
)
e63 = _load_module(
    "fm30_e63_lib",
    _REPO_ROOT / "docs/plans/feature-mining-20261115/research/30-e63-parity/e63_lib.py",
)

# ---------------------------------------------------------------------------
# 冻结常量（prereg-31 逐字 + E-59/E-63 先例同值；不得调整）
# ---------------------------------------------------------------------------

#: 判读窗（备案 §1；E-59 判决窗同界）
VAL_SEASONS: tuple[str, ...] = anomaly.VAL_SEASONS  # ("2022-23", "2023-24")
CONF_SEASONS: tuple[str, ...] = anomaly.CONF_SEASONS  # ("2024-25", "2025-26")
ALL_SEASONS: tuple[str, ...] = anomaly.ALL_SEASONS  # 1718–2526
ANALYSIS_DATE_ISO = anomaly.ANALYSIS_DATE_ISO  # 2026-11-15T00:00:00Z（同读数日）
_ANALYSIS_MS = int(datetime.fromisoformat(ANALYSIS_DATE_ISO).timestamp() * 1000)
PIT_MIN_PAST_SEASONS = anomaly.PIT_MIN_PAST_SEASONS  # 2
CONSENSUS_MIN_BOOKS = anomaly.CONSENSUS_MIN_BOOKS  # 5（1x2 共识地板）
IDENT_TOL = anomaly.IDENT_TOL
_H_DIR = anomaly._H_DIR  # noqa: SLF001 — 判读方向维=H（E-59 注册语义，先例常量直引）

#: 主判门（prereg-31 字面）：聚类 CR1 单侧 0.05
ALPHA_ONE_SIDED = 0.05

#: AH 恒等面（E-63 冻结口径：srct 正线主让；+0.5 主腿 ≡ 1x2 主胜）
AH_HOME_LINE_SRCT = 0.5
AH_AWAY_LINE_SRCT = -0.5
AH_MARKET_MIN_BOOKS = e63.AH_MARKET_MIN_BOOKS  # 3（E-63 备案 2 地板）

#: 净全局校准（备案 §2）：intercept-logit 求根区间 + 池化残差绊线
_CAL_GAMMA_BOUNDS = (-12.0, 12.0)
_PROB_CLIP = 1e-12
_CAL_POOLED_RESID_TOL = 1e-9


# ---------------------------------------------------------------------------
# 纯函数缝（单测面）
# ---------------------------------------------------------------------------


def _logit(p: np.ndarray) -> np.ndarray:
    p_c = np.clip(p, _PROB_CLIP, 1.0 - _PROB_CLIP)
    return np.log(p_c / (1.0 - p_c))


def _expit(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-x))


def fit_global_calibration(p_bar: np.ndarray, y: np.ndarray) -> float:
    """intercept-logit 再校准 γ：score 方程 Σ(y−q(γ))=0 的唯一根（brentq）。

    q=expit(logit(p̄)+γ) 关于 γ 单调 ⇒ score 单调减 ⇒ 唯一根。再校准后
    池化均值残差恒为 0（净全局校准的构造保证；单测钉死）。
    """
    eta = _logit(np.asarray(p_bar, dtype=float))
    y_arr = np.asarray(y, dtype=float)

    def score(gamma: float) -> float:
        return float(np.sum(y_arr - _expit(eta + gamma)))

    lo, hi = _CAL_GAMMA_BOUNDS
    s_lo, s_hi = score(lo), score(hi)
    if s_lo == 0.0:
        return lo
    if s_hi == 0.0:
        return hi
    if s_lo * s_hi > 0.0:
        raise SystemExit(f"全局校准 γ 求根越界：score({lo})={s_lo} score({hi})={s_hi}")
    return float(brentq(score, lo, hi, xtol=1e-13))


def calibrated_probs(p_bar: np.ndarray, gamma: float) -> np.ndarray:
    """q_H=expit(logit(p̄_H)+γ)（逐行公共位移）。"""
    return _expit(_logit(np.asarray(p_bar, dtype=float)) + gamma)


def clustered_contrast_reading(
    r: np.ndarray, grp: np.ndarray, clusters: np.ndarray
) -> dict[str, Any]:
    """组间残差差的聚类 CR1 推断（主判；单侧 H1 Δ>0）。

    Δ=mean(r|g=1)−mean(r|g=0)；聚类影响函数 u_m=S1_m/n1−S0_m/n0（Σu=Δ），
    Var(Δ)=G/(G−1)·Σ(u_m−ū)²（CR1，E-59 clustered_mean_reading 同式推广）。
    行独立两样本 z（合并方差，单侧同向）只共报（fail-closed：退化 p=1.0）。
    """
    if r.size != grp.size or r.size != clusters.size:
        raise SystemExit("contrast 面长度不一致——停止上报")
    sel1, sel0 = grp == 1, grp == 0
    n1, n0 = int(sel1.sum()), int(sel0.sum())
    if n1 < 2 or n0 < 2:
        raise SystemExit(f"对比组面不足（n1={n1} n0={n0}）——统计不可算，停止上报")
    mean1, mean0 = float(r[sel1].mean()), float(r[sel0].mean())
    delta = mean1 - mean0
    labels, inv = np.unique(clusters, return_inverse=True)
    g = int(labels.size)
    if g < 2:
        raise SystemExit("聚类面不足（G<2）——SE 不可算，停止上报")
    s1 = np.bincount(inv, weights=r * sel1, minlength=g)
    s0 = np.bincount(inv, weights=r * sel0, minlength=g)
    u = s1 / n1 - s0 / n0
    u_bar = float(u.mean())
    if abs(float(u.sum()) - delta) > 1e-9 * max(1.0, abs(delta)):
        raise SystemExit(f"聚类影响函数不闭合：Σu={u.sum()} Δ={delta}")
    se_cl = math.sqrt(float(np.dot(u - u_bar, u - u_bar)) * g / (g - 1))
    if se_cl <= 0.0:
        raise SystemExit("聚类 SE=0——统计不可算，停止上报")
    z_cl = delta / se_cl
    s2 = ((n1 - 1) * float(r[sel1].var(ddof=1)) + (n0 - 1) * float(r[sel0].var(ddof=1))) / (
        n1 + n0 - 2
    )
    se_row = math.sqrt(s2 * (1.0 / n1 + 1.0 / n0))
    if se_row > 0.0:
        z_row, p_row = delta / se_row, float(stats.norm.sf(delta / se_row))
    else:
        z_row, p_row = None, 1.0
    return {
        "n": int(r.size),
        "n_group_pos": n1,
        "n_group_nonpos": n0,
        "n_clusters": g,
        "mean_pos": mean1,
        "mean_nonpos": mean0,
        "delta": delta,
        "se_cl": se_cl,
        "z_cl": z_cl,
        "p_cl": float(stats.norm.sf(z_cl)),
        "se_row": se_row,
        "z_row": z_row,
        "p_row": p_row,
    }


def shin_consensus_from_odds(triples: list[tuple[float, float, float]]) -> np.ndarray | None:
    """Shin 规范基线臂：top-8 中位收盘三元组 → Shin 去水（≥5 书地板同主锚）。

    shin_implied=生产正典（公平盘退化朴素归一）；返回三向概率（和=1）。
    """
    if len(triples) < CONSENSUS_MIN_BOOKS:
        return None
    med = [anomaly.median_of([t[j] for t in triples]) for j in range(3)]
    return np.array(shin_implied((med[0], med[1], med[2])), dtype=float)


def verdict_words(main_reading: dict[str, Any], ah_reading: dict[str, Any]) -> dict[str, Any]:
    """判决词两向（prereg-31 逐字预冻结）。

    条件对比显著（聚类 adj≤0.05 且 AH 腿同向）⇒「风格残差」升级；否则
    ⇒降格「一阶楔子复合体监测项」验证收档（2627 前向监测保留）。
    """
    sig = bool(main_reading["p_cl"] <= ALPHA_ONE_SIDED and ah_reading["delta"] > 0.0)
    if sig:
        word = (
            "条件对比显著（聚类 adj≤0.05 且 AH 腿同向）：残差层在净校准后仍有"
            "增量——E-59「风格残差」升级（维持候选信号身位；下注层不自动开，"
            "任何向选择层迁移另立 prereg 过晋升检查单）"
        )
    else:
        word = (
            "条件对比不显著（增量被全局失校+一阶楔解释）——E-59 降格为"
            "「一阶楔子复合体监测项」，验证收档（2627 前向监测保留）"
        )
    return {
        "significant": sig,
        "verdict": word,
        "gate": {
            "p_cl_main": main_reading["p_cl"],
            "alpha": ALPHA_ONE_SIDED,
            "ah_delta": ah_reading["delta"],
            "ah_same_direction": bool(ah_reading["delta"] > 0.0),
        },
        "只测不押": "零 EV 候选、零下注面主张；向选择层迁移须另立 prereg（E-13 同构警告）",
        "read_once_note": "单次历史回放一读不回头（prereg-31）；确认窗只报不判",
    }


def jsonify(obj: Any) -> Any:
    """numpy → JSON 安全类型（E-59 同式；非有限 float → None）。"""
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
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


# ---------------------------------------------------------------------------
# 1x2 主锚面对比（E-59 面板消费；主判 + Shin 臂 + 分年代/确认随行）
# ---------------------------------------------------------------------------


@dataclass
class ContrastFace:
    """对比面行原料（1x2 主锚或 Shin 臂共用）：行=(场,书)残差行，d_H>0。"""

    r: np.ndarray  # 残差 y−q（校准后）
    grp: np.ndarray  # 1=a_H>0，0=a_H≤0
    match: np.ndarray  # 场聚类键
    y: np.ndarray  # 1[主胜]
    p_bar: np.ndarray  # 未校准基线（读数随行）


def build_contrast_face(
    panel: Any,
    anomaly_face: Any,
    baseline: dict[int, np.ndarray],
    window_idx: tuple[int, ...],
    baseline_kind: str,
) -> tuple[ContrastFace, dict[str, Any]]:
    """指定基线规范的对比面（d_H>0 残差行；净全局校准后残差）。

    baseline_kind ∈ {"simple", "shin"}：simple=E-59 top-8 中位→简单归一
    （主锚）；shin=同中位三元组→Shin 去水（规范基线臂）。
    """
    rows_all = anomaly_face.rows  # 升序（np.flatnonzero）
    m_codes = panel.match_code[rows_all]
    base_keys = np.array(sorted(baseline), dtype=np.int64)
    pos = np.searchsorted(base_keys, m_codes)
    pos_c = np.minimum(pos, base_keys.size - 1)
    has_base = (pos < base_keys.size) & (base_keys[pos_c] == m_codes)
    d_h_rows = panel.p[rows_all, _H_DIR] - panel.loo[rows_all, _H_DIR]
    sel = np.isin(panel.season_idx[rows_all], window_idx) & has_base & (d_h_rows > 0.0)
    row_sel = rows_all[sel]
    if row_sel.size == 0:
        raise SystemExit(f"对比面为空（window={window_idx}, {baseline_kind}）——供给异常，停止上报")
    p_bar = np.array(
        [float(baseline[int(base_keys[p])][_H_DIR]) for p in pos_c[sel]], dtype=float
    )
    y = (panel.outcome[row_sel] == 0).astype(float)
    q_idx = np.searchsorted(rows_all, row_sel)
    a_h = anomaly_face.a[q_idx, _H_DIR]
    grp = (a_h > 0.0).astype(np.int64)
    gamma = fit_global_calibration(p_bar, y)
    r = y - calibrated_probs(p_bar, gamma)
    pooled = float(np.mean(r))
    if abs(pooled) > _CAL_POOLED_RESID_TOL:
        raise SystemExit(f"净校准绊线违例：池化残差 {pooled:.3e} ≠ 0（{baseline_kind}）")
    delta_raw = float(np.mean(y[grp == 1] - p_bar[grp == 1]) - np.mean(y[grp == 0] - p_bar[grp == 0]))
    diag = {
        "baseline_kind": baseline_kind,
        "gamma": gamma,
        "n_rows": int(row_sel.size),
        "miscal_raw_pp": float(np.mean(y - p_bar)) * 100,
        "delta_raw_pp": delta_raw * 100,
        "group_share_pos": float(grp.mean()),
        "mean_abs_aH_pos_pp": float(np.mean(np.abs(a_h[grp == 1])) * 100),
        "mean_abs_aH_nonpos_pp": float(np.mean(np.abs(a_h[grp == 0])) * 100),
        "pooled_residual_after_calibration": pooled,
    }
    return (
        ContrastFace(r=r, grp=grp, match=panel.match_code[row_sel], y=y, p_bar=p_bar),
        diag,
    )


def read_contrast(face: ContrastFace, diag: dict[str, Any], label: str) -> dict[str, Any]:
    """对比读数组装（聚类 CR1 主判 + 行独立共报 + 诊断随行）。"""
    reading = clustered_contrast_reading(face.r, face.grp, face.match)
    out: dict[str, Any] = dict(reading)
    out.update(diag)
    out["label"] = label
    out["o_pos"] = float(face.y[face.grp == 1].sum())
    out["o_nonpos"] = float(face.y[face.grp == 0].sum())
    out["rate_pos"] = float(face.y[face.grp == 1].mean())
    out["rate_nonpos"] = float(face.y[face.grp == 0].mean())
    out["delta_pp"] = reading["delta"] * 100
    out["thin_arm_note"] = (
        "薄对照层（组≤0 n<200）——判读边界注记，不翻判决"
        if min(reading["n_group_pos"], reading["n_group_nonpos"]) < 200
        else None
    )
    return out


def _shin_baselines(panel: Any) -> dict[int, np.ndarray]:
    """场级 Shin 基线（top-8 中位收盘三元组 → shin_implied；≥5 书）。"""
    out: dict[int, np.ndarray] = {}
    order = np.argsort(panel.match_code, kind="stable")
    sorted_match = panel.match_code[order]
    bounds = np.flatnonzero(np.r_[True, sorted_match[1:] != sorted_match[:-1]])
    for b0, b1 in zip(bounds, np.r_[bounds[1:], sorted_match.size], strict=True):
        m = int(sorted_match[b0])
        sel = order[b0:b1]
        triples = [tuple(map(float, panel.odds[i])) for i in sel]
        cons = shin_consensus_from_odds(triples)
        if cons is not None:
            out[m] = cons
    return out


# ---------------------------------------------------------------------------
# μ̂ 分母组成账（W5：书商组成跨年代漂移读侧账；研究库单查）
# ---------------------------------------------------------------------------


def mu_denominator_account(db_path: Path) -> dict[str, Any]:
    """逐季 LOO 共识分母（场内有效书数）均值 + 面书商数（W5 组成漂移账）。

    只读研究库：book_close_alignment 有效价行（三向 odds>1.0）逐场计数，
    按季平均——E-59 μ̂ 分母（全书面 LOO 共识）的组成代理账。
    """
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = rconn.execute(
            """
            SELECT b.season, COUNT(DISTINCT b.sid), AVG(k.n_books)
            FROM book_close_alignment b
            JOIN (
                SELECT sid, COUNT(*) AS n_books
                FROM book_close_alignment
                WHERE odds_home > 1.0 AND odds_draw > 1.0 AND odds_away > 1.0
                GROUP BY sid
            ) k ON k.sid = b.sid
            WHERE b.odds_home > 1.0 AND b.odds_draw > 1.0 AND b.odds_away > 1.0
            GROUP BY b.season
            ORDER BY b.season
            """
        ).fetchall()
        n_books_total = int(
            rconn.execute(
                "SELECT COUNT(DISTINCT bookmaker_id) FROM book_close_alignment"
            ).fetchone()[0]
        )
    finally:
        rconn.close()
    return {
        "per_season_valid_books_avg": {str(s): round(float(avg), 3) for s, _n, avg in rows},
        "per_season_matches": {str(s): int(n) for s, n, _avg in rows},
        "distinct_bookmakers_in_face": n_books_total,
        "note": "μ̂ 分母=全书面 LOO 共识；逐季有效书数均值=W5 组成漂移读侧账",
    }


def mu_hat_era_stats(panel: Any, anomaly_face: Any) -> dict[str, Any]:
    """残差行 μ̂ 逐季量级/正号率（性格基线自身的年代漂移账）。"""
    seasons = panel.season_idx[anomaly_face.rows]
    mu_h = anomaly_face.mu_hat[:, _H_DIR]
    out: dict[str, Any] = {}
    for name in ("validation", "confirmation"):
        sel = np.isin(seasons, anomaly.WINDOW_IDX[name])
        if sel.any():
            out[name] = {
                "mean_abs_pp": float(np.mean(np.abs(mu_h[sel])) * 100),
                "share_positive": float(np.mean(mu_h[sel] > 0)),
            }
    per_season: dict[str, Any] = {}
    for sname in ALL_SEASONS[anomaly.RESIDUAL_START_IDX :]:
        sel = seasons == ALL_SEASONS.index(sname)
        if sel.any():
            per_season[sname] = {
                "n_rows": int(sel.sum()),
                "mean_abs_pp": float(np.mean(np.abs(mu_h[sel])) * 100),
                "share_positive": float(np.mean(mu_h[sel] > 0)),
            }
    out["per_season"] = per_season
    return out


# ---------------------------------------------------------------------------
# AH 恒等腿复现臂（E-63 口径内生重建；市场半独立）
# ---------------------------------------------------------------------------


@dataclass
class AhIdentityFace:
    """AH 恒等腿面：主腿行（+0.5）+两腿市场中位（客腿取补）随账。"""

    book: np.ndarray  # AH 书 id（cell 编码用）
    league: np.ndarray  # 联赛 idx（leagues_names）
    season: np.ndarray  # 季 idx（ALL_SEASONS）
    match: np.ndarray  # 聚类键=ah_sids 下标
    y: np.ndarray  # 1[主胜]（恒等事件）
    pi_b: np.ndarray  # 逐书主腿概率（devig_binary 主队覆盖=主胜概率）
    loo: np.ndarray  # AH 空间 LOO 均值共识（排自身）
    p_bar: np.ndarray  # 市场基线=恒等线书中位（≥3）
    home_med_sid: dict[str, float]
    home_n_sid: dict[str, int]
    away_med_sid: dict[str, float]  # 客胜概率（=1−主队覆盖中位，取补钉死）
    away_n_sid: dict[str, int]
    ah_sids: list[str]
    leagues_names: tuple[str, ...]


def ah_identity_close_rows(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, dict[str, tuple[float, float, float]]]:
    """AH 收盘锚（每书每场末笔 (line, hw, aw)；published≤kickoff、(t,so) 序）。

    E-63 fetch_ah_anchors 收盘锚同式（单锚）；范围=14 联赛×ALL_SEASONS×
    已赛×kickoff<读数日（消费红线同 1x2 面）。
    """
    ordkey = "struct_pack(t := tms, so := source_order)"
    sql = f"""
        WITH k AS (
            SELECT f.sid, f.season, epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') AS kms
            FROM fixture_universe f
            WHERE f.kickoff IS NOT NULL AND f.home_goals IS NOT NULL AND f.away_goals IS NOT NULL
              AND epoch_ms(f.kickoff AT TIME ZONE 'Asia/Shanghai') < {_ANALYSIS_MS}
              AND f.league IN (SELECT unnest(?))
              AND CAST(f.season AS VARCHAR) IN (SELECT unnest(?))
        ), ev AS (
            SELECT e.sid, e.bookmaker_id, k.kms,
                   epoch_ms(e.published_at) AS tms, e.source_order,
                   e.line, e.home_water, e.away_water
            FROM odds_change_event e JOIN k ON k.sid = e.sid
            WHERE e.market = 'ah' AND e.published_at IS NOT NULL
              AND epoch_ms(e.published_at) <= k.kms
        )
        SELECT sid, bookmaker_id,
               arg_max(struct_pack(line := line, hw := home_water, aw := away_water), {ordkey})
        FROM ev GROUP BY sid, bookmaker_id, kms
    """  # noqa: S608 — 表/列名全字面量；联赛/季=模块常量参数
    out: dict[str, dict[str, tuple[float, float, float]]] = {}
    for sid, book, anchor in duck_con.execute(
        sql, [list(ca.CORPUS_SCOPE_LEAGUES), list(ALL_SEASONS)]
    ).fetchall():
        if anchor is None or anchor["line"] is None:
            continue
        out.setdefault(str(sid), {})[str(book)] = (
            float(anchor["line"]),
            float(anchor["hw"]) if anchor["hw"] is not None else float("nan"),
            float(anchor["aw"]) if anchor["aw"] is not None else float("nan"),
        )
    return out


def corr_leg_gate(
    home_med_sid: dict[str, float],
    away_med_sid: dict[str, float],
    x2_baseline_by_sid: dict[str, np.ndarray],
) -> dict[str, Any]:
    """逐腿 corr>0 fail-loud 门（E-63 F1 回归绊线；客腿取补口径的守门员）。

    门腿=全恒等面逐场对：corr(π_AH 主腿, π_1x2 H)>0 且 corr(π_AH 客腿,
    π_1x2 A)>0——客腿漏取补（存主队覆盖概率）corr≈−0.91 必红（E-63 实测）。
    """
    xs_h: list[float] = []
    ys_h: list[float] = []
    xs_a: list[float] = []
    ys_a: list[float] = []
    for sid, pi_ah in home_med_sid.items():
        x2 = x2_baseline_by_sid.get(sid)
        if x2 is not None:
            xs_h.append(pi_ah)
            ys_h.append(float(x2[0]))
    for sid, pi_ah in away_med_sid.items():
        x2 = x2_baseline_by_sid.get(sid)
        if x2 is not None:
            xs_a.append(pi_ah)
            ys_a.append(float(x2[2]))
    corr_home = e63.pearson_corr(xs_h, ys_h)
    corr_away = e63.pearson_corr(xs_a, ys_a)
    if corr_home is None or corr_home <= 0.0:
        raise SystemExit(f"corr 门违例（主腿）：corr(π_AH 主腿, π_1x2 H)={corr_home}——停止上报")
    if corr_away is None or corr_away <= 0.0:
        raise SystemExit(f"corr 门违例（客腿取补口径）：corr(π_AH 客腿, π_1x2 A)={corr_away}——停止上报")
    return {
        "corr_leg_home": corr_home,
        "corr_leg_away": corr_away,
        "corr_pairs_home": len(xs_h),
        "corr_pairs_away": len(xs_a),
    }


def build_ah_identity_face(
    duck_con: duckdb.DuckDBPyConnection,
    x2_baseline_by_sid: dict[str, np.ndarray],
) -> tuple[AhIdentityFace, dict[str, Any]]:
    """AH 恒等腿面装配（E-63 口径；客腿取补 + corr>0 fail-loud 门）。

    门（违例即停）：①srct 线符号自检（+0.5 主腿结算 ≡ 1x2 主胜，逐场
    对账）；②逐腿 corr(π_AH 腿, π_1x2 对应向)>0（E-63 F1 回归绊线——
    客腿漏取补 corr≈−0.91 必红）。
    """
    fixtures: dict[str, tuple[str, str, int, int]] = {}  # sid -> (league, season, hg, ag)
    rows = duck_con.execute(
        f"""
        SELECT sid, league, season, home_goals, away_goals
        FROM fixture_universe
        WHERE kickoff IS NOT NULL AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') < {_ANALYSIS_MS}
          AND league IN (SELECT unnest(?))
          AND CAST(season AS VARCHAR) IN (SELECT unnest(?))
        """,  # noqa: S608 — 同上
        [list(ca.CORPUS_SCOPE_LEAGUES), list(ALL_SEASONS)],
    ).fetchall()
    league_names: list[str] = []
    league_idx_of: dict[str, int] = {}
    for sid, league, season, hg, ag in rows:
        lg, sn = str(league), str(season)
        if lg not in league_idx_of:
            league_idx_of[lg] = len(league_names)
            league_names.append(lg)
        fixtures[str(sid)] = (lg, sn, int(hg), int(ag))

    anchors = ah_identity_close_rows(duck_con)
    acc: dict[str, Any] = {
        "n_fixtures": len(fixtures),
        "n_sid_with_ah": len(anchors),
        "home_leg_book_rows": 0,
        "away_leg_book_rows": 0,
        "matches_home_leg_ok": 0,
        "matches_away_leg_ok": 0,
    }
    sid_list: list[str] = []
    sid_pos: dict[str, int] = {}
    book_ids: dict[str, int] = {}
    rows_match: list[int] = []
    rows_book: list[int] = []
    rows_league: list[int] = []
    rows_season: list[int] = []
    rows_y: list[int] = []
    rows_pi: list[float] = []
    rows_loo: list[float] = []
    rows_pbar: list[float] = []
    away_med_sid: dict[str, float] = {}
    away_n_sid: dict[str, int] = {}
    home_med_sid: dict[str, float] = {}
    home_n_sid: dict[str, int] = {}
    selfcheck_fail = 0

    # F3（correctness）：行按 (sid,book) 排序后聚合——消 duckdb 并行行序在
    # 浮点累加（LOO 和）上的 1 ULP 抖动，保「同库同码确定性重算」逐位成立
    for sid in sorted(fixtures):
        league, season, hg, ag = fixtures[sid]
        books = anchors.get(sid)
        if not books:
            continue
        y_home = 1 if hg > ag else 0
        # srct 线符号自检（E-63 F5 同式）：+0.5 主腿结算 ≡ 1x2 主胜
        if e63.leg_outcome(AH_HOME_LINE_SRCT, "home", hg, ag) != y_home:
            selfcheck_fail += 1
        home_rows: list[tuple[str, float]] = []
        away_rows: list[tuple[str, float]] = []
        for book, (line, hw, aw) in books.items():
            if not math.isfinite(line):
                continue
            if abs(line - AH_HOME_LINE_SRCT) < IDENT_TOL:
                p = e63.devig_binary(hw, aw)
                if p is not None and 0.0 < p < 1.0:
                    home_rows.append((book, p))
            elif abs(line - AH_AWAY_LINE_SRCT) < IDENT_TOL:
                p = e63.devig_binary(hw, aw)
                if p is not None and 0.0 < p < 1.0:
                    away_rows.append((book, p))
        acc["home_leg_book_rows"] += len(home_rows)
        acc["away_leg_book_rows"] += len(away_rows)
        # 客腿市场概率：−0.5 主队覆盖中位 → 客胜概率=**取补**（E-63 F1 钉死）
        if len(away_rows) >= AH_MARKET_MIN_BOOKS:
            med_cover = e63.median_plain([p for _, p in away_rows])
            if med_cover is not None:
                away_med_sid[sid] = 1.0 - med_cover
                away_n_sid[sid] = len(away_rows)
                acc["matches_away_leg_ok"] += 1
        if len(home_rows) < AH_MARKET_MIN_BOOKS:
            continue
        med_home = e63.median_plain([p for _, p in home_rows])
        if med_home is None:
            continue
        acc["matches_home_leg_ok"] += 1
        home_med_sid[sid] = float(med_home)
        home_n_sid[sid] = len(home_rows)
        if sid not in sid_pos:
            sid_pos[sid] = len(sid_list)
            sid_list.append(sid)
        m = sid_pos[sid]
        n = len(home_rows)
        home_rows_sorted = sorted(home_rows)  # F3：书序定序→和/行发射逐位确定
        s_pi = sum(p for _, p in home_rows_sorted)
        for book, p in home_rows_sorted:
            if book not in book_ids:
                book_ids[book] = len(book_ids)
            rows_match.append(m)
            rows_book.append(book_ids[book])
            rows_league.append(league_idx_of[league])
            rows_season.append(ALL_SEASONS.index(season))
            rows_y.append(y_home)
            rows_pi.append(p)
            rows_loo.append((s_pi - p) / (n - 1))
            rows_pbar.append(float(med_home))

    # 逐腿 corr>0 fail-loud 门（门腿=全恒等面逐场对；1x2 侧=E-59 top-8 中位共识）
    gate_acc = corr_leg_gate(home_med_sid, away_med_sid, x2_baseline_by_sid)
    if selfcheck_fail > 0:
        raise SystemExit(f"srct 恒等结算自检违例 {selfcheck_fail} 场——停止上报")
    acc.update(gate_acc)
    acc["identity_selfcheck_failures"] = selfcheck_fail
    acc["n_ah_books"] = len(book_ids)

    face = AhIdentityFace(
        book=np.array(rows_book, dtype=np.int64),
        league=np.array(rows_league, dtype=np.int64),
        season=np.array(rows_season, dtype=np.int64),
        match=np.array(rows_match, dtype=np.int64),
        y=np.array(rows_y, dtype=float),
        pi_b=np.array(rows_pi, dtype=float),
        loo=np.array(rows_loo, dtype=float),
        p_bar=np.array(rows_pbar, dtype=float),
        home_med_sid=home_med_sid,
        home_n_sid=home_n_sid,
        away_med_sid=away_med_sid,
        away_n_sid=away_n_sid,
        ah_sids=sid_list,
        leagues_names=tuple(league_names),
    )
    return face, acc


def ah_contrast_reading(face: AhIdentityFace, window_idx: tuple[int, ...]) -> dict[str, Any]:
    """AH 复现臂读数：μ̂ PIT（(书,联赛) 格）→ 残差 → d>0 对比（同设计）。

    行=恒等线 AH 书收盘行；d_b=π_b−LOO（AH 空间排自身）；μ̂=格过去季
    expanding 均值（≥2 有数据过去季，pit_baselines 先例件逐字——三向接口
    主腿 d 复制三列，读数列=0）；面=d_b>0、组 a_b>0 vs ≤0；净全局校准
    （π̄_AH 中位基线）后组间残差差，场聚类 CR1 单侧（H1 Δ>0——主锚同向
    即复现）。
    """
    d_h = face.pi_b - face.loo
    if not np.all(np.isfinite(d_h)):
        raise SystemExit("AH 面 d 含 NaN——供给异常，停止上报")
    d3 = np.repeat(d_h[:, None], 3, axis=1)
    cells = face.book * max(len(face.leagues_names), 1) + face.league
    mu_hat, ok = anomaly.pit_baselines(d3, cells, face.season, len(ALL_SEASONS))
    sel = np.flatnonzero(ok & np.isin(face.season, window_idx) & (d_h > 0.0))
    if sel.size == 0:
        raise SystemExit("AH 复现臂对比面为空——供给异常，停止上报")
    p_bar = face.p_bar[sel]
    y = face.y[sel]
    a_h = d_h[sel] - mu_hat[sel, _H_DIR]
    grp = (a_h > 0.0).astype(np.int64)
    gamma = fit_global_calibration(p_bar, y)
    r = y - calibrated_probs(p_bar, gamma)
    pooled = float(np.mean(r))
    if abs(pooled) > _CAL_POOLED_RESID_TOL:
        raise SystemExit(f"净校准绊线违例（AH 臂）：池化残差 {pooled:.3e} ≠ 0")
    reading = clustered_contrast_reading(r, grp, face.match[sel])
    reading.update(
        {
            "label": "AH_identity_leg（市场半独立复现臂）",
            "gamma": gamma,
            "miscal_raw_pp": float(np.mean(y - p_bar)) * 100,
            "delta_raw_pp": float(
                np.mean(y[grp == 1] - p_bar[grp == 1]) - np.mean(y[grp == 0] - p_bar[grp == 0])
            )
            * 100,
            "group_share_pos": float(grp.mean()),
            "n_residual_rows_total": int(ok.sum()),
            "pooled_residual_after_calibration": pooled,
            "delta_pp": reading["delta"] * 100,
        }
    )
    return reading


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=str(_REPO_ROOT / "data/goalx-research-fm34.db"), help="研究库路径"
    )
    parser.add_argument(
        "--reports-dir",
        default=str(_REPO_ROOT / "docs/plans/feature-mining-20261115/reports"),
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
        say("[0/6] fail-loud 复现门（E-59 §4 同款四道金值）……")
        gate = anomaly.reproduction_gate(db_path, duck_con)
        say(f"      门过：{', '.join(k for k in gate if isinstance(gate[k], dict))}")

        say("[1/6] 面装载 + μ̂ PIT 残差（E-59 anomaly.py 逐式复用）……")
        face = anomaly.load_face(db_path, duck_con)
        panel = face.main
        anomaly_face = anomaly.build_anomaly(panel)
        identity = anomaly.identity_checks(panel, anomaly_face.a)
        baseline = anomaly.match_baseline_consensus(panel)
        say(
            f"      top-8 行 {panel.p.shape[0]}（场 {np.unique(panel.match_code).size}）；"
            f"残差行 {anomaly_face.rows.size}；基线可得场 {len(baseline)}；恒等式 {identity}"
        )

        say("[2/6] 主判：d_H>0 面内 a_H>0 vs a_H≤0 条件对比（净全局校准+聚类 CR1）……")
        main_face, main_diag = build_contrast_face(
            panel, anomaly_face, baseline, anomaly.WINDOW_IDX["validation"], "simple"
        )
        main_reading = read_contrast(main_face, main_diag, "主锚（top-8 中位→简单归一）")
        say(
            f"      n={main_reading['n']}（组+ {main_reading['n_group_pos']}/组≤0 "
            f"{main_reading['n_group_nonpos']}，场 {main_reading['n_clusters']}）"
            f" γ={main_reading['gamma']:+.4f} Δ_raw={main_reading['delta_raw_pp']:+.4f}pp"
            f" Δ={main_reading['delta_pp']:+.4f}pp z_cl={main_reading['z_cl']:+.3f}"
            f" p_cl={main_reading['p_cl']:.4g}"
            f"（行独立 z={main_reading['z_row']:+.3f} p={main_reading['p_row']:.4g}）"
        )

        say("[3/6] Shin/概率规范基线臂（同面同设计，基线换 Shin 去水）……")
        shin_baseline = _shin_baselines(panel)
        shin_face, shin_diag = build_contrast_face(
            panel, anomaly_face, shin_baseline, anomaly.WINDOW_IDX["validation"], "shin"
        )
        shin_reading = read_contrast(shin_face, shin_diag, "Shin 规范基线臂")
        say(
            f"      n={shin_reading['n']} γ={shin_reading['gamma']:+.4f}"
            f" Δ={shin_reading['delta_pp']:+.4f}pp z_cl={shin_reading['z_cl']:+.3f}"
            f" p_cl={shin_reading['p_cl']:.4g}"
        )

        say("[4/6] 分年代稳健性（W5：分季子读数+确认窗随行+μ̂ 分母组成账）……")
        era: dict[str, Any] = {}
        for season in VAL_SEASONS:
            sidx = ALL_SEASONS.index(season)
            f_s, d_s = build_contrast_face(panel, anomaly_face, baseline, (sidx,), "simple")
            era[season] = read_contrast(f_s, d_s, f"验证窗分季 {season}")
            say(
                f"      {season}：n={era[season]['n']} Δ={era[season]['delta_pp']:+.4f}pp"
                f" z_cl={era[season]['z_cl']:+.3f} p_cl={era[season]['p_cl']:.4g}"
            )
        conf_face, conf_diag = build_contrast_face(
            panel, anomaly_face, baseline, anomaly.WINDOW_IDX["confirmation"], "simple"
        )
        conf_reading = read_contrast(conf_face, conf_diag, "确认窗（只报不判）")
        say(
            f"      确认窗：n={conf_reading['n']} Δ={conf_reading['delta_pp']:+.4f}pp"
            f" z_cl={conf_reading['z_cl']:+.3f} p_cl={conf_reading['p_cl']:.4g}"
        )
        mu_account = mu_denominator_account(db_path)
        mu_era = mu_hat_era_stats(panel, anomaly_face)
        recent = dict(list(mu_account["per_season_valid_books_avg"].items())[-3:])
        say(
            f"      μ̂ 分母账：逐季有效书数均值（近三季）{recent}；"
            f"μ̂_H 验证窗 mean|μ̂|={mu_era['validation']['mean_abs_pp']:.3f}pp"
        )

        say("[5/6] AH 半整数恒等腿独立复现臂（E-63 口径；客腿取补+corr>0 门）……")
        x2_by_sid = {face.sid_of_match[m]: p for m, p in baseline.items()}
        ah_face, ah_acc = build_ah_identity_face(duck_con, x2_by_sid)
        say(
            f"      恒等面：场 {len(ah_face.ah_sids)}（主腿行 {ah_face.pi_b.size}）；"
            f"corr 门 主腿 {ah_acc['corr_leg_home']:+.4f}/客腿 {ah_acc['corr_leg_away']:+.4f}"
            f"（对 {ah_acc['corr_pairs_home']}/{ah_acc['corr_pairs_away']}）"
        )
        ah_reading = ah_contrast_reading(ah_face, anomaly.WINDOW_IDX["validation"])
        say(
            f"      AH 臂：n={ah_reading['n']}（组+ {ah_reading['n_group_pos']}/组≤0 "
            f"{ah_reading['n_group_nonpos']}，场 {ah_reading['n_clusters']}）"
            f" γ={ah_reading['gamma']:+.4f} Δ={ah_reading['delta_pp']:+.4f}pp"
            f" z_cl={ah_reading['z_cl']:+.3f} p_cl={ah_reading['p_cl']:.4g}"
        )

        say("[6/6] 判决词两向（prereg-31 预冻结）+ 落盘……")
        verdict = verdict_words(main_reading, ah_reading)
        say(f"      {verdict['verdict']}")

        payload = {
            "ticket": "34-e59-contrast",
            "read_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
            "analysis_date": ANALYSIS_DATE_ISO,
            "prereg": "docs/plans/feature-mining-20261115/research/34-e59-contrast-prereg.md",
            "face_pins": {
                "watermark_observed_at": face.watermark,
                "last_full_run_at": face.last_full_run_at,
                "n_panel_rows": int(panel.p.shape[0]),
                "n_residual_rows": int(anomaly_face.rows.size),
                "n_baseline_matches": len(baseline),
                "identity_checks": identity,
            },
            "reproduction_gate": gate,
            "main_contrast": main_reading,
            "shin_arm": shin_reading,
            "era_robustness": {
                "validation_split": era,
                "confirmation_report_only": conf_reading,
                "mu_denominator_account": mu_account,
                "mu_hat_era_stats": mu_era,
            },
            "ah_replication_arm": ah_reading,
            "ah_assembly_account": ah_acc,
            "verdicts": verdict,
            "frozen_gates": {
                "window_validation": VAL_SEASONS,
                "window_confirmation": CONF_SEASONS,
                "alpha_one_sided": ALPHA_ONE_SIDED,
                "pit_min_past_seasons": PIT_MIN_PAST_SEASONS,
                "consensus_min_books_1x2": CONSENSUS_MIN_BOOKS,
                "ah_market_min_books": AH_MARKET_MIN_BOOKS,
                "ah_identity_lines_srct": [AH_HOME_LINE_SRCT, AH_AWAY_LINE_SRCT],
                "away_leg_complement": "π_A(−0.5)=1−devig_binary 中位（E-63 F1 钉死）",
                "corr_gate": "逐腿 corr(π_AH 腿, π_1x2 对应向)>0 fail-loud（全恒等面）",
            },
        }
        out_json = reports_dir / "34-e59-contrast.json"
        out_txt = reports_dir / "34-raw-output.txt"
        with out_json.open("w", encoding="utf-8") as f:
            json.dump(jsonify(payload), f, ensure_ascii=False, indent=2)
        with out_txt.open("w", encoding="utf-8") as f:
            f.write(_summary_text(payload))
        say(f"      JSON {out_json}")
        say(f"      TXT {out_txt}")
    finally:
        duck_con.close()
    return 0


def _fmt_z(v: float | None) -> str:
    """z 格式化（None=退化 fail-closed 占位）。"""
    return f"{v:+.3f}" if v is not None else "NA"


def _summary_text(payload: dict[str, Any]) -> str:
    """stdout/落盘摘要（全部核心数字随行）。"""
    m = payload["main_contrast"]
    s = payload["shin_arm"]
    a = payload["ah_replication_arm"]
    c = payload["era_robustness"]["confirmation_report_only"]
    lines = [
        f"E-59 条件对比验证读数摘要（读数日 {payload['analysis_date']}；单次回放一读不回头）",
        f"复现门：{json.dumps(payload['reproduction_gate'], ensure_ascii=False)}",
        (
            f"面钉：{json.dumps({k: v for k, v in payload['face_pins'].items() if k != 'identity_checks'}, ensure_ascii=False)}"
        ),
        (
            f"主判｜d_H>0 面内 a_H>0 vs a_H≤0（净全局校准）：n={m['n']}"
            f"（组+ {m['n_group_pos']}/组≤0 {m['n_group_nonpos']}，场 {m['n_clusters']}）"
            f" γ={m['gamma']:+.5f} 面级失校={m['miscal_raw_pp']:+.4f}pp"
            f" 组+率={m['rate_pos']:.5f} 组≤0率={m['rate_nonpos']:.5f}"
            f" Δ_raw={m['delta_raw_pp']:+.4f}pp Δ={m['delta_pp']:+.4f}pp"
            f" SE_cl={m['se_cl'] * 100:.4f}pp z_cl={m['z_cl']:+.3f} p_cl={m['p_cl']:.4g}"
            f"｜行独立 z={_fmt_z(m['z_row'])} p={m['p_row']:.4g}"
        ),
        (
            f"Shin 臂：n={s['n']} γ={s['gamma']:+.5f} Δ_raw={s['delta_raw_pp']:+.4f}pp"
            f" Δ={s['delta_pp']:+.4f}pp z_cl={s['z_cl']:+.3f} p_cl={s['p_cl']:.4g}"
        ),
    ]
    for season, row in payload["era_robustness"]["validation_split"].items():
        lines.append(
            f"分季 {season}：n={row['n']} Δ={row['delta_pp']:+.4f}pp"
            f" z_cl={row['z_cl']:+.3f} p_cl={row['p_cl']:.4g}"
        )
    lines.append(
        f"确认窗（只报不判）：n={c['n']} Δ={c['delta_pp']:+.4f}pp"
        f" z_cl={c['z_cl']:+.3f} p_cl={c['p_cl']:.4g}"
    )
    lines.append(
        f"μ̂ 分母账：{json.dumps(payload['era_robustness']['mu_denominator_account'], ensure_ascii=False)}"
    )
    lines.append(
        (
            f"AH 复现臂｜恒等腿（+0.5 主腿，市场半独立）：n={a['n']}"
            f"（组+ {a['n_group_pos']}/组≤0 {a['n_group_nonpos']}，场 {a['n_clusters']}）"
            f" γ={a['gamma']:+.5f} Δ_raw={a['delta_raw_pp']:+.4f}pp Δ={a['delta_pp']:+.4f}pp"
            f" z_cl={a['z_cl']:+.3f} p_cl={a['p_cl']:.4g}"
        )
    )
    lines.append(f"AH 装配账：{json.dumps(payload['ah_assembly_account'], ensure_ascii=False)}")
    lines.append(f"判决门：{json.dumps(payload['verdicts']['gate'], ensure_ascii=False)}")
    lines.append(f"判决：{payload['verdicts']['verdict']}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
