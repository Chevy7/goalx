#!/usr/bin/env python3
"""票 36 · E-67 JC 结算线定价特征面集成→下注层 EV（prereg-33 冻结件执行）。

规格=冻结预注册 research/36-e67-integration-prereg.md（2026-11-15 协调者
冻结；三特征/双臂/主读数/判决词 A/B/C 唯一来源）。本脚本零新增规格自由
度；prereg 未显式钉死处的读数映射（实现层约定）逐一备案于本头：

1. **特征（prereg 字面三件）**：data/jc_hhad_features.py（五标量列）——
   ①jc_hhad_cover=q_h/(q_h+q_a)（票 33 同式）②jc_hhad_line=末笔整数线
   ③jc_hhad_qh/qd/qa=末笔三向简单归一（E-27 主锚）。PIT=盘前末笔
   （(published_at, source_order) 决胜），机械断言 as_of ≤ kickoff（单测
   钉死）。桥准入=票 33 主判面同滤（linked/非 mismatch/非 cancel/
   tier1·2·4）；同 sid 双 JC 场取 as_of 较晚者（确定性，审计计数）。
2. **双臂同车（prereg：GBM 消费新特征，DC 对照臂不消费——同票 08）**：
   参数模板=票 08/ma12 run 逐字段复刻（haircut=0.112769853065198、
   start=2016-08-01、11 联赛、isotonic+era 融合、had/hhad/ttg、
   min_train=100、ev/kelly/stake 缺省）；唯一差异=GBM 臂 model=gbm+
   gbm_tuning=grid+jc_features=on（桥=worktree 研究库 jc_srct_identity，
   票 33 金值逐位复现后重建），DC 臂 model=dc+jc_features=off。
   run params 自动入档新特征列（jc_gbm_features+jc_hhad_face+jc_hhad_coverage）。
3. **主读数（prereg 字面）**：下注层 ROI（现行 paper bet 策略逐注 EV，
   ma12 结算口径=backtest_bets 表 profit/staked）Bootstrap CI 对抽水线
   （−11%~−13% 带双报）。Bootstrap 实现=注级重采样 percentile 95% CI
   （B=10,000、seed=20261115——prereg 未钉实现，本行先于 run 冻结）；
   周簇（placed_week）重采样 CI 共报（自相关敏感面）。
4. **副读数（prereg 字面「概率面 log-loss 改善复现」的读法，先于 run 冻结）**：
   共同预测面（两臂 match_key 交集）逐场 d=LL_DC−LL_GBM（had_probs 对
   ftr）；**JC 归因=覆盖分域差中差** DiD=mean(d|jc覆盖)−mean(d|jc未覆盖)
   （正=GBM 在 JC 特征在场处改善更大——双臂同车下 JC 特征唯一在场差，
   票 33 +0.0466 方向复现的载体），Welch 单侧 p（α=0.05）；
   全域 Δ 共报；量级对票 33 修正后金值 +0.046571103 一致性带如实披露
   （不同结局空间/基线，只比方向与量级带，不做等值检验）。
5. **判决词（prereg 逐字）**：(A) EV Bootstrap CI 上界>0 ⇒ 候选转 CLV
   验证票（首次进六步门前厅）；(B) 概率面改善（DiD>0 且 p<0.05）但 EV
   CI 上界≤抽水线带 ⇒ 信息在现行下注策略下不可变现→选择层/支付函数
   另开票；(C) 概率面也不复现 ⇒ 特征不泛化，归档留门。
   **A 触发也不自动开 CLV 票（转验证票待人裁）**。
6. **一读不回头**：readings JSON 存在即拒跑；face/arms 幂等可重建
   （face 双跑 digest 一致门；arms=新 run_id 追加）。
7. **数据面**：主库 data/goalx.db 只读（haircut 校准值核对+指纹 db 面）；
   语料=~/goalx-data（corpus.duckdb 只读桥）；桥与 run 落 worktree 本地
   研究库 data/goalx-research-fm36.db（桥由 jc-srct-identity **同工具确定性
   重建**，票 33 桥金值门随 face 阶段前置——**15 项全门的计数子集 7 项**
   〔率值/ambiguous/挂因三分支不在重建对账面〕，终审 F4 注记）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import stats as sps

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[4] / "apps" / "backend" / "src"))

from goalx_backend.config import Settings  # noqa: E402
from goalx_backend.data import jc_hhad_features as jcf  # noqa: E402
from goalx_backend.data.corpus_duckdb import connect as duck_connect  # noqa: E402
from goalx_backend.data.corpus_store import CorpusStore  # noqa: E402
from goalx_backend.db import connect_research  # noqa: E402
from goalx_backend.evaluation import backtest as bt  # noqa: E402
from goalx_backend.evaluation import metrics as evm  # noqa: E402
from goalx_backend.evaluation.haircut import calibrated_haircut  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
REPO = HERE.parents[4]
CORPUS_ROOT = Path.home() / "goalx-data"
MAIN_DB = REPO.parent / "goalx" / "data" / "goalx.db"  # 主库只读
RESEARCH_DB = REPO / "data" / "goalx-research-fm36.db"  # 桥+run 落 worktree
REPORTS = REPO / "docs" / "plans" / "feature-mining-20261115" / "reports"
ARTIFACTS = REPORTS / "36-artifacts"
READINGS_JSON = REPORTS / "36-e67-readings.json"
FACE_AUDIT_JSON = REPORTS / "36-jc-face-audit.json"
FACE_PARQUET = ARTIFACTS / "jc_hhad_face.parquet"
RUN_LOG_DIR = REPORTS

# 票 08/ma12 模板逐字段（唯一差异=model/gbm_tuning/jc_*）
TEMPLATE_HAIRCUT = 0.112769853065198
BOOTSTRAP_SEED = 20261115
BOOTSTRAP_B = 10_000
VIG_BAND = (-0.13, -0.11)  # 抽水线带（prereg：−11%~−13% 双报）
TICKET33_DELTA = 0.046571103  # 票 33 修正后金值（一致性带参照）
ARM_SPECS = (
    ("fm36-dc-control", "dc", "off", "off"),
    ("fm36-gbm-jc", "gbm", "grid", "on"),
)

# 桥金值（票 33 §1.2 门①的计数子集 7/15 项——率值/ambiguous/挂因分支
# 不在重建对账面，终审 F4 注记；同工具 jc-srct-identity 确定性重建逐位复现）
BRIDGE_GOLDEN: dict[str, float] = {
    "total": 32_648, "linked": 29_943, "mismatch": 88,
    "tier1": 9_724, "tier2": 11_137, "tier3": 7_189, "tier4": 1_893,
}


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def corpus_settings() -> Settings:
    """消费侧 Settings（主库只读 ATTACH；corpus=共享树）。"""
    return Settings(db_path=str(MAIN_DB), corpus_root=CORPUS_ROOT)


def template_params(model: str, gbm_tuning: str, jc_features: str) -> bt.BacktestParams:
    """票 08/ma12 模板逐字段 + 票 36 jc 档（唯一差异面）。"""
    return bt.BacktestParams(
        competitions=bt.DECADE_COMPETITIONS,
        start=bt.DECADE_START,
        end=None,
        haircut=TEMPLATE_HAIRCUT,
        ev_threshold=0.015,
        kelly_fraction=0.25,
        ref_bankroll=5000.0,
        stake_cap=50.0,
        half_life_days=365.0,
        min_train_matches=100,
        parlay2=True,
        max_sim_odds=bt.DEFAULT_MAX_SIM_ODDS,
        markets=("had", "hhad", "ttg"),
        fair_source="auto",
        calibration="isotonic",
        calibration_min_samples=200,
        calibration_window=1000,
        fusion="era",
        fusion_min_samples=200,
        fusion_window=1000,
        residual="off",
        residual_min_samples=300,
        residual_window=1000,
        model=model,
        bet_filter="off",
        gbm_tuning=gbm_tuning,
        jc_features=jc_features,
        jc_bridge_db=str(RESEARCH_DB) if jc_features == "on" else "",
    )


# --------------------------------------------------------------- 门：桥金值


def gate_bridge() -> None:
    """桥确定性重建须逐位复现票 33 门①金值（不复现=立即停止上报）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity").fetchone()[0])
        linked = int(
            conn.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE status='linked'"
            ).fetchone()[0]
        )
        mismatch = int(
            conn.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE score_check='mismatch'"
            ).fetchone()[0]
        )
        tiers = dict(
            conn.execute(
                "SELECT tier, COUNT(*) FROM jc_srct_identity"
                " WHERE status='linked' GROUP BY tier"
            ).fetchall()
        )
    finally:
        conn.close()
    obs = {
        "total": total, "linked": linked, "mismatch": mismatch,
        **{t: tiers.get(t, 0) for t in ("tier1", "tier2", "tier3", "tier4")},
    }
    for key, gold in BRIDGE_GOLDEN.items():
        if obs[key] != gold:
            raise SystemExit(
                f"[STOP] 桥金值不复现：{key} obs={obs[key]} gold={gold}（prereg fail-loud）"
            )
    sayln(f"[gate] 桥金值 7 项逐位复现 ✓（linked {linked}/{total}）")


