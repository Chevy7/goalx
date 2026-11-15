#!/usr/bin/env python3
"""票 26 E-59 correctness 审查批修——聚类共报/留一联赛/判别诊断定向补算。

审查（coordinator 转达）要求补三类数字的机器侧核验与落盘（W1/W2/W3/W5）：

1. **W1 聚类共报**：H-A2 分层 z 的**场聚类 CR1** 共报（行=(场,书) 同场共享
   赛果/共识，未聚类 V=Σp̄(1−p̄) 低估 SE）；H-A4 符号检验的场聚类 z 共报；
   H-A2 确认窗同式。主判形态（分层 z/符号检验原式）不动——本脚本只产
   共报列，不改判据。
2. **W3 留一联赛**：14 层 O−E 符号面 + 留一联赛合并 z 全正性核验。
3. **W2 判别诊断（可复算部分）**：一阶对照（d_H>0 同式分层 z）、
   sign(a_H)~sign(d_H) 一致率、基线全局失校（验证窗全残差行 mean(y−p̄_H)）。
   审查复合结论（楔子+失校复合体）随更正注入账，归因审查。

面与变量构造=anomaly.py 逐字复用（同库同码确定性重算，非再读——读数
统计不变，仅补推断列）。产物 ``clustered_correport.json``（本目录）。

用法：``uv run python docs/plans/feature-mining-20261115/research/26-e59-anomaly/clustered_correport.py``
"""

from __future__ import annotations

