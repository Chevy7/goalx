#!/usr/bin/env python3
"""票 33 · E-56 载体判定·三臂静态对照（prereg-30 冻结，2026-11-15）。

规格=冻结 prereg ``research/33-e56-carrier-prereg.md``（唯一规格来源；
E-56 更正注 F1「毕业票 intake 第一门」的注册化执行）。纯函数件=同目录
``e56_carrier_lib.py``（实现层约定六条备案于彼头，此处不重复）；执行
先例=E-56 回放（票 23 ``run_e56_replay.py``，本脚本经 importlib 复用其
面构造/管线函数——s3_hhad 面/基线/目标/τ 机制全部同源，只换 z2 块）：

1. **三臂**（同 s3_hhad 面、同基线=源T AH 收盘中位线锚覆盖概率 q_side、
   同目标=JC 整数线二值（push 剔除留痕 5,586）、force τ=0.05 两步）：
   (i) z2=JC 静态收盘覆盖概率 q_h/(q_h+q_a)；(ii) z2=JC 静态让球线
   last_line（描述臂不进门）；(iii) z2=静态(i)+原序列块联合。
2. **主判=(iii) 对 (i) 的逐场 log-loss 残差配对单检 DM 单侧 0.05**；
   m=3 报告不进门（判定臂=预注册单对照族，prereg 字面）；判决词两向照
   prereg 逐字（fork=lib.verdict，三分含未触发如实上报）。
3. **fail-loud 门（读数前，全过才读）**：门①桥金值 15 项（研究库只读
   重算，票 23 同款）；门②票 05 面金值（book_close_alignment 8,470,926
   行/invalid 64）；门③面重建 digest 三金值（s1_ah 63933137/s2_hhad
   e7883a5a/s3_hhad 核心 465fa0e7——面重建非复制票 23 制品）+Σπ≡1
   （s2_hhad 三向）+AH TV 0.125 网格自洽（s1_ha 审计计数）+载体恒等/
   相关性门（lib.assert_carrier_gates：二值归一/整数线/1:1 联接/
   corr>0×2）；门④复制门（原序列块 force-τ 复制臂聚合读数逐位复现票 23
   tracked 金值 n=14,308/Δ=+0.002946…/DM=+5.098…）；对齐门（四臂 step1
   逐场 LL 逐位相等）。
4. **一读不回头**：--stage replay 输出已存在即拒跑（无逃生门）；faces
   幂等可重建（供给面非读数面）。读数 JSON=判决唯一来源；逐场 d/LL
   parquet 随行（#35 轨迹持久化同款）。
5. **研究库路径**：票 06/05 桥物化件随票 23 worktree（后续票先例=e63_lib
   BRIDGE_DB 直读）；$GOALX_RESEARCH_DB 可覆盖，门①金值为准。
6. **F4 前缀键改制**：force τ 下两步 τ 由构造可证同 0.05，readings 以
   step1:/step2: 前缀键落账（不复用 23 脚本截断键字典）。
7. **F1 朝向修正重跑（2026-11-15 correctness 终审）**：osq.devig2_hk 原
   w/(1+w)=补集侧（输方侧）——s1_ah/s1_ou 面 q_side 整体反转，corr(q_side,
   outcome)=−0.055 即其真阳性信号（首跑误判真属性拆门，终审更正）。修复
   （1/(1+w)，E-53/E-62/E-63 同式）后：s1_ah/s3_hhad digest 换新钉值
   （s2_hhad JC 侧不经该函数不变）、GOLDEN_LEG_FIXED=修正后复制臂读数
   回填、corr 双门恢复、v1 读数 JSON 归档 33-e56-carrier-readings-v1
   -superseded.json（一读不回头的修面重跑先例=E-58：最小修面=一处朝向
   修正，确定性重跑落账，零规格自由度变更）。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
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

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))

from e56_carrier_lib import (  # noqa: E402
    ALPHA,
    ARM_I_Z2,
    ARM_II_Z2,
    ARM_III_Z2,
    GOLDEN_DIGESTS,
    GOLDEN_FACE_ROWS,
    Z1_BLOCK,
    Z2_ORIG,
    assert_carrier_gates,
    assert_step1_alignment,
    build_carrier_face,
    replication_gate,
    residual_reading,
    verdict,
)
import e56_carrier_lib as ecl  # noqa: E402


def _load_e56_replay():
    """importlib 载入票 23 执行脚本（面构造/管线复用单一来源）。"""
    path = HERE.parent / "23-e56-replay" / "run_e56_replay.py"
    spec = importlib.util.spec_from_file_location("run_e56_replay", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


e56 = _load_e56_replay()

BEIJING = timezone(timedelta(hours=8))
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BOARD = REPO / ".scratch" / "feature-mining-20261115"
REPORTS = BOARD / "reports"
ARTIFACTS = REPORTS / "33-artifacts"
READINGS_JSON = REPORTS / "33-e56-carrier-readings.json"
FACES_AUDIT = REPORTS / "33-faces-audit.json"
RESEARCH_DB = Path(
    os.environ.get("GOALX_RESEARCH_DB")
    or "/Users/chevy/Desktop/code/goalx-wt-fm23/data/goalx-research.db"
)


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def write_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    if not rows:
        raise RuntimeError(f"空面拒写 parquet：{path}")
    cols = list(rows[0])
    table = pa.table({c: pa.array([r.get(c) for r in rows]) for c in cols})
    pq.write_table(table, path)


def read_parquet(path: Path) -> list[dict[str, Any]]:
    return pq.read_table(path).to_pylist()


# --------------------------------------------------------------- 面重建（门③对象）


def _build_hhad_leg(
    s1_ah_rows: list[dict[str, Any]],
    s2_hhad_rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """s3_hhad 腿构造（票 23 build_leg_faces hhad 段逐字拷贝，行集/列不变）。"""
    ah_by_sid = {r["sid"]: r for r in s1_ah_rows}
    rows: list[dict[str, Any]] = []
    push_jc = 0
    for s2 in s2_hhad_rows:
        s1 = ah_by_sid.get(s2["sid"])
        if s1 is None:
            continue
        if s2["outcome"] == 1:  # 调整后=0（整数线）⟺ push
            push_jc += 1
            continue
        row = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"], "kickoff_ms": s1["kickoff_ms"],
            "outcome": 1 if s2["outcome"] == 0 else 0,
            "q_side": s1["q_side"],
        }
        for f in (
            "l_slope_1", "l_slope_2", "l_slope_3", "l_tv_1", "l_tv_2", "l_tv_3",
            "l_turn_1", "l_turn_2", "l_turn_3", "dens_centroid", "dens_iqr",
        ):
            row[f"z1_{f}"] = s1[f]
        for f in ("line_migrations", "dw_h", "dw_a"):
            row[f"z2_{f}"] = s2[f]
        rows.append(row)
    return rows, push_jc


def stage_faces(duck: duckdb.DuckDBPyConnection) -> None:
    """重建三面（s1_ah/s2_hhad/s3_hhad 载体面）+digest 金值门（幂等）。"""
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    fixtures = e56.load_fixtures(duck)
    bridge = e56.load_bridge(RESEARCH_DB, fixtures)
    s1_ah_rows, s1_audit = e56.build_face_ah_ou(duck, "ah")
    s2_rows, s2_audit = e56.build_face_jc(duck, "hhad", fixtures, bridge)
    leg_rows, push_jc = _build_hhad_leg(s1_ah_rows, s2_rows)
    carrier = build_carrier_face(leg_rows, s2_rows)
    digests = {
        "s1_ah": e56.sha_rows(s1_ah_rows),
        "s2_hhad": e56.sha_rows(s2_rows),
        "s3_hhad_core": e56.sha_rows(
            [{c: r.get(c) for c in ecl.S3_CORE_COLS} for r in carrier]
        ),
        "s3_hhad_carrier": e56.sha_rows(carrier),
    }
    checks = {
        "s1_ah": (digests["s1_ah"], GOLDEN_DIGESTS["s1_ah"], len(s1_ah_rows), GOLDEN_FACE_ROWS["s1_ah"]),
        "s2_hhad": (digests["s2_hhad"], GOLDEN_DIGESTS["s2_hhad"], len(s2_rows), GOLDEN_FACE_ROWS["s2_hhad"]),
        "s3_hhad": (digests["s3_hhad_core"], GOLDEN_DIGESTS["s3_hhad"], len(leg_rows), GOLDEN_FACE_ROWS["s3_hhad"]),
    }
    for name, (obs, gold, rows_n, gold_n) in checks.items():
        if obs != gold or rows_n != gold_n:
            raise RuntimeError(
                f"门③面重建金值不复现：{name} obs_digest={obs} gold={gold} "
                f"rows={rows_n}≠{gold_n}（F1 朝向修正后 digest 应换新钉值——"
                f"lib.GOLDEN_DIGESTS 回填 obs 后重跑）"
            )
        sayln(f"[gate③] {name} digest {obs} / {rows_n} 行 ✓")
    if push_jc != 5_586:
        raise RuntimeError(f"门③ JC 线 push 剔除数漂移：{push_jc}≠5,586")
    write_parquet(s1_ah_rows, ARTIFACTS / "s1_ah.parquet")
    write_parquet(s2_rows, ARTIFACTS / "s2_hhad.parquet")
    write_parquet(carrier, ARTIFACTS / "s3_hhad_carrier.parquet")
    FACES_AUDIT.write_text(
        json.dumps(
            {
                "built_at": now_iso(),
                "digests": digests,
                "row_counts": {"s1_ah": len(s1_ah_rows), "s2_hhad": len(s2_rows), "s3_hhad": len(leg_rows)},
                "audits": {"s1_ah": s1_audit, "s2_hhad": s2_audit, "s3_hhad": {"rows": len(leg_rows), "jc_line_push": push_jc}},
                "research_db": str(RESEARCH_DB),
            },
            ensure_ascii=False, indent=2, default=str,
        ),
        encoding="utf-8",
    )
    sayln(f"[faces] 载体面 {len(carrier)} 行（digest {digests['s3_hhad_carrier']}）→ {ARTIFACTS}（{time.time() - t0:.0f}s）")


# --------------------------------------------------------------- fail-loud 门①②③


def gate_bridge_bookclose() -> dict[str, Any]:
    """门①桥 15 金值+门②票 05 面两金值（研究库只读重算，票 23 同款）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity").fetchone()[0])
        linked = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE status='linked'").fetchone()[0])
        ambiguous = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE status='ambiguous'").fetchone()[0])
        mismatch = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity WHERE score_check='mismatch'").fetchone()[0])
        tiers = dict(conn.execute(
            "SELECT tier, COUNT(*) FROM jc_srct_identity WHERE status='linked' GROUP BY tier"
        ).fetchall())
        causes = dict(conn.execute(
            "SELECT cause, COUNT(*) FROM jc_srct_identity WHERE status='miss' AND cause IS NOT NULL GROUP BY cause"
        ).fetchall())
        rows_bc = int(conn.execute("SELECT COUNT(*) FROM book_close_alignment").fetchone()[0])
        invalid_bc = int(conn.execute(
            "SELECT COUNT(*) FROM book_close_alignment WHERE odds_home <= 1.0 OR odds_draw <= 1.0 OR odds_away <= 1.0"
        ).fetchone()[0])
    finally:
        conn.close()
    obs = {
        "total": total, "linked": linked, "ambiguous": ambiguous,
        "miss": total - linked - ambiguous, "mismatch": mismatch,
        "aligned_rate": round(linked / total, 4) if total else 0.0,
        "tier1_share": round(tiers.get("tier1", 0) / linked, 4) if linked else 0.0,
        **{t: tiers.get(t, 0) for t in ("tier1", "tier2", "tier3", "tier4")},
        **{c: causes.get(c, 0) for c in ("league_absent", "league_day_empty", "name_unresolved")},
    }
    for key, gold in e56.BRIDGE_GOLDEN.items():
        if obs.get(key) != gold:
            raise RuntimeError(f"门①桥金值不复现：{key} obs={obs.get(key)} gold={gold}")
    sayln(f"[gate①] 桥金值 15 项逐位复现 ✓（{obs['linked']}/{obs['total']}={obs['aligned_rate']}）")
    if rows_bc != int(e56.BOOKCLOSE_GOLDEN["rows"]) or invalid_bc != int(e56.BOOKCLOSE_GOLDEN["invalid_odds_rows"]):
        raise RuntimeError(f"门②票 05 面金值不复现：rows={rows_bc} invalid={invalid_bc}")
    sayln(f"[gate②] 票 05 面 {rows_bc:,} 行/invalid {invalid_bc} ✓（min_cell 0.9874 随票 23 重建日志在案）")
    return {"bridge": obs, "bookclose": {"rows": rows_bc, "invalid_odds_rows": invalid_bc}}


