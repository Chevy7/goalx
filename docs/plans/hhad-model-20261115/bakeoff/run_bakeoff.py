"""票 06 bake-off：三臂 fixture 面族间对照（只读，零写入）。

臂：A=DC-derived hhad（incumbent，引擎 fit_dc_model+ScoreMatrix.hhad 现状）
   B=线条件三向 GBM（PIT 安全赛前特征 + JC 五特征 + supremacy/gap）
   C=Skellam 净胜球臂（市场 supremacy/OU 校准 → Skellam → JC 线三向）
基线参照：JC hhad 收盘三向（qh/qd/qa，E-56 谱系对照锚）。

纪律：walk-forward 按季（cutoff=当季最早 kickoff 前一日，引擎
assert_no_lookahead 同款断言）；全输入只读；确定性（lightgbm
deterministic+固定 seed、行序固定）。读数=RPS（vs A 成对）+ 对 JC
收盘的定价增益方向（Δlog-score 粗向，不追显著性）。
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from goalx_backend.modelling.dc_model import TrainingRow, fit_dc_model
from goalx_backend.modelling.gbm_model import fit_gbm_model

REPO = Path("/Users/chevy/Desktop/code/goalx")
MF = "read_parquet('/Users/chevy/goalx-data/gold/goalx/match_features/all/data.parquet')"
JC = f"read_parquet('{REPO}/docs/plans/feature-mining-20261115/reports/36-artifacts/jc_hhad_face.parquet')"
OUT = REPO / ".scratch/hhad-model-20261115/bakeoff"
SEED = 20261115
HALF_LIFE = 365.0
MIN_DC_POOL = 100  # 引擎 min_train_matches 同值
FIRST_SEASON = "2016-17"

# arm B 特征：match_features 赛前 PIT 安全列（赛后观测列——xG/技统/半场——
# 与身份列剔除）+ JC 五特征 + 派生 supremacy/gap（符号已实证：
# ah_close_line_med 正=主让、fd_ahc_line 负=主让）
MF_PREMATCH = [
    "elo_home_pre", "elo_away_pre",
    "psc_home", "psc_draw", "psc_away",
    "psh_home", "psh_draw", "psh_away",
    "avgc_home", "avgc_draw", "avgc_away",
    "fd_avg_ou_over", "fd_avg_ou_under", "fd_avgc_ou_over", "fd_avgc_ou_under",
    "fd_ah_line", "fd_avg_ah_home", "fd_avg_ah_away",
    "fd_ahc_line", "fd_avgc_ah_home", "fd_avgc_ah_away",
    "close1x2_books", "close1x2_h", "close1x2_d", "close1x2_a",
    "close1x2_cons_h", "close1x2_cons_d", "close1x2_cons_a",
    "q1h1x2_h", "q1h1x2_d", "q1h1x2_a", "q24h1x2_h", "q24h1x2_d", "q24h1x2_a",
    "q1hah_line", "q1hah_home_water", "q1hah_away_water",
    "q24hah_line", "q24hah_home_water", "q24hah_away_water",
    "ah_n_books", "ah_open_line_med", "ah_close_line_med", "ah_line_drift",
    "ah_close_dispersion", "ah_close_home_water_med", "ah_close_away_water_med",
    "ah_anchor_open_line", "ah_anchor_close_line", "ah_anchor_drift",
    "ah_anchor_close_home_water", "ah_anchor_close_away_water",
    "ou_n_books", "ou_open_line_med", "ou_close_line_med", "ou_line_drift",
    "ou_close_dispersion", "ou_close_over_water_med", "ou_close_under_water_med",
    "ah_n_early", "ah_n_pre", "ah_n_inplay",
    "ou_n_early", "ou_n_pre", "ou_n_inplay",
]
JC_FEATURES = ["jc_hhad_cover", "jc_hhad_line", "jc_hhad_qh", "jc_hhad_qd", "jc_hhad_qa"]
DERIVED = ["supremacy_close", "gap_close", "fd_supremacy", "fd_gap"]
B_FEATURES = MF_PREMATCH + JC_FEATURES + DERIVED


def load_universe() -> pd.DataFrame:
    con = duckdb.connect()
    sel = ["m.sid", "m.league", "m.kickoff", "m.season", "m.home", "m.away",
           "m.home_goals", "m.away_goals", "m.era", "m.admin_excluded"]
    sel += [f"m.{c}" for c in MF_PREMATCH] + [f"j.{c}" for c in JC_FEATURES]
    df = con.execute(
        f"""
        SELECT {', '.join(sel)}
        FROM {MF} m JOIN {JC} j USING (sid)
        WHERE m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL
          AND COALESCE(m.admin_excluded, false) = false
          AND j.jc_hhad_line = floor(j.jc_hhad_line)
        ORDER BY m.sid
        """
    ).df()
    assert not df["jc_hhad_line"].isna().any()
    # 派生（符号实证：srct med 正=主让；fd 负=主让；gap≈0 对齐 R3）
    df["supremacy_close"] = df["ah_close_line_med"]
    df["gap_close"] = df["jc_hhad_line"] + df["ah_close_line_med"]
    df["fd_supremacy"] = -df["fd_ahc_line"]
    df["fd_gap"] = df["jc_hhad_line"] - df["fd_ahc_line"]
    margin = df["home_goals"] - df["away_goals"] + df["jc_hhad_line"]
    df["y"] = np.select([margin > 0, margin == 0], [0, 1], default=2)  # H/D/A
    df["kick_date"] = pd.to_datetime(df["kickoff"]).dt.date
    return df


def skellam_three_way(
    lam_h: np.ndarray, lam_a: np.ndarray, jc_line: np.ndarray
) -> np.ndarray:
    """Skellam(λh,λa) 净胜球分布 → JC 整数线三向 (n,3)。"""
    k = np.arange(0, 26)
    fact = np.array([math.factorial(i) for i in k], dtype=float)
    ph = (
        np.exp(-lam_h[:, None])
        * np.power(lam_h[:, None], k[None, :]) / fact[None, :]
    )
    pa = (
        np.exp(-lam_a[:, None])
        * np.power(lam_a[:, None], k[None, :]) / fact[None, :]
    )
    out = np.zeros((len(lam_h), 3))
    for d in range(-15, 16):
        # P(margin=d) = Σ_a ph[a+d]*pa[a]
        if d >= 0:
            p = np.einsum("ij,ij->i", ph[:, d:], pa[:, : ph.shape[1] - d])
        else:
            p = np.einsum("ij,ij->i", ph[:, : pa.shape[1] + d], pa[:, -d:])
        grp = np.sign(d + jc_line)  # >0 H / =0 D / <0 A
        out[:, 0] += np.where(grp > 0, p, 0.0)
        out[:, 1] += np.where(grp == 0, p, 0.0)
        out[:, 2] += np.where(grp < 0, p, 0.0)
    return out / out.sum(axis=1, keepdims=True)


def ols(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """最小二乘 y=a+b*x（秩亏退均值）。"""
    xm, ym = x.mean(), y.mean()
    den = ((x - xm) ** 2).sum()
    b = ((x - xm) * (y - ym)).sum() / den if den > 1e-12 else 0.0
    return ym - b * xm, b


def rps_rows(probs: np.ndarray, y: np.ndarray) -> np.ndarray:
    """有序三分类 RPS（metrics.rps 同式向量化）。"""
    cp = np.cumsum(probs[:, :2], axis=1)
    co = (y[:, None] <= np.arange(2)[None, :]).astype(float)
    return ((cp - co) ** 2).sum(axis=1) / 2.0


def main() -> None:
    uni = load_universe()
    full = duckdb.connect().execute(
        f"SELECT league, home, away, home_goals, away_goals,"
        f" CAST(kickoff AS DATE) kick_date FROM {MF}"
        f" WHERE COALESCE(admin_excluded, false) = false ORDER BY sid"
    ).df()  # DC 训练用全量 gold 面（incumbent 同源，不限 JC 面）
    full["kick_date"] = pd.to_datetime(full["kick_date"]).dt.date
    seasons = sorted(s for s in uni["season"].unique() if s >= FIRST_SEASON)
    pred_rows: list[dict[str, object]] = []
    audit = {"dc_league_skipped": 0, "dc_team_missing": 0, "gbm_train_rows": 0}

    for season in seasons:
        te = uni[uni["season"] == season]
        cutoff = min(te["kick_date"]) - timedelta(days=1)
        tr_uni = uni[uni["kick_date"] <= cutoff]
        tr_full = full[full["kick_date"] <= cutoff]
        assert max(tr_uni["kick_date"]) < min(te["kick_date"])  # 防前视
        # --- 臂 A：DC per league（全量 gold 训练面）---
        preds_a: dict[str, tuple[float, float, float]] = {}
        for league, te_l in te.groupby("league", sort=True):
            tr_l = tr_full[tr_full["league"] == league]
            if len(tr_l) < MIN_DC_POOL:
                audit["dc_league_skipped"] += len(te_l)
                continue
            rows = [
                TrainingRow(str(d), str(h), str(a), int(hg), int(ag))
                for d, h, a, hg, ag in zip(
                    tr_l["kick_date"], tr_l["home"], tr_l["away"],
                    tr_l["home_goals"], tr_l["away_goals"], strict=True,
                )
            ]
            try:
                art = fit_dc_model(
                    rows, competition=str(league), half_life_days=HALF_LIFE
                )
            except ValueError:
                audit["dc_league_skipped"] += len(te_l)
                continue
            for sid, h, a, line in zip(
                te_l["sid"], te_l["home"], te_l["away"],
                te_l["jc_hhad_line"], strict=True,
            ):
                try:
                    view = art.predict(str(h), str(a)).hhad(float(line))
                except KeyError:
                    audit["dc_team_missing"] += 1
                    continue
                except ValueError:
                    # 引擎同款（backtest L1051）：rho 越界工件不可预测 → 跳过
                    audit["dc_team_missing"] += 1
                    continue
                preds_a[str(sid)] = (view["h"], view["d"], view["a"])
        # --- 臂 B：线条件三向 GBM（引擎 fit_gbm_model 原件，全联赛池）---
        samples = [
            (
                {k: (None if pd.isna(v) else float(v))
                 for k, v in row.items()},
                "HDA"[int(y)],
            )
            for row, y in zip(
                tr_uni[B_FEATURES].to_dict(orient="records"),
                tr_uni["y"], strict=True,
            )
        ]
        gbm_art = fit_gbm_model(
            samples, train_window_end=str(cutoff), feature_names=B_FEATURES
        )
        audit["gbm_train_rows"] += len(samples)
        pb = gbm_art.booster.predict(te[B_FEATURES].to_numpy(dtype=float))
        # --- 臂 C：Skellam（train 期 OLS 校准）---
        m_sup, m_line, m_margin = (
            tr_uni["supremacy_close"].to_numpy(float),
            tr_uni["jc_hhad_line"].to_numpy(float),
            (tr_uni["home_goals"] - tr_uni["away_goals"]).to_numpy(float),
        )
        ok = np.isfinite(m_sup) & np.isfinite(m_line) & np.isfinite(m_margin)
        x = np.column_stack([m_sup[ok], m_line[ok]])
        b_vec = np.linalg.lstsq(
            np.column_stack([x, np.ones(len(x))]), m_margin[ok], rcond=None
        )[0]
        tot_x = tr_uni["ou_close_line_med"].to_numpy(float)
        tot_y = (tr_uni["home_goals"] + tr_uni["away_goals"]).to_numpy(float)
        ok2 = np.isfinite(tot_x) & np.isfinite(tot_y)
        a_t, b_t = ols(tot_x[ok2], tot_y[ok2])
        sup_te = (
            b_vec[0] * te["supremacy_close"].to_numpy(float)
            + b_vec[1] * te["jc_hhad_line"].to_numpy(float) + b_vec[2]
        )
        sup_te = np.where(np.isfinite(sup_te), np.clip(sup_te, -4.0, 4.0), np.nan)
        tot_te = a_t + b_t * te["ou_close_line_med"].to_numpy(float)
        tot_te = np.where(
            np.isfinite(tot_te), np.clip(tot_te, 1.0, 6.0), np.nan
        )
        lam_h = np.where(np.isnan(sup_te) | np.isnan(tot_te), np.nan,
                         (tot_te + sup_te) / 2)
        lam_a = np.where(np.isnan(lam_h), np.nan, (tot_te - sup_te) / 2)
        okc = np.isfinite(lam_h) & np.isfinite(lam_a) & (lam_h > 0.05) & (lam_a > 0.05)
        pc = np.full((len(te), 3), np.nan)
        if okc.any():
            pc[okc] = skellam_three_way(
                lam_h[okc], lam_a[okc], te["jc_hhad_line"].to_numpy(float)[okc]
            )
        # --- 收集 ---
        sids = te["sid"].tolist()
        jc_probs = te[["jc_hhad_qh", "jc_hhad_qd", "jc_hhad_qa"]].to_numpy(float)
        for i, sid in enumerate(sids):
            pred_rows.append({
                "sid": sid, "season": season,
                "era": str(te["era"].iloc[i]), "league": str(te["league"].iloc[i]),
                "y": int(te["y"].iloc[i]), "line": float(te["jc_hhad_line"].iloc[i]),
                "jc": jc_probs[i].tolist(),
                "A": preds_a.get(str(sid)),
                "B": pb[i].tolist(),
                "C": None if np.isnan(pc[i]).any() else pc[i].tolist(),
            })
        print(f"[{season}] n={len(te)} A_hit={len(preds_a)} "
              f"C_hit={int(okc.sum())}", flush=True)

    df = pd.DataFrame(pred_rows)
    df.to_parquet(OUT / "preds.parquet")
    y = df["y"].to_numpy()
    jc = np.vstack(df["jc"].to_numpy())
    arms = {}
    for arm in ("jc", "A", "B", "C"):
        rows = df[arm].to_numpy()
        mask = np.array([r is not None and np.all(np.isfinite(r)) for r in rows])
        probs = np.vstack(rows[mask])
        arms[arm] = {"mask": mask, "probs": probs, "y": y[mask]}
    report: dict[str, object] = {
        "universe": {
            "rows": int(len(df)),
            "seasons": seasons,
            "by_era": df.groupby("era").size().to_dict(),
            "audit": audit,
        }
    }
    mets: dict[str, dict[str, object]] = {}
    for arm, d in arms.items():
        mets[arm] = {
            "n": int(d["mask"].sum()),
            "rps": float(rps_rows(d["probs"], d["y"]).mean()),
            "logscore": float(
                np.log(np.maximum(
                    d["probs"][np.arange(len(d["y"])), d["y"]], 1e-15
                )).mean()
            ),
        }
    # 成对 vs A（资格门口径：与 A 共同行）
    a_mask = arms["A"]["mask"]
    for arm in ("jc", "B", "C"):
        m = a_mask & arms[arm]["mask"]
        ra = rps_rows(arms["A"]["probs"][m], y[m])
        rb = rps_rows(arms[arm]["probs"][m], y[m])
        la = np.log(np.maximum(
            arms["A"]["probs"][m][np.arange(m.sum()), y[m]], 1e-15))
        lb = np.log(np.maximum(
            arms[arm]["probs"][m][np.arange(m.sum()), y[m]], 1e-15))
        mets[f"{arm}_vs_A"] = {
            "n_pair": int(m.sum()),
            "rps": float(rb.mean()),
            "rps_A": float(ra.mean()),
            "delta_rps_vs_A": float(rb.mean() - ra.mean()),
            "delta_logscore_vs_A": float((lb - la).mean()),
        }
    # 定价增益方向：对 JC 收盘（E-56 谱系粗向）
    for arm in ("A", "B", "C"):
        m = arms["jc"]["mask"] & arms[arm]["mask"]
        larm = np.log(np.maximum(
            arms[arm]["probs"][m][np.arange(m.sum()), y[m]], 1e-15))
        ljc = np.log(np.maximum(
            arms["jc"]["probs"][m][np.arange(m.sum()), y[m]], 1e-15))
        mets[f"{arm}_vs_jc"] = {
            "n_pair": int(m.sum()),
            "delta_logscore": float((larm - ljc).mean()),
        }
    # era 分层（各臂全行）
    by_era: dict[str, dict[str, dict[str, float]]] = {}
    for era in sorted(df["era"].unique()):
        em = (df["era"] == era).to_numpy()
        by_era[era] = {}
        for arm in ("jc", "A", "B", "C"):
            m = em & arms[arm]["mask"]
            if m.sum() == 0:
                continue
            probs, yy = arms[arm]["probs"][m], y[m]
            by_era[era][arm] = {
                "n": int(m.sum()),
                "rps": float(rps_rows(probs, yy).mean()),
            }
    report["metrics"] = mets
    report["by_era"] = by_era
    report["by_season"] = {
        s: {
            arm: float(rps_rows(
                arms[arm]["probs"][(df["season"][arms[arm]["mask"]] == s).to_numpy()],
                y[arms[arm]["mask"]][(df["season"][arms[arm]["mask"]] == s).to_numpy()],
            ).mean()) for arm in ("A", "B", "C") if (df["season"][arms[arm]["mask"]] == s).any()
        } for s in seasons
    }
    (OUT / "readings.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
    print(json.dumps(mets, indent=2))


if __name__ == "__main__":
    main()
