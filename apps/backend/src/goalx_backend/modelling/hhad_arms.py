"""
hhad 并列臂模型件（hhad-impl I-04；spec §2.1/§2.5，docs/plans/hhad-model-20261115）。

- **C 臂（主推）= Skellam 净胜球臂**：train 期 OLS 校准
  E[margin]~亚盘收盘 supremacy+JC 线、E[total]~OU 收盘线 → λ± →
  Skellam margin pmf → JC 整数线三向聚合。06 bake-off 读数：不用 JC
  价格即收回 incumbent-市场全缺口（RPS 0.21337 ≈ JC 收盘 0.21334）。
- **B 臂（fallback）= 线条件三向 GBM**：直接复用 ``gbm_model.fit_gbm_model``
  原件（特征名面=``HHAD_GBM_FEATURES`` 本模块单一真相源，目标=JC 线
  三向字母），无独立工件。inplay 相位计数两列曾误入赛前名单
  （06 bake-off/I-05 首读受染），edge-iterate 票 02 剔除。

输出=per JC 整数线三向概率（h/d/a 小写键，``ScoreMatrix.hhad`` 同口径
同消费面——D5）；**并列引擎层三硬律**：并列臂／过预冻结门才接线／缺省
off——本模块只产概率，回放判读走 ``evaluation.hhad_replay``（prereg §4
冻结件），过门前不进任何消费面。

数值件 06 bake-off 逐位同源（``.scratch/hhad-model-20261115/bakeoff/``
转正在 docs/plans/hhad-model-20261115/bakeoff/）：supremacy=srct 收盘
中位线（正=主让），clip 带=[−4,4]/[1,6]（supremacy/total），λ 下限 0.05，
网格 0..25 球；bake-off 是按季重估设计保真件，回放走周重估（引擎纪律，
spec §2.8）。
"""

from __future__ import annotations

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
import math
from dataclasses import dataclass

import numpy as np

#: B 臂特征面（spec §2.3 L1）——match_features 赛前 PIT 安全列（赛后
#: 观测列剔除：xG 标签侧/fd 技统/半场）+ JC 五特征 + 派生 4。单一真相源，
#: 回放/接线消费同名。ah/ou_n_inplay 已剔（edge-iterate 票 02，measure-05
#: PIT 契约同源：赛中相位计数定义上开球后才可得，不进赛前特征集——
#: gbm_model.GBM_FEATURES 同注）。
MF_PREMATCH_FEATURES: tuple[str, ...] = (
    "elo_home_pre",
    "elo_away_pre",
    "psc_home",
    "psc_draw",
    "psc_away",
    "psh_home",
    "psh_draw",
    "psh_away",
    "avgc_home",
    "avgc_draw",
    "avgc_away",
    "fd_avg_ou_over",
    "fd_avg_ou_under",
    "fd_avgc_ou_over",
    "fd_avgc_ou_under",
    "fd_ah_line",
    "fd_avg_ah_home",
    "fd_avg_ah_away",
    "fd_ahc_line",
    "fd_avgc_ah_home",
    "fd_avgc_ah_away",
    "close1x2_books",
    "close1x2_h",
    "close1x2_d",
    "close1x2_a",
    "close1x2_cons_h",
    "close1x2_cons_d",
    "close1x2_cons_a",
    "q1h1x2_h",
    "q1h1x2_d",
    "q1h1x2_a",
    "q24h1x2_h",
    "q24h1x2_d",
    "q24h1x2_a",
    "q1hah_line",
    "q1hah_home_water",
    "q1hah_away_water",
    "q24hah_line",
    "q24hah_home_water",
    "q24hah_away_water",
    "ah_n_books",
    "ah_open_line_med",
    "ah_close_line_med",
    "ah_line_drift",
    "ah_close_dispersion",
    "ah_close_home_water_med",
    "ah_close_away_water_med",
    "ah_anchor_open_line",
    "ah_anchor_close_line",
    "ah_anchor_drift",
    "ah_anchor_close_home_water",
    "ah_anchor_close_away_water",
    "ou_n_books",
    "ou_open_line_med",
    "ou_close_line_med",
    "ou_line_drift",
    "ou_close_dispersion",
    "ou_close_over_water_med",
    "ou_close_under_water_med",
    "ah_n_early",
    "ah_n_pre",
    "ou_n_early",
    "ou_n_pre",
)
#: 派生四特征（符号律：JC 线负=主让/srct 正=主让/fd 负=主让——R3 实证；
#: gap=jc_line+srct 收盘线、fd_gap=jc_line−fd 收盘线，两者对齐同值）
DERIVED_FEATURES: tuple[str, ...] = (
    "supremacy_close",
    "gap_close",
    "fd_supremacy",
    "fd_gap",
)
HHAD_GBM_FEATURES: tuple[str, ...] = (
    *MF_PREMATCH_FEATURES,
    "jc_hhad_cover",
    "jc_hhad_line",
    "jc_hhad_qh",
    "jc_hhad_qd",
    "jc_hhad_qa",
    *DERIVED_FEATURES,
)

_MARGIN_GRID = 26  # 泊松格 0..25（bake-off 同网格）
_MARGIN_SPAN = 15  # 净胜球截断 |d|≤15
_MIN_LAMBDA = 0.05
_OLS_RANK = 3  # margin 设计矩阵满秩要求（sup/线/截距）
_OLS_FLOOR = 1e-12
_SUP_CLIP = (-4.0, 4.0)
_TOT_CLIP = (1.0, 6.0)