def gate_faces_and_identities() -> dict[str, Any]:
    """门③：制品 digest 复核（parquet 往返）+Σπ≡1+TV 网格+载体恒等/相关性门。"""
    audit = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    s1_rows = read_parquet(ARTIFACTS / "s1_ah.parquet")
    s2_rows = read_parquet(ARTIFACTS / "s2_hhad.parquet")
    carrier = read_parquet(ARTIFACTS / "s3_hhad_carrier.parquet")
    recomputed = {
        "s1_ah": e56.sha_rows(s1_rows),
        "s2_hhad": e56.sha_rows(s2_rows),
        "s3_hhad_core": e56.sha_rows([{c: r.get(c) for c in ecl.S3_CORE_COLS} for r in carrier]),
    }
    for name in ("s1_ah", "s2_hhad"):
        if recomputed[name] != audit["digests"][name] or recomputed[name] != GOLDEN_DIGESTS[name]:
            raise RuntimeError(f"门③制品 digest 往返不复现：{name}={recomputed[name]}")
    if recomputed["s3_hhad_core"] != GOLDEN_DIGESTS["s3_hhad"]:
        raise RuntimeError(f"门③制品 digest 往返不复现：s3_hhad={recomputed['s3_hhad_core']}")
    sayln("[gate③] 三面 digest parquet 往返复核 ✓（金值同 faces 阶段）")
    # Σπ≡1（s2_hhad 三向）+TV 0.125 网格（s1_ah 审计计数，票 23 门③同款口径）
    violations = sum(
        1 for r in s2_rows
        if abs(math.fsum((float(r["q_h"]), float(r["q_d"]), float(r["q_a"]))) - 1.0) > 1e-9
    )
    if violations:
        raise RuntimeError(f"门③ Σπ≡1 违例 {violations}/{len(s2_rows)}（s2_hhad）")
    sayln(f"[gate③] Σπ≡1 零违例（{len(s2_rows)} 行 s2_hhad 三向 ✓）")
    tv_v = int(audit["audits"]["s1_ah"]["tv_identity_violations"])
    if tv_v / max(len(s1_rows), 1) > 0.005:
        raise RuntimeError(f"门③ TV 0.125 网格违例率 {tv_v}/{len(s1_rows)} >0.5%")
    sayln(f"[gate③] s1_ah TV/0.125 网格违例 {tv_v}/{len(s1_rows)}（≤0.5% ✓）")
    gates = assert_carrier_gates(carrier)
    sayln(
        f"[gate③] 载体恒等门 ✓；相关性门 corr(p_static,y)={gates['corr_p_static_outcome']:.4f} "
        f"corr(q_side,y)={gates['corr_q_side_outcome']:.4f}（>0 ✓）"
    )
    return {"digests": recomputed, "carrier_gates": gates}


