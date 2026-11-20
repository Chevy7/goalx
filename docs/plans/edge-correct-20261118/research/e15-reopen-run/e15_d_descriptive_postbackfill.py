#!/usr/bin/env python3
"""E-15 D 侧描述账刷新（票 14 回补后，人裁 C；纯描述不进门不判读）。

人裁 C（2026-11-20）：票 14 回补（2019-20 partial 行 appended=2,735）后 D 窗
供给 361→530——**只更新描述性注记**（|ΔROT5| 三分位切点 Q33/Q66、σ_d 锚、
MDE₈₀ 族），**不碰 H 窗任何检验**：H=346 已一读消费（prereg §5 两窗一读
不回头），本件对 rows["H"] 只做面数守卫断言（=已落账 346），零估计量、
零检验、零判读词；已落账读数/冻结件（readings/coverage/dev）零回改。

公式逐字复用已入库跑数件 run_e15_reopen.py（file:line 见产物 JSON
meta.formula_sources），种子/聚合口径不变（本件无 bootstrap，无随机性）。

两趟装配（assemble_face 原口径、全只读；CACHE 重定向票 14 复算暖缓存）：

1. **旧态复现**（回补前 XI 面=票 14 预存 pre-backfill 缓存快照
   xi_face_e15_111142433.json）——重算 D 窗描述量并与 e15-dev-frozen.json
   **逐位比对**（fail-loud）：机器证明本件公式保真后，新态数字方可入账。
   臂级 slope MDE₈₀ 的 D 窗旧值当时未落账（readings 只落 H 窗锚），此处
   补算作对照基线（同式描述、非已落账读数）。
2. **新态重算**（现 bronze=回补后 113,337,108 B）——新 D 窗（530 行）三
   描述量+行集 digest；对账门：D 面 530/H 面 346/N 面 2019-20=930
   （=票 14 落账 14-e15-coverage-recheck.json 逐位）。

产物：e15-d-descriptive-postbackfill.json + e15-d-descriptive-postbackfill-raw.txt
（append-only 落账件；dev/read 冻结件与 readings 不覆写）。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_e15_reopen as er  # noqa: E402

TICKET14_CACHE = (
    HERE.parents[4]
    / ".scratch"
    / "edge-correct-20261118"
    / "research"
    / "14-partial-backfill"
    / "_cache"
)
OLD_XI_CACHE = TICKET14_CACHE / "xi_face_e15_111142433.json"  # pre-backfill 快照
BEIJING = timezone(timedelta(hours=8))
OUT_JSON = HERE / "e15-d-descriptive-postbackfill.json"
OUT_RAW = HERE / "e15-d-descriptive-postbackfill-raw.txt"

#: 对账门（票 14 落账 14-e15-coverage-recheck.json 逐位）
EXPECT_D_FACE = 530
EXPECT_H_FACE = 346
EXPECT_N_2019_20 = 930


def load_xi_face_from_snapshot(path: Path) -> dict[str, er.XiRow]:
    """pre-backfill XI 面快照 → sid→XiRow（load_xi_face 缓存命中分支同款构造）。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        sid: er.XiRow(
            sid=sid,
            home=er.XiSide(
                pids=frozenset(r["h"]["pids"]),
                num_by_pid=r["h"]["num"],
                name_by_pid=r["h"]["name"],
            ),
            away=er.XiSide(
                pids=frozenset(r["a"]["pids"]),
                num_by_pid=r["a"]["num"],
                name_by_pid=r["a"]["name"],
            ),
            events=tuple(r["ev"]),
        )
        for sid, r in raw.items()
    }