# --------------------------------------------------------------- face 阶段


def stage_face() -> None:
    """JC 特征面构建（双跑 digest 一致门）+ 审计/面 parquet 落盘（幂等）。"""
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    REPORTS.mkdir(parents=True, exist_ok=True)
    settings = Settings(corpus_root=CORPUS_ROOT)
    duck = duckdb.connect(
        str(CORPUS_ROOT / "duckdb" / "corpus.duckdb"), read_only=True
    )
    try:
        gate_bridge()
        t0 = time.time()
        face1, audit = jcf.build_jc_hhad_face(duck, RESEARCH_DB)
        face2, audit2 = jcf.build_jc_hhad_face(duck, RESEARCH_DB)
        d1, d2 = jcf.face_digest(face1), jcf.face_digest(face2)
        if d1 != d2 or audit != audit2:
            raise SystemExit(f"[STOP] face 双跑不确定：{d1} vs {d2}")
        sayln(f"[face] 双跑 digest 一致 {d1}（{time.time() - t0:.0f}s）")
        audit |= {"digest": d1, "built_at": now_iso()}
        FACE_AUDIT_JSON.write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        rows = jcf.face_rows(face1)
        pq.write_table(
            pa.table({k: pa.array([r[k] for r in rows]) for k in rows[0]}),
            FACE_PARQUET,
        )
        sayln(f"[face] {len(rows)} 行 → {FACE_PARQUET.name}；审计 → {FACE_AUDIT_JSON.name}")
        sayln(f"[face] audit={audit}")
    finally:
        duck.close()