# --------------------------------------------------------------- replay 阶段


def _run_arm(name: str, rows: list[dict[str, Any]], z2: tuple[str, ...]) -> dict[str, Any]:
    """单臂管线（两步 force τ=0.05；step1=基线+z1，step2=+z2′）。"""
    run = e56.run_steps(
        rows, ("q_side",), [Z1_BLOCK, Z1_BLOCK + z2], True,
        force_tau=ecl.FORCE_TAU,
    )
    prev, new = run["lls"][1], run["lls"][2]
    seasons = [str(r["season"]) for r in run["rows"]]
    rd = e56.reading_dict(prev, new, run["k"], seasons, run["probs"][1], run["probs"][2], run["y"])
    rd["n_face"] = len(rows)
    rd["warmup_n"] = run["warmup_n"]
    rd["tau"] = {"step1": ecl.FORCE_TAU, "step2": ecl.FORCE_TAU, "mode": "force"}
    # 逐场 d/LL 落盘（#35 同款；judgment 读数可复算）
    out = [
        {
            "sid": r["sid"], "tier": r.get("tier"), "season": r["season"],
            "kickoff_ms": int(r["kickoff_ms"]),
            "ll_prev": None if np.isnan(a) else float(a),
            "ll_new": None if np.isnan(b) else float(b),
            "d": None if (np.isnan(a) or np.isnan(b)) else float(a - b),
        }
        for r, a, b in zip(run["rows"], prev, new, strict=True)
    ]
    write_parquet(out, ARTIFACTS / f"readout_{name}.parquet")
    return {"reading": rd, "run": run}