import bisect
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[4]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
for p in (str(_SRC), str(_HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

import anomaly as az  # noqa: E402  冻结脚本逐字复用
from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data.corpus_duckdb import corpus_duckdb_path  # noqa: E402


def ha2_cluster_rows(
    panel: az.Panel, anomaly: az.AnomalyFace, baseline: dict[int, np.ndarray], window: str
) -> dict[str, Any]:
    """H-A2 聚类共报：δ=y−p̄_H 按**场**聚类 CR1 z（主判分层 z 不动，此为共报列）。"""
    mask = panel.window(window)
    delta: list[float] = []
    cluster: list[int] = []
    d_rows: list[float] = []  # W2 一阶对照（d_H>0 同面）
    for q, r in enumerate(anomaly.rows):
        if not mask[r]:
            continue
        m = int(panel.match_code[r])
        if m not in baseline:
            continue
        if anomaly.a[q, az._H_DIR] > 0:  # noqa: SLF001 冻结判读维常量
            delta.append(float(panel.outcome[r] == 0) - float(baseline[m][0]))
            cluster.append(m)
        d_h = panel.d(az._H_DIR)[r]
        if d_h > 0:
            d_rows.append(float(panel.outcome[r] == 0) - float(baseline[m][0]))
    out = az.clustered_mean_reading(np.array(delta), np.array(cluster))
    out["mde80_pp"] = az.MDE80_K * out["se_cl"] * 100
    # 一阶对照（W2）：d_H>0 同式未聚类分层 z（league 层 O/E/V 与主判同构）
    return {**out, "n_d_control_rows": len(d_rows)}


def ha2_league_loo(
    panel: az.Panel, anomaly: az.AnomalyFace, baseline: dict[int, np.ndarray], window: str
) -> dict[str, Any]:
    """W3：逐联赛 O−E 与留一联赛合并 z（(Σ_{l≠k}(O−E))/√(Σ_{l≠k}V)）。"""
    mask = panel.window(window)
    y: list[int] = []
    probs: list[float] = []
    strata: list[str] = []
    for q, r in enumerate(anomaly.rows):
        if anomaly.a[q, az._H_DIR] <= 0 or not mask[r]:  # noqa: SLF001
            continue
        m = int(panel.match_code[r])
        if m not in baseline:
            continue
        y.append(int(panel.outcome[r] == 0))
        probs.append(float(baseline[m][0]))
        strata.append(panel.league_names[int(panel.league_idx[r])])
    reading = az.stratified_z(np.array(y), np.array(probs), np.array(strata))
    per = reading["per_stratum"]
    loo: dict[str, float] = {}
    for k in per:
        o = sum(v["o"] for lg, v in per.items() if lg != k)
        e = sum(v["e"] for lg, v in per.items() if lg != k)
        v = sum(v["v"] for lg, v in per.items() if lg != k)
        loo[k] = (o - e) / np.sqrt(v)
    return {
        "per_league_oe": {lg: v["o"] - v["e"] for lg, v in per.items()},
        "loo_merged_z": loo,
        "loo_min": min(loo.values()),
        "n_negative_strata": sum(1 for v in per.values() if v["o"] - v["e"] < 0),
    }


def ha2_diagnostics(
    panel: az.Panel, anomaly: az.AnomalyFace, baseline: dict[int, np.ndarray]
) -> dict[str, Any]:
    """W2 可复算诊断：一阶对照 z / sign 一致率 / 基线全局失校（验证窗）。"""
    mask = panel.window("validation")
    y_a: list[int] = []
    y_d: list[int] = []
    p_a: list[float] = []
    p_d: list[float] = []
    st_a: list[str] = []
    st_d: list[str] = []
    all_resid: list[float] = []
    sign_agree = 0
    n_sign = 0
    d_all = panel.d(az._H_DIR)  # noqa: SLF001
    for q, r in enumerate(anomaly.rows):
        if not mask[r]:
            continue
        m = int(panel.match_code[r])
        if m not in baseline:
            continue
        y_h = int(panel.outcome[r] == 0)
        p_h = float(baseline[m][0])
        all_resid.append(y_h - p_h)
        lg = panel.league_names[int(panel.league_idx[r])]
        if anomaly.a[q, az._H_DIR] > 0:  # noqa: SLF001
            y_a.append(y_h)
            p_a.append(p_h)
            st_a.append(lg)
        if d_all[r] > 0:
            y_d.append(y_h)
            p_d.append(p_h)
            st_d.append(lg)
        sa, sd = np.sign(anomaly.a[q, az._H_DIR]), np.sign(d_all[r])
        if sa != 0 and sd != 0:
            n_sign += 1
            sign_agree += int(sa == sd)
    z_a = az.stratified_z(np.array(y_a), np.array(p_a), np.array(st_a))
    z_d = az.stratified_z(np.array(y_d), np.array(p_d), np.array(st_d))
    return {
        "a_layer_strat_z": {k: v for k, v in z_a.items() if k != "per_stratum"},
        "d_control_strat_z": {k: v for k, v in z_d.items() if k != "per_stratum"},
        "sign_agreement_share": sign_agree / n_sign,
        "baseline_global_miscal_pp": float(np.mean(all_resid)) * 100,
        "n_all_residual_rows": len(all_resid),
    }


def ha4_cluster_rows(
    duck_con: duckdb.DuckDBPyConnection,
    db_path: Path,
    panel: az.Panel,
    anomaly: az.AnomalyFace,
    sid_of_match: list[str],
    window: str,
) -> dict[str, Any]:
    """H-A4 聚类共报：per 行 s=1[同向]，δ=s−0.5 按场聚类 CR1 z。

    行收集与 anomaly.ha4_stream 同式（固定书集/LOO 排自身/平局剔/供给剔），
    额外保留 (场, s) 供聚类——同码同面确定性重算。
    """
    mask = panel.window(window)
    rows_by_sid: dict[str, list[tuple[str, int, float, str, int]]] = {}
    for q, r in enumerate(anomaly.rows):
        if not mask[r]:
            continue
        m = int(panel.match_code[r])
        rows_by_sid.setdefault(sid_of_match[m], []).append(
            (
                az.ca.TOP8_BOOK_NAMES[int(panel.book_idx[r])],
                int(panel.pub_ms[r]),
                float(anomaly.a[q, az._H_DIR]),  # noqa: SLF001
                panel.league_names[int(panel.league_idx[r])],
                m,
            )
        )
    close_rows = az.ha4_load_close_rows_by_sid(db_path, rows_by_sid.keys())
    succ: list[int] = []
    cluster: list[int] = []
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
            keep = np.r_[arr_t[1:] != arr_t[:-1], True]
            step_m[book] = (arr_t[keep], arr_p[keep])
        close_m = close_rows.get(sid)
        for book_name, tau, a_h, _lg, m in rows_by_sid.get(sid, []):
            if close_m is None or not close_m or not step_m:
                continue
            drifts_c: list[float] = []
            for c, ph_close in close_m.items():
                if c == book_name:
                    continue
                fn = step_m.get(c)
                if fn is None:
                    continue
                times, phs = fn
                pos = bisect.bisect_right(times, tau) - 1
                if pos < 0:
                    continue
                drifts_c.append(ph_close - float(phs[pos]))
            if len(drifts_c) < az.CONSENSUS_MIN_BOOKS:
                continue
            drift = float(np.mean(drifts_c))
            if drift == 0.0 or a_h == 0.0:
                continue
            succ.append(int(np.sign(drift) == np.sign(a_h)))
            cluster.append(m)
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
        [sorted(rows_by_sid)],
    )
    while True:
        batch = cur.fetchmany(az._EVENT_BATCH)  # noqa: SLF001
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
                continue
            if b not in times_acc:
                times_acc[b] = []
                ph_acc[b] = []
            inv = 1.0 / oh + 1.0 / od + 1.0 / oa
            ph_acc[b].append((1.0 / oh) / inv)
            times_acc[b].append(int(t_ms))
    if cur_sid is not None:
        finalize_sid(cur_sid)
    delta = np.array(succ, dtype=float) - 0.5
    reading = az.clustered_mean_reading(delta, np.array(cluster))
    z_uncl = (float(np.mean(succ)) - 0.5) / math.sqrt(0.25 / len(succ))
    return {
        "n": len(succ),
        "rate": float(np.mean(succ)),
        "z_unclustered": z_uncl,
        "clustered": reading,
    }


def main() -> int:
    db_path = _REPO_ROOT / "data/goalx-research-fm26.db"
    settings = get_settings()
    duck_con = duckdb.connect(str(corpus_duckdb_path(settings.corpus_root)), read_only=True)
    try:
        face = az.load_face(db_path, duck_con)
        panel = face.main
        anomaly = az.build_anomaly(panel)
        baseline = az.match_baseline_consensus(panel)
        ha2_cl = ha2_cluster_rows(panel, anomaly, baseline, "validation")
        ha2_cl_conf = ha2_cluster_rows(panel, anomaly, baseline, "confirmation")
        loo = ha2_league_loo(panel, anomaly, baseline, "validation")
        diag = az.identity_checks(panel, anomaly.a)  # 面重建一致性哨兵
        diagnostics = ha2_diagnostics(panel, anomaly, baseline)
        print("[H-A4] 事件流重收集（同码同面）……", flush=True)
        ha4_cl = ha4_cluster_rows(
            duck_con, db_path, panel, anomaly, face.sid_of_match, "validation"
        )
        # BH 共报族：H-A2 p 换聚类 p，其余=读数原值（共报口径不改判）
        frozen = json.loads(
            (_REPO_ROOT / "docs/plans/feature-mining-20261115/reports/26-e59-anomaly.json")
            .read_text(encoding="utf-8")
        )
        family_rows = [
            {"key": "H-A1", "p": frozen["hypotheses"]["H-A1"]["p_clustered"], "n": frozen["hypotheses"]["H-A1"]["n"]},
            {"key": "H-A2", "p": ha2_cl["p_cl"], "n": ha2_cl["n"]},
            {"key": "H-A3", "p": frozen["hypotheses"]["H-A3"]["two_sample"]["p_two_sided"], "n": frozen["hypotheses"]["H-A3"]["n_events"]},
            {"key": "H-A4", "p": ha4_cl["clustered"]["p_cl"], "n": ha4_cl["n"]},
        ]
        fam = az.family_bh(family_rows)
        payload = {
            "computed_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
            "purpose": "correctness 审查批修（W1/W2/W3）定向补算——主判形态不动，仅共报/诊断列",
            "face_identity_sentinel": diag,
            "ha2_clustered_validation": ha2_cl,
            "ha2_clustered_confirmation": ha2_cl_conf,
            "ha2_league_loo": loo,
            "ha2_diagnostics": diagnostics,
            "ha4_clustered_validation": ha4_cl,
            "family_bh_with_clustered": fam,
        }
        out = _HERE / "clustered_correport.json"
        with out.open("w", encoding="utf-8") as f:
            json.dump(az.jsonify(payload), f, ensure_ascii=False, indent=2)
        print(f"written {out}")
        print(
            json.dumps(
                {
                    "ha2_cl_z": ha2_cl["z"],
                    "ha2_cl_p": ha2_cl["p_cl"],
                    "ha2_cl_mde80_pp": ha2_cl["mde80_pp"],
                    "ha2_adj_clustered": fam["adj_p_filtered"]["H-A2"],
                    "ha2_conf_cl_z": ha2_cl_conf["z"],
                    "ha4_cl_z": ha4_cl["clustered"]["z"],
                    "ha4_z_uncl": ha4_cl["z_unclustered"],
                    "loo_min": loo["loo_min"],
                    "n_neg_strata": loo["n_negative_strata"],
                    "d_control_z": diagnostics["d_control_strat_z"]["z"],
                    "sign_agree": diagnostics["sign_agreement_share"],
                    "global_miscal_pp": diagnostics["baseline_global_miscal_pp"],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    finally:
        duck_con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