@dataclass(frozen=True)
class SkellamHhadArtifact:
    """C 臂工件：margin/total 的 OLS 校准系数（纯函数预测，逐位可复现）。"""

    margin_beta: tuple[float, float, float]  # (b_sup, b_line, a) —— E[margin]
    total_beta: tuple[float, float]  # (b_ou, a) —— E[total]
    n_train: int

    def _lambdas(
        self, supremacy: float, ou_line: float, jc_line: float
    ) -> tuple[float, float] | None:
        b_sup, b_line, a = self.margin_beta
        b_ou, a_t = self.total_beta
        sup = b_sup * supremacy + b_line * jc_line + a
        tot = b_ou * ou_line + a_t
        if not (np.isfinite(sup) and np.isfinite(tot)):
            return None
        sup = float(np.clip(sup, *_SUP_CLIP))
        tot = float(np.clip(tot, *_TOT_CLIP))
        lam_h, lam_a = (tot + sup) / 2.0, (tot - sup) / 2.0
        if lam_h <= _MIN_LAMBDA or lam_a <= _MIN_LAMBDA:
            return None
        return lam_h, lam_a

    def predict_hhad(
        self, supremacy: float | None, ou_line: float | None, jc_line: float
    ) -> dict[str, float] | None:
        """单场三向（h/d/a；无 supremacy/OU → None=该场无 C 臂预测）。"""
        if supremacy is None or ou_line is None or not np.isfinite(jc_line):
            return None
        lambdas = self._lambdas(float(supremacy), float(ou_line), float(jc_line))
        if lambdas is None:
            return None
        lam_h, lam_a = lambdas
        probs = skellam_three_way(
            np.array([lam_h]), np.array([lam_a]), np.array([jc_line])
        )[0]
        return {"h": float(probs[0]), "d": float(probs[1]), "a": float(probs[2])}


def skellam_three_way(
    lam_h: np.ndarray, lam_a: np.ndarray, jc_line: np.ndarray
) -> np.ndarray:
    """
    Skellam(λh,λa) 净胜球分布 → JC 整数线三向 (n,3)，行归一。

    P(margin=d)=Σ_k Poisson_h(k+d)·Poisson_a(k)；三格按 sign(d+jc_line)
    聚合（整数线精确等号 → D 格，无 push）。
    """
    k = np.arange(0, _MARGIN_GRID)
    fact = np.array([math.factorial(int(i)) for i in k], dtype=float)
    ph = np.exp(-lam_h[:, None]) * np.power(lam_h[:, None], k[None, :]) / fact
    pa = np.exp(-lam_a[:, None]) * np.power(lam_a[:, None], k[None, :]) / fact
    out = np.zeros((len(lam_h), 3))
    for d in range(-_MARGIN_SPAN, _MARGIN_SPAN + 1):
        if d >= 0:
            p = np.einsum("ij,ij->i", ph[:, d:], pa[:, : ph.shape[1] - d])
        else:
            p = np.einsum("ij,ij->i", ph[:, : pa.shape[1] + d], pa[:, -d:])
        grp = np.sign(d + jc_line)
        out[:, 0] += np.where(grp > 0, p, 0.0)
        out[:, 1] += np.where(grp == 0, p, 0.0)
        out[:, 2] += np.where(grp < 0, p, 0.0)
    return out / out.sum(axis=1, keepdims=True)


@dataclass(frozen=True)
class SkellamTrainRow:
    """C 臂训练行（train 期已结算面；supremacy/ou=收盘侧 PIT 缺=None 剔）。"""

    supremacy: float
    jc_line: float
    margin: int  # home_goals − away_goals（未加线）
    ou_line: float
    total: int  # home_goals + away_goals


def fit_skellam_hhad(rows: list[SkellamTrainRow]) -> SkellamHhadArtifact | None:
    """
    OLS 校准 E[margin]~supremacy+jc_line、E[total]~ou_line（bake-off 同式）。

    系数退化（零方差输入）→ None（调用方按臂缺席计数跳过，不硬配）。
    """
    sup = np.array([r.supremacy for r in rows], dtype=float)
    line = np.array([r.jc_line for r in rows], dtype=float)
    margin = np.array([r.margin for r in rows], dtype=float)
    ou = np.array([r.ou_line for r in rows], dtype=float)
    total = np.array([r.total for r in rows], dtype=float)
    x = np.column_stack([sup, line, np.ones(len(rows))])
    if np.linalg.matrix_rank(x) < _OLS_RANK or np.ptp(ou) <= 0:
        return None
    beta = np.linalg.lstsq(x, margin, rcond=None)[0]
    t_ou, t_tot = _ols_1d(ou, total)
    return SkellamHhadArtifact(
        margin_beta=(float(beta[0]), float(beta[1]), float(beta[2])),
        total_beta=(t_ou, t_tot),
        n_train=len(rows),
    )


def _ols_1d(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """一元 OLS y=a+b·x → (b, a)（秩亏退均值，b=0）。"""
    xm, ym = float(x.mean()), float(y.mean())
    den = float(((x - xm) ** 2).sum())
    b = float(((x - xm) * (y - ym)).sum() / den) if den > _OLS_FLOOR else 0.0
    return b, ym - b * xm
