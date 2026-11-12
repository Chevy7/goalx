#!/usr/bin/env python3
"""路线 A 修正模型拟合器骨架（票 10，预注册 §1/§1.3；Seam 3 研究脚本）。

模型：p̂_k = q_k·exp(g_k(z)) / Σ_j q_j·exp(g_j(z))，g_k(z)=Σ_f β_{f,k}·z_f，
识别约束 Σ_k β_{f,k}=0（每特征 2 自由参数：θ=(β_h, β_d)，β_a=−β_h−β_d）。
估计=惩罚极大似然（Gaussian 先验=L2 岭，β~N(0,τ²)）MAP 数值解
（L-BFGS + 解析梯度）。τ 网格 {0.05,0.10,0.20} 写死；选择规则=开发窗内
expanding 月（28 日）滚动前瞻验证取逐场 mean log-loss 最小 τ。

窗口纪律（§4）：搜索 2016/17–2021/22（开发，随便挖）/ 验证 2022/23–
2023/24 / 确认 2024/25–2025/26。**本骨架只冒烟开发窗头部 tiny 切片**
（--smoke）：可执行、收敛、产 fold 结构元数据即过——不产读数、不碰
验证/确认窗（guard：任何 fold 越出开发窗即抛错）。

消费面=build_face.py 装配的特征面①（② 积分意外 + ③a 对手调整 npxG 差
特征；z 缺失→标准化后 0=该特征贡献置零退回上一步，§1.3）。
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[3] / "apps" / "backend" / "src"))

import build_face as bf  # noqa: E402
from goalx_backend.modelling.edge_features import (  # noqa: E402
    EdgeFace,
    EdgeRow,
    devig_simple,
)

BEIJING = timezone(timedelta(hours=8))
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # 预注册 §1.3 写死
REFIT_STEP_DAYS = 28  # 月滚（28 日）refit 节奏（§1.3 写死）
# 开发窗（搜索窗赛季全集）：2016/17 开赛~2021/22 收官（北京墙钟近似界）
DEV_START = datetime(2016, 8, 1, tzinfo=BEIJING)
DEV_END = datetime(2022, 6, 30, tzinfo=BEIJING)


@dataclass(frozen=True)
class FitFace:
    """拟合面一行：q（市场基线）+ z 特征向量 + 1X2 结果 + kickoff。"""

    kickoff_ms: int
    q: tuple[float, float, float]
    z: dict[str, float | None]
    outcome: int  # 0=主胜 1=平 2=客胜


def assemble_fit_face(
    rows: list[EdgeRow], faces: dict[str, EdgeFace], features: tuple[str, ...]
) -> list[FitFace]:
    """EdgeRow×EdgeFace → 拟合面（q 需 SP 末笔在场；z 缺失如实 None）。"""
    out: list[FitFace] = []
    for row in sorted(rows, key=lambda r: (r.kickoff_ms, r.sid)):
        if row.sp_h is None or row.sp_d is None or row.sp_a is None:
            continue  # 基线 q 缺席=模型面不可用（覆盖账已计），不冒充
        face = faces.get(row.sid)
        if face is None:
            continue
        out.append(
            FitFace(
                kickoff_ms=row.kickoff_ms,
                q=devig_simple(row.sp_h, row.sp_d, row.sp_a),
                z={name: getattr(face, name) for name in features},
                outcome=0 if row.home_goals > row.away_goals else 1 if row.home_goals == row.away_goals else 2,
            )
        )
    return out


@dataclass(frozen=True)
class Standardizer:
    """z 标准化（开发窗均值/sd 冻结；缺失→0=贡献置零，§1.3）。"""

    mean: dict[str, float]
    sd: dict[str, float]

    @classmethod
    def fit(cls, face: list[FitFace], features: tuple[str, ...]) -> Standardizer:
        stats: dict[str, tuple[float, float]] = {}
        for name in features:
            vals = np.array([r.z[name] for r in face if r.z[name] is not None])
            if len(vals) < 2 or vals.std() <= 0:
                stats[name] = (0.0, 1.0)
            else:
                stats[name] = (float(vals.mean()), float(vals.std()))
        return cls(
            mean={k: v[0] for k, v in stats.items()},
            sd={k: v[1] for k, v in stats.items()},
        )

    def row_vector(self, row: FitFace, features: tuple[str, ...]) -> np.ndarray:
        """一行 → 标准化 z 向量（缺失→0）。"""
        return np.array(
            [
                0.0 if row.z[name] is None else (row.z[name] - self.mean[name]) / self.sd[name]
                for name in features
            ]
        )


def _design(
    face: list[FitFace], std: Standardizer, features: tuple[str, ...]
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(Q[n,3], Z[n,F], y[n])。"""
    q = np.array([row.q for row in face])
    z = np.array([std.row_vector(row, features) for row in face])
    y = np.array([row.outcome for row in face])
    return q, z, y


