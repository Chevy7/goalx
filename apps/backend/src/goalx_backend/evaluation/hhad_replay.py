"""
hhad 并列臂回放路径（hhad-impl I-04；prereg=spec §4 冻结件 2026-11-15 人裁）。

walk-forward 周重估（引擎同纪律，spec §2.8）：A=DC per 联赛（incumbent
视图在 **JC 线**——非引擎 pick_hhad_line 近似）、C=Skellam 全局池、
B=线条件三向 GBM 全局池（min-pool 门槛，06 冷启动反例 2017-08 实证）。
面=match_features ∩ gold jc_hhad_close（桥 tier1/2/4，PIT 断言随 gold 构建）。

指标（prereg §4 冻结口径）：

- **资格门**：成对 ΔRPS vs A（单侧 t，p<0.05 且均值<0=优越；≤0=非劣）；
- **主指标（唯一）**：E-56 谱系条件定价增益——6 主格（线组 {−1,+1,
  |线|≥2} × era 两段）×两臂（C/B）=12 检验格，ΔLL=mean(log p_arm −
  log p_jc)（nats），单侧 t + DM(1) 共报，BH 校正（FDR）跨 12 格；
  warm-up 28 日剔除（fm23 同款）+ 读数窗终点 2026-09-30、2627 季排除
  （§4.3 与 E-56 首读可比；τ=0.05/m=7 属 E-56 自管线参数，不进入本
  谱系比较）；结算标签=gold 比分（桥准入已剔 mismatch 行，score_check
  ok 行上 gold 比分≡JC 官方 sectionsNo999——§2.7-5 bronze 标签面在
  桥准入下构造等价，17 场 unavailable 不在面内）；
- 判读词 A/B/C 预写输出（§4.4）。

**一读不回头**（§4.6）：本模块纯计算无面写入，report 由调用方单次落盘；
重跑仅限 fail-loud 复现门失败。B 臂经 ``gbm_model.fit_gbm_model`` 原件
（deterministic+固定 seed），C/A 纯函数——同输入同输出逐位可复现。
"""

from __future__ import annotations

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
import hashlib
import math
from dataclasses import dataclass
from datetime import date as _date
from pathlib import Path
from typing import Any, cast

import duckdb
import numpy as np
from loguru import logger
from scipy.stats import t as t_dist

from goalx_backend.data.jc_hhad_gold import load_gold_match_rows, load_jc_replay_rows
from goalx_backend.evaluation.backtest import match_week_key
from goalx_backend.evaluation.metrics import diebold_mariano, rps
from goalx_backend.evaluation.multiple_testing import bh_adjusted_p
from goalx_backend.modelling.dc_model import DCArtifact, TrainingRow, fit_dc_model
from goalx_backend.modelling.gbm_model import GBMArtifact, fit_gbm_model
from goalx_backend.modelling.hhad_arms import (
    HHAD_GBM_FEATURES,
    MF_PREMATCH_FEATURES,
    SkellamHhadArtifact,
    SkellamTrainRow,
    fit_skellam_hhad,
)

#: prereg §4.1 冻结值（2026-11-15 人裁）——改=违约重裁
GATE_ALPHA = 0.05  # 资格门单侧 t 阈
LINEAGE_ALPHA = 0.05  # 主指标单侧 t 阈（BH 校正后）
WARMUP_DAYS = 28  # E-56 谱系读数窗 warm-up（fm23 同款）
LINEAGE_LINE_GROUPS = ("line_-1", "line_+1", "line_|>=2")
LINEAGE_ERAS = ("psc_proxy", "trajectory")
LINEAGE_ARMS = ("B", "C")  # 主指标臂族（n_cells=线组×era×臂=12 固定）
LINEAGE_END = "2026-09-30"  # §4.3 读数窗终点（JC 银面止点）
LINEAGE_EXCLUDE_SEASONS = ("2026-27",)  # §4.3：2627 季排除（银面断供尾）
GBM_MIN_POOL = 3000  # B 臂 min-pool（spec §2.8；低于此 B 臂缺席该周）
MIN_DC_POOL = 100  # A 臂联赛冷启动门（引擎 min_train_matches 同值）
DEEP_LINE_ABS = 3  # §2.7-2 深线档：|线|≥3 场 had 侧特征系统性缺失

_SELECTS = ("h", "d", "a")