def d_window_descriptives(dev_rows: list[er.FaceRow]) -> dict[str, Any]:
    """D 窗描述量（stage_dev 公式逐字复用；file:line 见 meta.formula_sources）。"""
    d_r_vals = [r.d_r for r in dev_rows if r.d_r is not None]
    sigma_d = float(np.std(d_r_vals, ddof=1))  # :1452
    dev_h2 = [  # :1453-1462
        r
        for r in dev_rows
        if r.purchasable
        and r.d_r is not None
        and r.sf_h.rot5 is not None
        and r.sf_a.rot5 is not None
        and r.jc_dec is not None
        and r.q_cons is not None
    ]
    absdiff = np.array(  # :1463-1464
        [abs(r.sf_h.rot5 - r.sf_a.rot5) for r in dev_h2], dtype=float
    )
    q33 = float(np.quantile(absdiff, 1 / 3)) if len(absdiff) else None  # :1465
    q66 = float(np.quantile(absdiff, 2 / 3)) if len(absdiff) else None  # :1466
    manifest: dict[str, Any] = {}
    for thr_name, thr in (("Q33", q33), ("Q66", q66)):  # :1468-1478
        if thr is None:
            continue
        amp_n = sum(1 for r in dev_h2 if abs(r.sf_h.rot5 - r.sf_a.rot5) >= thr)
        dir_n = sum(
            1
            for r in dev_h2
            if abs(r.sf_h.rot5 - r.sf_a.rot5) >= thr and r.sf_h.rot5 != r.sf_a.rot5
        )
        manifest[f"{thr_name}|幅度"] = {"threshold": thr, "dev_rows": amp_n}
        manifest[f"{thr_name}|方向"] = {"threshold": thr, "dev_rows": dir_n}
    return {
        "sigma_d_dev": sigma_d,
        "n_dev_d_r": len(d_r_vals),
        "d_r_mean": float(np.mean(d_r_vals)),
        "d_r_quartiles": [float(v) for v in np.quantile(d_r_vals, (0.25, 0.5, 0.75))],
        "h2_cutpoints": {"q33": q33, "q66": q66, "n_dev_h2_rows": len(dev_h2)},
        "m2_manifest": manifest,
    }


def arm_slope_descriptives(dev_rows: list[er.FaceRow]) -> dict[str, Any]:
    """D 窗臂级 slope MDE₈₀=2.8×SE 描述（ols_cluster 同式；t/p 不落账——
    纯描述不进门不判读，防被误读为检验）。"""
    out: dict[str, Any] = {}
    for arm, (ys, xs, _cs) in er.arm_samples(dev_rows).items():
        reg = er._reg(ys, xs, _cs) if ys else {"n": 0}
        out[arm] = {
            k: reg.get(k) for k in ("n", "slope", "se", "slope_mde80")
        }  # :903 slope_mde80=MDE80_K*se
    return out