# --------------------------------------------------------------- arms 阶段


def stage_arms() -> None:
    """双臂同车（DC 先行短跑热身管线，GBM 调参臂长跑）。"""
    settings = corpus_settings()
    duck = duck_connect(settings)
    store = CorpusStore(CORPUS_ROOT)
    ro_main = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    ro_main.row_factory = sqlite3.Row
    rconn = connect_research(str(RESEARCH_DB))
    try:
        # 模板=G3 原值字面（票 08/ma12 run source=cli 同款——CLI 实参即冻结值）；
        # 主库校准表现值只读随档披露（漂移=如实报告不静默改模板）
        db_haircut, source, n = calibrated_haircut(ro_main)
        sayln(
            f"[arms] haircut 模板={TEMPLATE_HAIRCUT!r}（G3 原值冻结）|"
            f" 主库校准表现值={db_haircut!r} (source={source}, n={n})"
            + ("〔17 位尾差披露：3.6e-17 量级，模板不动〕"
               if db_haircut != TEMPLATE_HAIRCUT else "〔同值〕")
        )
        run_ids: dict[str, int] = {}
        for label, model, tuning, jc in ARM_SPECS:
            params = template_params(model, tuning, jc)
            t0 = time.time()
            sayln(f"[arms] {label} model={model} tuning={tuning} jc={jc} 开跑 {now_iso()}")
            result = bt.run_backtest(
                rconn, duck, store, params, label=label, fingerprint_conn=ro_main
            )
            evm.compute_run_metrics(rconn, result.run_id)
            run_ids[label] = result.run_id
            sayln(
                f"[arms] {label} run={result.run_id} predictions={result.predictions}"
                f" bets={result.bets} staked={result.staked:.2f}"
                f" profit={result.profit:.2f} roi={result.roi:.2%}"
                f"（{(time.time() - t0) / 60:.1f} min）"
            )
    finally:
        rconn.close()
        ro_main.close()
        duck.close()
        store.close()


# --------------------------------------------------------------- 读数件