@dataclass(frozen=True)
class HhadReplayRow:
    """回放面一行（match_features ∩ jc gold；特征平铺入 features）。"""

    sid: str
    league: str
    kickoff: str  # ISO 日期（北京墙钟日）
    season: str
    era: str
    home: str
    away: str
    goals_home: int
    goals_away: int
    jc_line: float
    jc_probs: tuple[float, float, float]  # qh/qd/qa（去水收盘三向）
    supremacy: float | None  # srct ah_close_line_med（正=主让）
    ou_line: float | None  # ou_close_line_med
    features: dict[str, float | None]  # HHAD_GBM_FEATURES 全键


def _line_group(line: float) -> str:
    if line == -1.0:
        return "line_-1"
    if line == 1.0:
        return "line_+1"
    return "line_|>=2"


def load_hhad_replay_face(
    duck_con: duckdb.DuckDBPyConnection, jc_gold_parquet: Path
) -> tuple[list[HhadReplayRow], dict[str, int]]:
    """
    回放面：match_features ∩ jc_hhad_close gold（sid 键；SQL=``data.jc_hhad_gold``）。

    过滤=admin 剔除/比分齐/整数线；派生 supremacy/gap 四列（符号律见
    hhad_arms 模块注）。行序 sid 升序（确定性）。
    """
    mf_cols = list(MF_PREMATCH_FEATURES)  # match_features 原生列（单源）
    raws = load_jc_replay_rows(duck_con, jc_gold_parquet, mf_cols)
    out: list[HhadReplayRow] = []
    for raw in raws:
        r = cast("dict[str, Any]", raw)  # duckdb 行取值 Any（列名=常量键）
        jc_line = float(r["jc_hhad_line"])
        sup = r["ah_close_line_med"]
        fd_line = r["fd_ahc_line"]
        feats: dict[str, float | None] = {
            name: None if r.get(name) is None else float(r[name]) for name in mf_cols
        }
        feats["jc_hhad_line"] = jc_line
        feats["jc_hhad_qh"] = float(r["jc_hhad_qh"])
        feats["jc_hhad_qd"] = float(r["jc_hhad_qd"])
        feats["jc_hhad_qa"] = float(r["jc_hhad_qa"])
        feats["jc_hhad_cover"] = float(r["jc_hhad_cover"])
        feats["supremacy_close"] = None if sup is None else float(sup)
        feats["gap_close"] = None if sup is None else jc_line + float(sup)
        feats["fd_supremacy"] = None if fd_line is None else -float(fd_line)
        feats["fd_gap"] = None if fd_line is None else jc_line - float(fd_line)
        out.append(
            HhadReplayRow(
                sid=str(r["sid"]),
                league=str(r["league"]),
                kickoff=str(r["kick"]),
                season=str(r["season"]),
                era=str(r["era"]),
                home=str(r["home"]),
                away=str(r["away"]),
                goals_home=int(r["home_goals"]),
                goals_away=int(r["away_goals"]),
                jc_line=jc_line,
                jc_probs=(
                    float(r["jc_hhad_qh"]),
                    float(r["jc_hhad_qd"]),
                    float(r["jc_hhad_qa"]),
                ),
                supremacy=None if sup is None else float(sup),
                ou_line=None
                if r["ou_close_line_med"] is None
                else float(r["ou_close_line_med"]),
                features=feats,
            )
        )
    return out, {"rows": len(out)}


def load_dc_universe(
    duck_con: duckdb.DuckDBPyConnection,
) -> dict[str, list[TrainingRow]]:
    """A 臂训练面：全量 gold（不限 JC 面）按联赛（SQL=``data.jc_hhad_gold``）。"""
    pools: dict[str, list[TrainingRow]] = {}
    for raw in load_gold_match_rows(duck_con):
        r = cast("dict[str, Any]", raw)
        pools.setdefault(str(r["league"]), []).append(
            TrainingRow(
                match_date=str(r["kick"]),
                home_team=str(r["home"]),
                away_team=str(r["away"]),
                fthg=int(r["home_goals"]),
                ftag=int(r["away_goals"]),
            )
        )
    return pools


def _logscore(probs: tuple[float, float, float], y: int) -> float:
    return math.log(max(probs[y], 1e-15))


_MIN_T_SAMPLES = 2  # 单侧 t 最小样本（方差自由度）