def validate_against_dev_frozen(recomputed: dict[str, Any], frozen: dict[str, Any]) -> None:
    """旧态复现 vs e15-dev-frozen.json 逐位比对（fail-loud；公式保真机器证明）。"""
    checks = [
        ("sigma_d_dev", recomputed["sigma_d_dev"] == frozen["sigma_d_dev"]),
        ("n_dev_d_r", recomputed["n_dev_d_r"] == frozen["n_dev_d_r"]),
        ("d_r_mean", recomputed["d_r_mean"] == frozen["d_r_mean"]),
        ("d_r_quartiles", recomputed["d_r_quartiles"] == frozen["d_r_quartiles"]),
        ("h2_cutpoints", recomputed["h2_cutpoints"] == frozen["h2_cutpoints"]),
        ("m2_manifest", recomputed["m2_manifest"] == frozen["m2_manifest"]),
    ]
    failed = [name for name, ok in checks if not ok]
    if failed:
        for name in failed:
            print(f"  [mismatch] {name}:\n    recompute={recomputed.get(name)}\n    frozen  ={frozen.get(name)}")
        raise SystemExit(f"旧态复现与 dev 冻结件不一致（{failed}）——拒落账，先查输入漂移")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", default=str(er.CORPUS_DEFAULT))
    parser.add_argument("--bronze-srct", default=str(er.BRONZE_SRCT_DEFAULT))
    parser.add_argument("--bronze-jc", default=str(er.BRONZE_JC_DEFAULT))
    parser.add_argument("--silver-md", default=str(er.SILVER_MD_DEFAULT))
    parser.add_argument("--silver-fu", default=str(er.SILVER_FU_DEFAULT))
    parser.add_argument("--research", default=str(er.RESEARCH_DEFAULT))
    parser.add_argument("--main", default=str(er.MAIN_DEFAULT))
    args = parser.parse_args()

    if not OLD_XI_CACHE.exists():
        raise SystemExit(f"pre-backfill XI 快照缺文件：{OLD_XI_CACHE}")
    er.CACHE = TICKET14_CACHE  # 暖缓存复用（票 14 复算同目录；_cache gitignored）
    lines: list[str] = []

    def say(msg: str) -> None:
        lines.append(msg)
        print(msg)

    say(
        f"=== E-15 D 侧描述账刷新（票 14 回补后，人裁 C）· "
        f"{datetime.now(tz=BEIJING).isoformat(timespec='seconds')} ==="
    )
    say("模式：纯描述不进门不判读；H 窗只做面数守卫（零估计量零检验零判读）")
    digests = er.input_digests(args)
    say(
        "输入：bronze-srct sha256=" + digests["bronze-srct"]["sha256"][:16]
        + "…（回补后） size=" + str(digests["bronze-srct"]["size_bytes"])
    )

    readings = json.loads((HERE / "e15-readings.json").read_text(encoding="utf-8"))
    frozen = json.loads((HERE / "e15-dev-frozen.json").read_text(encoding="utf-8"))
    h_n_recorded = int(readings["thresholds"]["h1_face_d_r"])

    # —— 趟 1：旧态复现（公式保真验证）——
    er._XI = load_xi_face_from_snapshot(OLD_XI_CACHE)
    say(f"[旧态] XI 面=pre-backfill 快照（{len(er._XI)} sid）——assemble_face 原口径")
    rows_old, _ = er.assemble_face(args, digests, say)
    d_old_rows = [r for r in rows_old["D"] if r.guard_ok]
    h_old_rows = [r for r in rows_old["H"] if r.guard_ok]
    old_d_face = sum(1 for r in d_old_rows if r.d_r is not None)
    old_h_face = sum(1 for r in h_old_rows if r.d_r is not None)
    if (old_d_face, old_h_face) != (361, 346):
        raise SystemExit(f"旧态面数 {old_d_face}/{old_h_face} ≠ 361/346——快照与落账面漂移")
    old_desc = d_window_descriptives(d_old_rows)
    validate_against_dev_frozen(old_desc, frozen)
    say(
        f"[旧态] 复现过（逐位）：σ_d={old_desc['sigma_d_dev']:.6f} n={old_desc['n_dev_d_r']}"
        f" Q33={old_desc['h2_cutpoints']['q33']} Q66={old_desc['h2_cutpoints']['q66']}"
        f"（D 窗可购面 n={old_desc['h2_cutpoints']['n_dev_h2_rows']}）"
    )
    old_arms = arm_slope_descriptives(d_old_rows)

    # —— 趟 2：新态重算（回补后现 bronze）——
    er._XI = er.load_xi_face(Path(args.bronze_srct))
    say(f"[新态] XI 面=现 bronze latest-wins（{len(er._XI)} sid）——assemble_face 原口径")
    rows_new, audit_new = er.assemble_face(args, digests, say)
    d_rows = [r for r in rows_new["D"] if r.guard_ok]
    h_rows = [r for r in rows_new["H"] if r.guard_ok]
    d_face = sum(1 for r in d_rows if r.d_r is not None)
    h_face = sum(1 for r in h_rows if r.d_r is not None)
    per_season = audit_new["consumption"]["new_data_N"]["per_season"]
    if d_face != EXPECT_D_FACE:
        raise SystemExit(f"新态 D 面 {d_face} ≠ {EXPECT_D_FACE}（票 14 落账）——对账失败")
    if h_face != EXPECT_H_FACE:
        raise SystemExit(f"新态 H 面 {h_face} ≠ {EXPECT_H_FACE}（票 14 落账）——对账失败")
    if per_season.get("2019-20") != EXPECT_N_2019_20:
        raise SystemExit(f"N 面 2019-20 {per_season.get('2019-20')} ≠ {EXPECT_N_2019_20}")
    say(f"[新态] 对账门过：D 面={d_face} H 面={h_face}（零触碰守卫）N 2019-20={per_season['2019-20']}")

    new_desc = d_window_descriptives(d_rows)
    new_arms = arm_slope_descriptives(d_rows)
    sigma_new = new_desc["sigma_d_dev"]
    mde_mean_domain = er.MDE80_K * sigma_new / math.sqrt(h_n_recorded)  # :1597 同式
    say(
        f"[新态] σ_d={sigma_new:.6f}（n={new_desc['n_dev_d_r']}）；"
        f"Q33={new_desc['h2_cutpoints']['q33']} Q66={new_desc['h2_cutpoints']['q66']}"
        f"（D 窗可购面 n={new_desc['h2_cutpoints']['n_dev_h2_rows']}）"
    )
    say(
        f"[新态] MDE₈₀ 均值域（σ_d 新锚×已落账 H 面 n={h_n_recorded}）="
        f"{mde_mean_domain:.6f}（旧 {readings['mde80_h1']:.6f}）；臂级 2.8×SE（D 窗描述）="
        + " ".join(
            f"{k}={v['slope_mde80']:.6f}" if v["slope_mde80"] is not None else f"{k}=n/A"
            for k, v in new_arms.items()
        )
    )

    d_new_sids = {r.sid for r in d_rows if r.d_r is not None}
    d_old_sids = {r.sid for r in d_old_rows if r.d_r is not None}
    added = d_new_sids - d_old_sids
    dropped = d_old_sids - d_new_sids
    dev_h2_new_sids = {
        r.sid
        for r in d_rows
        if r.purchasable
        and r.d_r is not None
        and r.sf_h.rot5 is not None
        and r.sf_a.rot5 is not None
        and r.jc_dec is not None
        and r.q_cons is not None
    }
    say(
        f"[行集] D 面增量 +{len(added)}/-{len(dropped)}（新增 digest 钉死）；"
        f"dev_h2 新 n={len(dev_h2_new_sids)}"
    )

    out = {
        "meta": {
            "ticket": "edge-correct-20261118 票 14 尾项人裁 C——E-15 D 侧描述账刷新（回补后）",
            "ruling": "人裁 C（2026-11-20）：只更新描述性注记（切点/σ_d/MDE₈₀），不碰 H 窗任何检验"
            "——H=346 已一读消费（prereg §5 两窗一读不回头），零重读零估计量零判读词；"
            "已落账 readings/coverage/dev 冻结件零回改；补读按人裁 C 关闭"
            "（留门=前向探针层 2/非英伦扩面/L-30 三条重开路径）",
            "computed_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
            "script": "e15_d_descriptive_postbackfill.py（本件；两趟 assemble_face 全只读）",
            "input_digests": digests,
            "cache_note": "CACHE 重定向 .scratch/edge-correct-20261118/research/14-partial-backfill/_cache"
            "（票 14 复算暖缓存：xi_face 双态/cons_bounds 双 N 集/jc_had_series；"
            "pre-backfill XI 快照=xi_face_e15_111142433.json）",
            "formula_sources": {
                "sigma_d": "run_e15_reopen.py:1446-1452（dev_rows=guard_ok；d_r 非缺失；np.std ddof=1）",
                "cutpoints": "run_e15_reopen.py:1453-1466（dev_h2 过滤+|ΔROT5|+np.quantile(absdiff,1/3|2/3)）",
                "m2_manifest": "run_e15_reopen.py:1468-1478（阈值行计数 幅度/方向）",
                "d_r_quartiles": "run_e15_reopen.py:1485",
                "mde80_mean_domain": "run_e15_reopen.py:1596-1597（MDE80_K·σ_d/√n；本件 n=已落账读数"
                " thresholds.h1_face_d_r=346，纯算术不触碰 H 数据）",
                "mde80_arm_slope": "run_e15_reopen.py:903（slope_mde80=MDE80_K·se；ols_cluster 场聚类"
                "三明治 :865-904、校正因子 :892）——本件对 D 窗行同式描述",
                "MDE80_K": "run_e15_reopen.py:184-185（=2.8，z_.975+z_.80）",
                "rowset_digest": "run_e15_reopen.py:295-297（sorted sid 换行 join sha256）",
                "reconciliation_gates": "对账门=D 530/H 346/N 2019-20=930（票 14 落账"
                " 14-e15-coverage-recheck.json 逐位）+旧态复现 vs e15-dev-frozen.json 逐位",
            },
            "h_zero_touch": {
                "declaration": "H 窗零触碰：本件未对 rows['H'] 运行任何估计量/检验/判读；"
                "唯一 H 相关操作=面数守卫断言（=已落账 346）与 MDE 均值域的 n 取自已落账读数整数",
                "h_face_guard": {"asserted": h_face, "recorded": h_n_recorded, "equal": h_face == h_n_recorded},
            },
        },
        "old_recorded": {
            "source": "e15-dev-frozen.json + e15-readings.json（原样誊抄，零回改）",
            **{k: frozen[k] for k in (
                "sigma_d_dev", "n_dev_d_r", "d_r_mean", "d_r_quartiles",
                "h2_cutpoints", "m2_manifest",
            )},
            "mde80_mean_domain_h_anchored": readings["mde80_h1"],
            "mde80_arm_slope_h_anchored": {
                arm: d.get("slope_mde80") for arm, d in readings["h1"].items()
            },
            "note": "σ_d/切点/manifest=D 窗落账（dev 冻结）；MDE₈₀ 两式=H 窗读数锚"
            "（2.8×0.0493/√346 与 H 窗臂级 2.8×SE_H）——H 零重读故维持原值不改",
        },
        "old_state_recompute": {
            "purpose": "回补前态复现（XI 面=pre-backfill 快照）——与 dev 冻结件逐位一致="
            "本件公式保真的机器证明；臂级 D 窗旧值当时未落账，此处补算作对照基线",
            "validation": "validate_against_dev_frozen 全过（sigma_d/n/mean/quartiles/cutpoints/"
            "manifest 逐位相等）；D 面 361/H 面 346 复现",
            **old_desc,
            "arm_slope_d_window_descriptive": old_arms,
        },
        "new_postbackfill": {
            "supply_counts": {
                "D_n_face": len(d_rows),
                "D_h1_face_d_r": d_face,
                "H_n_face_unchanged": h_face,
                "N_per_season": per_season,
                "note": "只计数不进门（供给门槛语义见票 14 落账）",
            },
            **new_desc,
            "mde80": {
                "mean_domain_with_recorded_h_n": mde_mean_domain,
                "arm_slope_d_window_descriptive": new_arms,
                "note": "均值域=2.8·σ_d(新锚)/√346（n 取已落账读数，H 数据零触碰）；"
                "臂级=D 窗行 2.8×SE 描述性同式（t/p 不落账防误读为检验）；"
                "H 锚臂级旧值（0.0045/0.032/0.0397）属 H 窗读数——零重读维持不改",
            },
            "rowset_digests": {
                "d_h1_face_sids": {
                    "n": len(d_new_sids), "digest": er.sid_set_digest(d_new_sids),
                },
                "d_dev_h2_sids": {
                    "n": len(dev_h2_new_sids), "digest": er.sid_set_digest(dev_h2_new_sids),
                },
                "old_d_h1_face_sids": {
                    "n": len(d_old_sids), "digest": er.sid_set_digest(d_old_sids),
                },
                "delta_vs_old": {
                    "added": len(added), "dropped": len(dropped),
                    "added_digest": er.sid_set_digest(added),
                },
            },
        },
    }
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    say(f"诊断件 → {OUT_JSON}")
    OUT_RAW.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say(f"raw 输出 → {OUT_RAW}")


if __name__ == "__main__":
    main()