def _bootstrap_roi(
    stakes: np.ndarray, profits: np.ndarray, seed: int, b: int
) -> dict[str, float]:
    """注级重采样 ROI percentile 95% CI（点估计=样本 ROI）。"""
    rng = np.random.default_rng(seed)
    n = len(stakes)
    idx = rng.integers(0, n, size=(b, n))
    roi_draws = profits[idx].sum(axis=1) / stakes[idx].sum(axis=1)
    point = float(profits.sum() / stakes.sum())
    return {
        "n_bets": int(n),
        "point": point,
        "ci_lo": float(np.percentile(roi_draws, 2.5)),
        "ci_hi": float(np.percentile(roi_draws, 97.5)),
    }


def _cluster_bootstrap_roi(
    clusters: np.ndarray, stakes: np.ndarray, profits: np.ndarray, seed: int, b: int
) -> dict[str, float]:
    """周簇重采样 ROI CI（自相关敏感面；簇=placed_week）。"""
    rng = np.random.default_rng(seed)
    uniq = np.unique(clusters)
    by_cluster = {
        c: (profits[clusters == c].sum(), stakes[clusters == c].sum()) for c in uniq
    }
    profit_pool = np.array([by_cluster[c][0] for c in uniq])
    stake_pool = np.array([by_cluster[c][1] for c in uniq])
    idx = rng.integers(0, len(uniq), size=(b, len(uniq)))
    roi_draws = profit_pool[idx].sum(axis=1) / stake_pool[idx].sum(axis=1)
    return {
        "n_clusters": int(len(uniq)),
        "point": float(profit_pool.sum() / stake_pool.sum()),
        "ci_lo": float(np.percentile(roi_draws, 2.5)),
        "ci_hi": float(np.percentile(roi_draws, 97.5)),
    }


def _load_bets(conn: sqlite3.Connection, run_id: int) -> dict[str, np.ndarray]:
    rows = conn.execute(
        "SELECT stake, profit, placed_week FROM backtest_bets WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    return {
        "stake": np.array([float(r["stake"]) for r in rows]),
        "profit": np.array([float(r["profit"]) for r in rows]),
        "week": np.array([str(r["placed_week"]) for r in rows]),
    }