def _one_sided_t(diff: np.ndarray) -> tuple[float, float]:
    """单侧 t（H1: mean>0）；样本不足/零方差 → (0, 1)。"""
    if len(diff) < _MIN_T_SAMPLES or float(diff.std(ddof=1)) == 0.0:
        return 0.0, 1.0
    t = float(diff.mean() / (diff.std(ddof=1) / math.sqrt(len(diff))))
    return t, float(t_dist.sf(t, df=len(diff) - 1))


def _fit_week_arms(
    dc_pools: dict[str, list[TrainingRow]],
    train_face: list[HhadReplayRow],
    week_rows: list[HhadReplayRow],
    cutoff: str,
    audit: dict[str, int],
) -> tuple[dict[str, DCArtifact], SkellamHhadArtifact | None, GBMArtifact | None]:
    """一周三臂工件拟合（A=DC per 联赛；C=Skellam 全局；B=GBM 全局）。"""
    # --- A 臂：DC per 联赛 ---
    dc_arts: dict[str, DCArtifact] = {}
    for lg in {r.league for r in week_rows}:
        pool = [tr for tr in dc_pools.get(lg, []) if tr.match_date < cutoff]
        if len(pool) < MIN_DC_POOL:
            continue
        try:
            dc_arts[lg] = fit_dc_model(pool, competition=lg, half_life_days=365.0)
        except ValueError:
            audit["dc_fit_failed"] += 1
    # --- C 臂：Skellam 全局池 ---
    sk_rows = [
        SkellamTrainRow(
            supremacy=r.supremacy,
            jc_line=r.jc_line,
            margin=r.goals_home - r.goals_away,
            ou_line=r.ou_line,
            total=r.goals_home + r.goals_away,
        )
        for r in train_face
        if r.supremacy is not None and r.ou_line is not None
    ]
    sk_art = fit_skellam_hhad(sk_rows) if len(sk_rows) >= MIN_DC_POOL else None
    # --- B 臂：线条件 GBM 全局池（min-pool 门槛）---
    gbm_art = None
    if len(train_face) >= GBM_MIN_POOL:
        samples = [
            (
                {k: r.features.get(k) for k in HHAD_GBM_FEATURES},
                _SELECTS[_y_index(r)],
            )
            for r in train_face
        ]
        gbm_art = fit_gbm_model(
            samples, train_window_end=cutoff, feature_names=HHAD_GBM_FEATURES
        )
    else:
        audit["gbm_thin_weeks"] += 1
    return dc_arts, sk_art, gbm_art


def _predict_row(
    r: HhadReplayRow,
    week_key: str,
    dc_arts: dict[str, DCArtifact],
    sk_art: SkellamHhadArtifact | None,
    gbm_art: GBMArtifact | None,
) -> dict[str, Any]:
    """单周单场三臂预测行。"""
    pa = None
    art = dc_arts.get(r.league)
    if art is not None:
        try:
            pa = art.predict(r.home, r.away).hhad(r.jc_line)
        except (KeyError, ValueError):
            pa = None  # 球队不在池/rho 越界（引擎 L1051 同款跳过语义）
    pc = (
        None
        if sk_art is None
        else sk_art.predict_hhad(r.supremacy, r.ou_line, r.jc_line)
    )
    pb = None
    if gbm_art is not None:
        # 按工件特征名逐位取数（防未来异面工件静默错位——correctness F3）
        row_mat = np.array(
            [
                [
                    (np.nan if (v := r.features.get(k)) is None else float(v))
                    for k in gbm_art.feature_names
                ]
            ]
        )
        probs = gbm_art.booster.predict(row_mat)[0]
        pb = dict(zip(_SELECTS, (float(p) for p in probs), strict=True))
    return {
        "sid": r.sid,
        "week": week_key,
        "season": r.season,
        "era": r.era,
        "y": _y_index(r),
        "line": r.jc_line,
        "line_group": _line_group(r.jc_line),
        "kickoff": r.kickoff,
        "jc": r.jc_probs,
        "A": None if pa is None else (pa["h"], pa["d"], pa["a"]),
        "B": None if pb is None else (pb["h"], pb["d"], pb["a"]),
        "C": None if pc is None else (pc["h"], pc["d"], pc["a"]),
    }