def _probs(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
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


def fit_map(
    q: np.ndarray, z: np.ndarray, y: np.ndarray, tau: float
) -> tuple[np.ndarray, bool]:
    """惩罚 MLE（MAP）：NLL + Σβ²/(2τ²)（约束参数化下含 β_a 链式项）。"""
    n, f = z.shape
    theta0 = np.zeros(f * 2)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = _probs(q, z, theta)
        eps = 1e-12
        nll = -np.log(np.clip(p[np.arange(n), y], eps, None)).sum()
        b = theta.reshape(f, 2)
        beta_sum_sq = (
            (b[:, 0] ** 2).sum() + (b[:, 1] ** 2).sum() + ((b[:, 0] + b[:, 1]) ** 2).sum()
        )
        prior = beta_sum_sq / (2.0 * tau**2)
        # 梯度：dNLL/dβ_k = Σ_n (p_{n,k} − 1{y=k}) z_n；链式并入 β_a=−β_h−β_d
        indicator = np.zeros((n, 3))
        indicator[np.arange(n), y] = 1.0
        resid = p - indicator  # (n,3)
        grad = np.zeros((f, 2))
        grad[:, 0] = z.T @ (resid[:, 0] - resid[:, 2])
        grad[:, 1] = z.T @ (resid[:, 1] - resid[:, 2])
        grad[:, 0] += (b[:, 0] + (b[:, 0] + b[:, 1])) / tau**2
        grad[:, 1] += (b[:, 1] + (b[:, 0] + b[:, 1])) / tau**2
        return nll + prior, grad.ravel()

    result = minimize(
        objective, theta0, jac=True, method="L-BFGS-B", options={"maxiter": 200}
    )
    return result.x, bool(result.success)


def logloss(q: np.ndarray, z: np.ndarray, y: np.ndarray, theta: np.ndarray) -> float:
    """逐场 mean log-loss。"""
    p = _probs(q, z, theta)
    eps = 1e-12
    return float(-np.log(np.clip(p[np.arange(len(y)), y], eps, None)).mean())


def monthly_folds(
    face: list[FitFace],
    start: datetime,
    end: datetime,
) -> list[dict[str, object]]:
    """28 日 expanding 前沿折（train=kickoff 严格早于折点；eval=折点后 28 日）。

    折点推进到 end−28d 为止——eval 段恒在 [start, end] 内（调用方以窗口
    guard 保证 end ⊆ 开发窗，见 run_smoke）。
    """
    folds: list[dict[str, object]] = []
    point = start
    while point + timedelta(days=REFIT_STEP_DAYS) <= end:
        cut_ms = int(point.timestamp() * 1000)
        nxt_ms = int((point + timedelta(days=REFIT_STEP_DAYS)).timestamp() * 1000)
        train = [r for r in face if r.kickoff_ms < cut_ms]
        evals = [r for r in face if cut_ms <= r.kickoff_ms < nxt_ms]
        folds.append({"cut_ms": cut_ms, "train": train, "eval": evals})
        point += timedelta(days=REFIT_STEP_DAYS)
    return folds


def run_smoke(feature_names: tuple[str, ...], head_days: int = 120) -> dict[str, object]:
    """tiny 冒烟：英伦合并切片 × 开发窗头部（不产读数、不碰验证/确认窗）。"""
    smoke_end = DEV_START + timedelta(days=head_days)
    if smoke_end > DEV_END:
        raise RuntimeError("冒烟切片越出开发窗（guard：验证/确认窗禁碰）")
    fixtures = bf.load_fixtures(bf.CORPUS_DEFAULT)
    face_conn = bf.sqlite3.connect(f"file:/tmp/goalx-ro-snapshot.db?mode=ro", uri=True)
    understat = bf.load_understat(face_conn)
    face_conn.close()
    npxg = bf.pair_understat_npxg(
        [
            bf.UniverseFixture(f.sid, f.league, f.day, f.home_goals, f.away_goals)
            for f in fixtures
        ],
        understat,
    )
    anchors = bf.load_jc_bronze(bf.BRONZE_JC_DEFAULT)
    anchors_by_sid, _ = bf.pair_jc_anchors(fixtures, anchors)
    rows, _audit = bf.build_rows(fixtures, npxg, anchors_by_sid)
    faces = bf.build_edge_features(sorted(rows, key=lambda r: (r.kickoff_ms, r.sid)))
    fit_face_all = assemble_fit_face(rows, faces, feature_names)
    in_smoke = [
        r
        for r in fit_face_all
        if int(DEV_START.timestamp() * 1000) <= r.kickoff_ms < int(smoke_end.timestamp() * 1000)
    ]
    if not in_smoke:
        raise RuntimeError("冒烟切片为空——装配面异常")
    # 标准化器=冒烟训练面（开发窗子集；正式跑=全开发窗冻结，§1.3）
    std = Standardizer.fit(in_smoke, feature_names)
    folds = monthly_folds(in_smoke, DEV_START, smoke_end)
    report: dict[str, object] = {
        "mode": "smoke（开发窗头部 tiny 切片；不产读数）",
        "features": list(feature_names),
        "smoke_rows": len(in_smoke),
        "folds": len(folds),
        "tau_grid": list(TAU_GRID),
        "per_tau_mean_logloss": {},
        "chosen_tau": None,
    }
    if not folds or not any(f["train"] for f in folds):
        raise RuntimeError("无有效折（训练面为空）——扩大 head_days")
    # τ 选择规则机械执行（仅开发窗内数据；读数不外发）——逐场 mean log-loss
    # （跨折按场合并，非折均值平均：折宽不均时不偏置，prereg §1.3 字面口径）
    for tau in TAU_GRID:
        row_losses: list[float] = []
        for fold in folds:
            train, evals = fold["train"], fold["eval"]
            if not train or not evals:
                continue
            q_tr, z_tr, y_tr = _design(train, std, feature_names)
            theta, ok = fit_map(q_tr, z_tr, y_tr, tau)
            if not ok:
                raise RuntimeError(f"τ={tau} MAP 未收敛（折 {fold['cut_ms']}）")
            q_ev, z_ev, y_ev = _design(evals, std, feature_names)
            p = _probs(q_ev, z_ev, theta)
            row_losses.extend(
                -float(np.log(max(p[i, y_ev[i]], 1e-12)))
                for i in range(len(y_ev))
            )
        if row_losses:
            report["per_tau_mean_logloss"][tau] = float(np.mean(row_losses))  # type: ignore[index]
    if not report["per_tau_mean_logloss"]:  # type: ignore[index]
        raise RuntimeError("冒烟无 eval 段——扩大 head_days")
    report["chosen_tau"] = min(  # type: ignore[index]
        report["per_tau_mean_logloss"],  # type: ignore[index]
        key=lambda t: report["per_tau_mean_logloss"][t],  # type: ignore[index]
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="tiny 开发窗冒烟（唯一模式）")
    args = parser.parse_args()
    if not args.smoke:
        parser.error("本骨架仅支持 --smoke（正式跑数=票 11 后另开，读数未授权）")
    features = ("surprise_diff_hl10", "npxg_adj_for_short_diff")
    report = run_smoke(features)
    print("fit_route_a smoke:")
    for key, value in report.items():
        print(f"  {key}: {value}")
    print("smoke ok：模型可执行、τ 网格 CV 机械运转、全部折在开发窗内")


if __name__ == "__main__":
    main()