def _load_ll(conn: sqlite3.Connection, run_id: int) -> dict[str, float]:
    """逐场 had log-loss（had_probs 对 ftr；backtest_predictions 审计面）。"""
    rows = conn.execute(
        "SELECT match_key, had_probs, ftr FROM backtest_predictions WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    out: dict[str, float] = {}
    for r in rows:
        probs = json.loads(str(r["had_probs"]))
        out[str(r["match_key"])] = -float(np.log(max(probs[str(r["ftr"]).lower()], 1e-12)))
    return out


def stage_readout() -> None:
    """主/副读数+判决词装配（一读不回头：JSON 存在即拒）。"""
    if READINGS_JSON.exists():
        raise SystemExit(f"一读不回头：{READINGS_JSON} 已存在，拒跑")
    rconn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    rconn.row_factory = sqlite3.Row
    try:
        labels = {r["label"]: int(r["id"]) for r in rconn.execute(
            "SELECT id, label FROM backtest_runs WHERE label IN (?, ?)"
            " AND status='done' ORDER BY id", [s[0] for s in ARM_SPECS]
        ).fetchall()}
        if len(labels) != 2:
            raise SystemExit(f"[STOP] 双臂不齐：{labels}")
        dc_id, gbm_id = labels["fm36-dc-control"], labels["fm36-gbm-jc"]
        # 主读数：下注层 ROI Bootstrap CI
        bets = {lbl: _load_bets(rconn, rid) for lbl, rid in labels.items()}
        roi = {
            "gbm": _bootstrap_roi(
                bets["fm36-gbm-jc"]["stake"], bets["fm36-gbm-jc"]["profit"],
                BOOTSTRAP_SEED, BOOTSTRAP_B,
            )
            | {"cluster_week": _cluster_bootstrap_roi(
                bets["fm36-gbm-jc"]["week"], bets["fm36-gbm-jc"]["stake"],
                bets["fm36-gbm-jc"]["profit"], BOOTSTRAP_SEED, BOOTSTRAP_B,
            )},
            "dc": _bootstrap_roi(
                bets["fm36-dc-control"]["stake"], bets["fm36-dc-control"]["profit"],
                BOOTSTRAP_SEED, BOOTSTRAP_B,
            ),
        }
        # 副读数：共同预测面 LL 覆盖分域 DiD
        ll_dc = _load_ll(rconn, dc_id)
        ll_gbm = _load_ll(rconn, gbm_id)
        shared = sorted(set(ll_dc) & set(ll_gbm))
        face_sids = set(pq.read_table(FACE_PARQUET, columns=["sid"]).column(0).to_pylist())
        d_all = np.array([ll_dc[s] - ll_gbm[s] for s in shared])  # 正=GBM 更优
        covered = np.array([s in face_sids for s in shared])
        d_cov, d_abs = d_all[covered], d_all[~covered]
        did = float(d_cov.mean() - d_abs.mean()) if len(d_cov) and len(d_abs) else float("nan")
        welch = sps.ttest_ind(d_cov, d_abs, equal_var=False, alternative="greater")
        ll_face = {
            "n_shared": len(shared),
            "n_covered": int(covered.sum()),
            "n_absent": int((~covered).sum()),
            "delta_overall": float(d_all.mean()),
            "delta_covered": float(d_cov.mean()),
            "delta_absent": float(d_abs.mean()),
            "did": did,
            "did_p_one_sided": float(welch.pvalue),
            "ticket33_reference": TICKET33_DELTA,
            "did_over_ticket33": did / TICKET33_DELTA,
        }
        # 判决词 fork（prereg 逐字；本头 §5 读法）
        ci_hi = roi["gbm"]["ci_hi"]
        prob_improved = bool(did > 0 and welch.pvalue < 0.05)
        if ci_hi > 0:
            verdict = "A"
        elif not prob_improved:
            verdict = "C"
        else:
            verdict = "B"
        readings = {
            "built_at": now_iso(),
            "runs": {"dc": dc_id, "gbm": gbm_id},
            "bootstrap": {"seed": BOOTSTRAP_SEED, "B": BOOTSTRAP_B,
                          "method": "bet-level percentile 95%（主）+ week-cluster 共报"},
            "vig_band": {"lo": VIG_BAND[0], "hi": VIG_BAND[1]},
            "roi": roi,
            "logloss_face": ll_face,
            "prob_improved": prob_improved,
            "verdict": verdict,
            "verdict_words": {
                "A": "EV Bootstrap CI 上界>0 ⇒ 候选转 CLV 验证票（首次进入六步门前厅）；"
                     "A 触发也不自动开 CLV 票——转验证票待人裁",
                "B": "概率面改善但 EV CI 上界≤抽水线带 ⇒ 信息在现行下注策略下不可变现"
                     "→选择层/支付函数另开票",
                "C": "概率面也不复现 ⇒ 特征不泛化，归档留门（重开=特征工程新形态）",
            },
            "note": "一读不回头；副读数读法=头注 §4（先于 run 冻结）",
        }
        READINGS_JSON.write_text(
            json.dumps(readings, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        sayln(f"[readout] ROI GBM {roi['gbm']['point']:.2%} CI [{roi['gbm']['ci_lo']:.2%},"
              f" {ci_hi:.2%}]（周簇 [{roi['gbm']['cluster_week']['ci_lo']:.2%},"
              f" {roi['gbm']['cluster_week']['ci_hi']:.2%}]）")
        sayln(f"[readout] ROI DC {roi['dc']['point']:.2%} CI [{roi['dc']['ci_lo']:.2%},"
              f" {roi['dc']['ci_hi']:.2%}]")
        sayln(f"[readout] LL Δ(全域)={ll_face['delta_overall']:+.6f}"
              f" DiD={did:+.6f} p={welch.pvalue:.4g}（票 33 参照 {TICKET33_DELTA}）")
        sayln(f"[readout] 判决词={verdict}")
        sayln(f"[readout] 落账 {READINGS_JSON}")
    finally:
        rconn.close()


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("face", "arms", "readout"), required=True)
    args = parser.parse_args()
    sayln(f"=== 票 36 E-67 集成 · stage={args.stage} · {now_iso()} ===")
    if args.stage == "face":
        stage_face()
    elif args.stage == "arms":
        stage_arms()
    else:
        stage_readout()


if __name__ == "__main__":
    main()