def run_hhad_replay(
    duck_con: duckdb.DuckDBPyConnection, jc_gold_parquet: Path
) -> dict[str, Any]:
    """全量回放（纯计算；report 由调用方单次落盘——一读不回头）。"""
    face, coverage = load_hhad_replay_face(duck_con, jc_gold_parquet)
    dc_pools = load_dc_universe(duck_con)
    weeks: dict[str, list[HhadReplayRow]] = {}
    for row in face:
        weeks.setdefault(match_week_key(row.kickoff), []).append(row)
    preds: list[dict[str, Any]] = []
    audit = {"weeks": 0, "dc_fit_failed": 0, "skipped_rows": 0, "gbm_thin_weeks": 0}

    for week_key in sorted(weeks):
        week_rows = weeks[week_key]
        cutoff = min(r.kickoff for r in week_rows)
        train_face = [r for r in face if r.kickoff < cutoff]
        if not train_face:
            audit["skipped_rows"] += len(week_rows)
            continue  # 首周无训练面（warm-up 自然形成）
        if max(r.kickoff for r in train_face) >= cutoff:  # 防前视（常开）
            latest = max(r.kickoff for r in train_face)
            raise AssertionError(f"look-ahead: train {latest} >= week {cutoff}")
        dc_arts, sk_art, gbm_art = _fit_week_arms(
            dc_pools, train_face, week_rows, cutoff, audit
        )
        audit["weeks"] += 1
        preds.extend(
            _predict_row(r, week_key, dc_arts, sk_art, gbm_art) for r in week_rows
        )
    # warm-up 锚=全读数面起点（含首周跳过行——fm23 同口径；锚在首个被预测
    # 行会使有效 warm-up 随首周缺口漂移延长，correctness F1）
    face_start = min(r.kickoff for r in face) if face else None
    return _metrics(preds, coverage | audit, face_start=face_start)


def _y_index(r: HhadReplayRow) -> int:
    margin = r.goals_home - r.goals_away + int(r.jc_line)
    return 0 if margin > 0 else (1 if margin == 0 else 2)


def _lineage_block(
    preds: list[dict[str, Any]], face_start: str | None
) -> dict[str, Any]:
    """主指标块：6 格 × 两臂 ΔLL vs JC 收盘（warm-up 外），BH 跨 12 格。"""

    def past_warmup(p: dict[str, Any]) -> bool:
        # E-56 谱系 warm-up：面起 28 日外（fm23 同款）
        return face_start is not None and (
            _days_between(face_start, p["kickoff"]) >= WARMUP_DAYS
        )

    in_window = [
        p
        for p in preds
        if p["kickoff"] <= LINEAGE_END and p["season"] not in LINEAGE_EXCLUDE_SEASONS
    ]
    cells: list[tuple[str, float]] = []
    lineage: dict[str, Any] = {}
    for arm in LINEAGE_ARMS:
        for lg in LINEAGE_LINE_GROUPS:
            for era in LINEAGE_ERAS:
                rows = [
                    p
                    for p in in_window
                    if p[arm] is not None
                    and p["line_group"] == lg
                    and p["era"] == era
                    and past_warmup(p)
                ]
                if not rows:
                    # §4.5 族尺寸固定：空格垫 p=1.0 占位（multiple_testing
                    # 模块注：垫底占位不改真实候选秩次）
                    cells.append((f"{arm}|{lg}|{era}", 1.0))
                    continue
                diff = np.array(
                    [
                        _logscore(p[arm], p["y"]) - _logscore(p["jc"], p["y"])
                        for p in rows
                    ]
                )
                t, p_one = _one_sided_t(diff)
                dm, dm_p = diebold_mariano([-d for d in diff], lag=1)
                key = f"{arm}|{lg}|{era}"
                lineage[key] = {
                    "n": len(rows),
                    "delta_ll": float(diff.mean()),
                    "t": t,
                    "p_one_sided": p_one,
                    "dm": dm,
                    "dm_p": dm_p,
                }
                cells.append((key, p_one))
    adj = bh_adjusted_p(cells)
    for key, entry in lineage.items():
        entry["bh_adj_p"] = adj.get(key)
    any_sig = any(
        e["delta_ll"] > 0
        and e["bh_adj_p"] is not None
        and e["bh_adj_p"] < LINEAGE_ALPHA
        for e in lineage.values()
    )
    return {"lineage_cells": lineage, "lineage_any_significant": any_sig}