def stage_replay() -> None:
    """读数（一读不回头：输出已存在即拒跑）。"""
    if READINGS_JSON.exists():
        raise SystemExit(f"一读不回头：{READINGS_JSON} 已存在，拒跑")
    gates_obs = {"built_at": now_iso(), "gates": {}}
    gates_obs["gates"].update(gate_bridge_bookclose())
    gates_obs["gates"].update(gate_faces_and_identities())
    carrier = read_parquet(ARTIFACTS / "s3_hhad_carrier.parquet")
    rows = e56._tier_filter(carrier, include_tier3=False)
    sayln(f"[replay] 主判面 tier1/2/4 {len(rows)} 行（全量 {len(carrier)}）")
    runs: dict[str, dict[str, Any]] = {}
    specs = {
        "replication": Z2_ORIG,  # 门④复制臂（非判读臂）
        "arm_i": ARM_I_Z2,
        "arm_ii": ARM_II_Z2,
        "arm_iii": ARM_III_Z2,
    }
    for name, z2 in specs.items():
        sayln(f"== 臂 {name}（z2={'+'.join(z2)}）==")
        t0 = time.time()
        runs[name] = _run_arm(name, rows, z2)
        rd = runs[name]["reading"]
        sayln(
            f"  n={rd['n']} Δ={rd['primary']['mean']:+.9f} t={rd['primary']['t']:.3f} "
            f"p_t={rd['primary']['p_t']:.4g} DM={rd['primary']['dm']:.3f} "
            f"p_dm={rd['primary']['p_dm']:.4g}（{time.time() - t0:.0f}s）"
        )
    assert_step1_alignment({name: runs[name]["run"] for name in runs})
    sayln("[gate-对齐] 四臂 step1 逐场 LL 逐位相等 ✓")
    replication_gate(runs["replication"]["reading"]["primary"], runs["replication"]["reading"]["n"])
    sayln("[gate④] 复制臂逐位复现票 23 金值（n/Δ/SE/t/p_t/DM/p_dm）✓")
    # 主判：残差 (iii) vs (i)
    res = residual_reading(
        np.asarray(runs["arm_i"]["run"]["lls"][2], dtype=float),
        np.asarray(runs["arm_iii"]["run"]["lls"][2], dtype=float),
    )
    # 残差 RPS 共报（二值两列折）
    p_i = runs["arm_i"]["run"]["probs"][2]
    p_iii = runs["arm_iii"]["run"]["probs"][2]
    mask = ~np.isnan(p_i[:, 0]) & ~np.isnan(p_iii[:, 0])
    pp = np.stack([1.0 - p_i[mask, 0], p_i[mask, 0]], axis=1)
    pn = np.stack([1.0 - p_iii[mask, 0], p_iii[mask, 0]], axis=1)
    y = runs["arm_i"]["run"]["y"][mask]
    rps_d = e56.osq.rps_vec_multiclass(pp, y) - e56.osq.rps_vec_multiclass(pn, y)
    rps_res = e56.osq.paired_reading(rps_d, np.zeros_like(rps_d))
    v = verdict(res.p_dm, runs["arm_i"]["reading"]["primary"]["mean"])
    results: dict[str, Any] = {
        **gates_obs,
        "goldens": {
            "leg_v1_ticket23": dict(ecl.GOLDEN_LEG),
            "leg_v1_note": "票 23 tracked JSON 字面读入（F3；v1=devig2_hk 反转管线读数，已废止判读用）",
            "leg_fixed": dict(ecl.GOLDEN_LEG_FIXED),
            "digests_v1_prefix": dict(ecl.GOLDEN_DIGESTS_V1),
        },
        "face": {
            "n_all_tiers": len(carrier), "n_main": len(rows),
            "tier_filter": "tier1/2/4", "jc_line_push_excluded": 5_586,
        },
        "arms": {
            name: dict(runs[name]["reading"])
            for name in ("replication", "arm_i", "arm_ii", "arm_iii")
        },
        "main": {
            "comparison": "arm_iii_vs_arm_i_residual",
            "n": res.n, "mean": res.mean, "se": res.se, "t": res.t_stat,
            "p_t": res.p_t, "dm": res.dm, "p_dm": res.p_dm, "mde80": res.mde80,
            "sigma_d": float(np.std(
                np.asarray(runs["arm_i"]["run"]["lls"][2], dtype=float)[mask]
                - np.asarray(runs["arm_iii"]["run"]["lls"][2], dtype=float)[mask],
                ddof=1,
            )),
            "rps": {"n": rps_res.n, "mean": rps_res.mean, "se": rps_res.se},
        },
        "verdict": v,
        "multiplicity": {
            "m": 3, "bh": "不进门（判定臂=预注册单对照族；主判=残差 DM 单侧 0.05）",
            "alpha_one_sided": ALPHA,
        },
        "readouts": "readout_{arm}.parquet（33-artifacts；#35 逐场 d/LL）",
    }
    READINGS_JSON.write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[replay] 读数落账 {READINGS_JSON}")
    sayln(
        f"[replay] 主判 DM={res.dm:+.3f} p_dm={res.p_dm:.4g}；"
        f"Δ_(i)={runs['arm_i']['reading']['primary']['mean']:+.9f} "
        f"（吃掉金值 Δ 的 {v['eat_fraction']:.1%}）⇒ {v['branch']}：{v['verdict']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("faces", "replay"), required=True)
    args = parser.parse_args()
    sayln(f"=== 票 33 E-56 载体判定 · stage={args.stage} · {now_iso()} ===")
    sayln(f"[env] research_db={RESEARCH_DB}")
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        if args.stage == "faces":
            stage_faces(duck)
        else:
            stage_replay()
    finally:
        duck.close()


if __name__ == "__main__":
    main()