def _metrics(
    preds: list[dict[str, Any]], audit: dict[str, int], *, face_start: str | None
) -> dict[str, Any]:
    """Prereg §4 指标：资格门 + 12 格主指标（BH）+ 分层 RPS + 判读词。"""
    arms = ("A", "B", "C")
    by_arm: dict[str, list[tuple[tuple[float, float, float], int]]] = {
        a: [(p[a], p["y"]) for p in preds if p[a] is not None] for a in arms
    }
    report: dict[str, Any] = {
        # §2.7-2 深线显式账目：|线|≥3 场 had 侧特征系统性缺失（B 臂 NaN
        # 原生缺值、C 臂 supremacy 在则仍在）——账目可见不静默
        "line_deep_rows": sum(1 for p in preds if abs(p["line"]) >= DEEP_LINE_ABS),
        "prereg": {
            "gate_alpha": GATE_ALPHA,
            "lineage_alpha": LINEAGE_ALPHA,
            "warmup_days": WARMUP_DAYS,
            "line_groups": LINEAGE_LINE_GROUPS,
            "eras": LINEAGE_ERAS,
            "lineage_end": LINEAGE_END,
            "lineage_exclude_seasons": LINEAGE_EXCLUDE_SEASONS,
            "gbm_min_pool": GBM_MIN_POOL,
            "n_cells": len(LINEAGE_LINE_GROUPS) * len(LINEAGE_ERAS) * len(LINEAGE_ARMS),
            # B 臂特征面身份钉入工件（受染/修复面工件外观同构——correctness F1）
            "gbm_features_sha256": hashlib.sha256(
                "|".join(HHAD_GBM_FEATURES).encode()
            ).hexdigest(),
            "gbm_features_n": len(HHAD_GBM_FEATURES),
        },
        "coverage": audit | {"pred_rows": len(preds)},
    }
    # 资格门：成对 vs A（单侧 t on per-row RPS 差）
    gate: dict[str, Any] = {}
    for arm in ("B", "C"):
        pairs = [
            (p[arm], p["A"], p["y"])
            for p in preds
            if p[arm] is not None and p["A"] is not None
        ]
        if not pairs:
            gate[arm] = {"n_pair": 0, "verdict": "absent"}
            continue
        diff = np.array([rps(pa, y) - rps(pb, y) for pa, pb, y in pairs])
        t, p_one = _one_sided_t(-diff)  # H1: arm 优于 A（RPS 差取负）
        mean_d = float(diff.mean())
        gate[arm] = {
            "n_pair": len(pairs),
            "delta_rps_vs_A": mean_d,
            "t": t,
            "p_one_sided": p_one,
            "noninferior": mean_d <= 0.0,
            "superior": mean_d < 0.0 and p_one < GATE_ALPHA,
        }
    report["gate_vs_A"] = gate
    report["rps_overall"] = {
        arm: {
            "n": len(rows),
            "rps": float(np.mean([rps(pr, y) for pr, y in rows])) if rows else None,
        }
        for arm, rows in by_arm.items()
    }
    jc_rows = [(p["jc"], p["y"]) for p in preds]
    report["rps_overall"]["jc_close"] = {
        "n": len(jc_rows),
        "rps": float(np.mean([rps(pr, y) for pr, y in jc_rows])) if jc_rows else None,
    }
    # 主指标块（§4.1/§4.5：warm-up+12 格+BH）
    lineage_block = _lineage_block(preds, face_start)
    report["lineage_cells"] = lineage_block["lineage_cells"]
    report["verdict"] = {
        "gate": {arm: g.get("superior") for arm, g in gate.items()},
        "lineage_any_significant": lineage_block["lineage_any_significant"],
    }
    # 分层 RPS（era/season）
    for dim in ("era", "season"):
        out: dict[str, dict[str, float]] = {}
        for val in sorted({p[dim] for p in preds}):
            sub = [p for p in preds if p[dim] == val]
            out[val] = {
                "n": len(sub),
                **{
                    arm: float(
                        np.mean(
                            [rps(p[arm], p["y"]) for p in sub if p[arm] is not None]
                        )
                    )
                    for arm in arms
                    if any(p[arm] is not None for p in sub)
                },
            }
        report[f"rps_by_{dim}"] = out
    logger.info(
        "hhad-replay: rows={} weeks={} gate={} lineage_cells={}",
        len(preds),
        audit.get("weeks"),
        {k: v.get("superior") for k, v in gate.items()},
        len(report["lineage_cells"]),
    )
    return report


def _days_between(d1: str, d2: str) -> int:
    return (_date.fromisoformat(d2) - _date.fromisoformat(d1)).days
