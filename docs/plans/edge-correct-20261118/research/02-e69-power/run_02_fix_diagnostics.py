#!/usr/bin/env python3
"""票 02 · correctness 批修诊断（edge-correct 板，2026-11-18）。

correctness-review（同模型 fresh subagent）1 warning+4 info 全系产码链与报告
口径层：三件读数统计量经审查者独立复算逐位成立。本脚本把批修引用的四组
审查者数字在本仓库工件上**纯计算复算**（零模拟、零结算逻辑改动、零读数
重跑），随审查结论与修法落一个新 append-only 诊断账：

- **F1 产码身份链（warning）**：02-reread/02-power.json 记
  script_sha256_16=51ed1b14…（中间版，未提交不可复原）、02-attribution.json
  =79f48c23…（=提交树 241f107e）——审查者对三件读数独立重推逐位复现背书；
  机器账不回改（一读不回头）。防复发=run_02 stage_report 渲染前三账 hash
  一致性断言。本账只落 provenance，不复算读数。
- **F2 O→B' 分解（info）**：O 旧窗 18,679 行与 B' 修复面∩旧键集 17,508 行
  行集差 1,171 行——「价格视界效应」标签不完整。分解（先剔 O-only 行再换
  价格视界）：纯价格效应 −0.010pp+行集效应 +0.025pp（净 +0.015pp，均不物
  质；共同行结算零翻转）⇒ 标签改「价格+行存效应（分解不物质）」。
- **F3 跨角色同场（info）**：147 场既作主腿（sid）又作配腿（pair mid）——
  437 票以其为配腿+147 票以其为主腿。§9 冻结「主/配两角色均匀流相互独立
  （不引入跨市场 copula）」忠实实现；「每场一赛果」绰号只覆盖同角色内共享，
  不覆盖跨角色（同场两角色独立抽取）。
- **F4 MC 误差（info）**：支(i) 10.8%（54/500）的二项 1σ=±1.39pp
  ⇒ 95%≈[8.1%, 13.5%]。
- **F5 漂移尾部（info）**：kickoff 价漂移 mean +0.65%（02-attribution.json
  在账未引）/p10-p90 [−3.49%, +5.26%]/零漂移点质量 55%。

输出=reports/02-correctness-fix-diagnostics.json（新账，不碰既有三账；
存在即拒跑=一读不回头）。对账断言：四组数字须逐位落在审查结论上，否则
fail-loud（防诊断账与审查结论口径漂移）。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 研究票：docs/ 下脚本不入产品 lint（pyproject ruff exclude=docs）
import duckdb
import numpy as np
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))
MAIN_REPO = Path(
    os.environ.get("GOALX_MAIN_REPO")
    or Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
            cwd=str(REPO),
        ).stdout.strip()
    ).resolve().parent
)
BOARD_SCRATCH = MAIN_REPO / ".scratch" / "edge-correct-20261118"
OLD_BOARD = MAIN_REPO / ".scratch" / "edge-iterate-20261116"
OLD_WINDOW = OLD_BOARD / "reports" / "10-artifacts" / "window.parquet"
ARTIFACTS = BOARD_SCRATCH / "reports" / "01-artifacts"
REPORTS = REPO / "docs" / "plans" / "edge-correct-20261118" / "reports"
DIAG_JSON = REPORTS / "02-correctness-fix-diagnostics.json"
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"

BEIJING = timezone(timedelta(hours=8))
_HAD_CELLS = ("h", "d", "a")


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def read_parquet(path: Path) -> list[dict[str, Any]]:
    return pq.read_table(path).to_pylist()


def _load_script(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> None:
    if DIAG_JSON.exists():
        raise SystemExit(f"一读不回头：{DIAG_JSON} 已存在，拒跑")
    t0 = time.time()
    run10 = _load_script(
        REPO / "docs" / "plans" / "edge-iterate-20261116" / "research"
        / "10-real-sp-replay" / "run_10_real_sp_replay.py",
        "run10_diag02",
    )
    e56 = _load_script(
        REPO / "docs" / "plans" / "feature-mining-20261115" / "research"
        / "23-e56-replay" / "run_e56_replay.py",
        "e56_diag02",
    )

    # ---- F1 provenance：三账 hash 现状（只记录，不复算读数）
    rr = json.loads((REPORTS / "02-reread.json").read_text(encoding="utf-8"))
    pw = json.loads((REPORTS / "02-power.json").read_text(encoding="utf-8"))
    at = json.loads((REPORTS / "02-attribution.json").read_text(encoding="utf-8"))
    f1 = {
        "reread_script_sha256_16": rr["script_sha256_16"],
        "power_script_sha256_16": pw["script_sha256_16"],
        "attribution_script_sha256_16": at["script_sha256_16"],
        "committed_tree_sha256_16_at_241f107e": "79f48c2385a6ae18",
        "note": (
            "reread/power=51ed1b14…（中间版，未提交不可复原，存在于 power→"
            "attribute 两 stage 之间）；attribution=79f48c23…（=提交树）。审查者"
            "独立重推三件读数逐位复现背书；机器账不回改（一读不回头）。防复发="
            "run_02_e69_power.py stage_report 渲染前三账 hash 一致性断言"
        ),
    }

    # ---- F2：O→B' 补贴分解（同窗同结算同式，纯重装配）
    window = read_parquet(OLD_WINDOW)
    s2_rows = read_parquet(ARTIFACTS / "s2_hhad_asof.parquet")
    p_hat = read_parquet(ARTIFACTS / "p_hat_asof.parquet")
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fixtures = e56.load_fixtures(duck)
    finally:
        duck.close()

    def _margin(fx: Any, line: float) -> int:
        return int(fx.home_goals) - int(fx.away_goals) + int(line)

    o_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for r in window:
        fx = fixtures[str(r["sid"])]
        o_by_key[(str(r["sid"]), str(r["mid"]))] = {
            "qd": float(r["q_d"]),
            "draw": _margin(fx, float(r["line"])) == 0,
        }
    s2_by_mid = {str(r["jc_match_id"]): r for r in s2_rows}
    b_rows: list[dict[str, Any]] = []
    for r in p_hat:
        key = (str(r["sid"]), str(r["jc_match_id"]))
        if key not in o_by_key:
            continue
        s2 = s2_by_mid[str(r["jc_match_id"])]
        fx = fixtures[str(r["sid"])]
        b_rows.append({
            "key": key,
            "qd": float(s2["q_d"]),
            "draw": _margin(fx, float(s2["last_line"])) == 0,
        })

    def _subsidy_pp(rows: list[dict[str, Any]]) -> float:
        n = len(rows)
        return (sum(x["qd"] for x in rows) - sum(1 for x in rows if x["draw"])) / n * 100

    s_o = _subsidy_pp(list(o_by_key.values()))
    s_b = _subsidy_pp(b_rows)
    common_old = [dict(o_by_key[x["key"]], key=x["key"]) for x in b_rows]
    s_common_old = _subsidy_pp(common_old)
    price_effect = s_b - s_common_old  # 共同行（=B' 键集）换价格视界（旧钟→t_stop）
    rowset_effect = s_common_old - s_o  # 剔 1,171 条 O-only 行（旧价下）
    settle_flips = sum(
        1 for x in b_rows if x["draw"] != o_by_key[x["key"]]["draw"]
    )
    f2 = {
        "S_O_pp": round(s_o, 4),
        "S_B_prime_pp": round(s_b, 4),
        "net_shift_pp": round(s_b - s_o, 4),
        "price_horizon_effect_pp": round(price_effect, 4),
        "rowset_effect_pp": round(rowset_effect, 4),
        "o_only_rows_dropped": len(o_by_key) - len(b_rows),
        "common_rows": len(b_rows),
        "common_settlement_flips": settle_flips,
        "decomposition_order": "先剔 O-only 行（旧价）再换价格视界（净效应序不变量 ±序）",
        "verdict": "价格+行存效应（分解不物质）",
        "asserts": {
            "price_-0.010": round(price_effect, 3) == -0.010,
            "rowset_+0.025": round(rowset_effect, 3) == 0.025,
            "net_matches_ledgers": abs((s_b - s_o) - 0.0145) < 5e-4,
            "S_O_matches_reread": abs(s_o - rr["subsidy_reread"]["O_old_window_reproduced"]["draw_subsidy_pp"]) < 5e-4,
            "S_B_matches_reread": abs(s_b - rr["subsidy_reread"]["B_prime_fixed_cap_old_keys"]["draw_subsidy_pp"]) < 5e-4,
        },
    }

    # ---- F3：跨角色同场（sid 票级唯一；pair mid 经 run10 桥回 sid 空间）
    tickets = read_parquet(ARTIFACTS / "tickets.parquet")
    mid_side = run10._bridge_mid_side()
    pair_sids = {str(mid_side[str(t["pair_mid"])]) for t in tickets}
    sids = {str(t["sid"]) for t in tickets}
    overlap = sids & pair_sids
    tk_pair_role = sum(1 for t in tickets if str(mid_side[str(t["pair_mid"])]) in overlap)
    tk_main_role = sum(1 for t in tickets if str(t["sid"]) in overlap)
    f3 = {
        "cross_role_overlap_matches": len(overlap),
        "tickets_pair_role_on_overlap": tk_pair_role,
        "tickets_main_role_on_overlap": tk_main_role,
        "tickets_either_role": sum(
            1 for t in tickets
            if str(t["sid"]) in overlap or str(mid_side[str(t["pair_mid"])]) in overlap
        ),
        "distinct_sids": len(sids),
        "distinct_pair_mids": len(pair_sids),
        "semantics": (
            "147 场既作主腿（sid）又作配腿（pair mid）。§9 冻结语义=同角色内同场"
            "共享一均匀（跨票相关性修复），主/配两角色均匀流相互独立（不引入跨"
            "市场 copula）——run_02 实现忠实（02-power.json mechanism 随账）。"
            "「每场一赛果」绰号只覆盖同角色共享，不覆盖跨角色：同场两角色独立"
            "抽取（真实结算仍同场同官方比分，一致性只在模拟侧不成立）"
        ),
        "asserts": {
            "overlap_147": len(overlap) == 147,
            "pair_role_437": tk_pair_role == 437,
            "main_role_147": tk_main_role == 147,
            "sid_ticket_unique": len(sids) == len(tickets),
        },
    }

    # ---- F4：MC 二项 1σ（500 sim，支(i)=54/500）
    sims = int(pw["seeds"]["sims"])
    p_hat_i = float(pw["deltas"]["0.1639"]["power_branch_i"])
    sigma_pp = math.sqrt(p_hat_i * (1.0 - p_hat_i) / sims) * 100
    f4 = {
        "sims": sims,
        "branch_i_observed": p_hat_i,
        "binomial_1sigma_pp": round(sigma_pp, 2),
        "ci95_pp": [round((p_hat_i - 1.96 * sigma_pp / 100) * 100, 1), round((p_hat_i + 1.96 * sigma_pp / 100) * 100, 1)],
        "asserts": {
            "sigma_1.39": round(sigma_pp, 2) == 1.39,
            "ci95_8.1_13.5": [round((p_hat_i - 1.96 * sigma_pp / 100) * 100, 1), round((p_hat_i + 1.96 * sigma_pp / 100) * 100, 1)] == [8.1, 13.5],
        },
    }

    # ---- F5：kickoff 价漂移尾部（同 stage_attribute 口径重装配，纯计算）
    from goalx_backend.data import jc_hhad_features as jcf  # noqa: E402

    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        hhad_ticks = jcf.load_hhad_ticks(duck)
    finally:
        duck.close()
    drifts: list[float] = []
    ko_status = {"missing_tick": 0, "line_changed": 0, "comparable": 0}
    for t in tickets:
        s2 = s2_by_mid[str(t["mid"])]
        kickoff = int(s2["kickoff_ms"])
        valid = [
            tk
            for tk in hhad_ticks.get(str(t["mid"]), ())
            if tk.goal_line is not None
            and tk.odds_h is not None and tk.odds_d is not None and tk.odds_a is not None
            and int(tk.t_ms) <= kickoff
            and float(tk.goal_line).is_integer()
            and all(
                math.isfinite(float(o)) and float(o) > 1.0
                for o in (tk.odds_h, tk.odds_d, tk.odds_a)
            )
        ]
        if not valid:
            ko_status["missing_tick"] += 1
            continue
        last = valid[-1]
        if float(last.goal_line) != float(s2["last_line"]):
            ko_status["line_changed"] += 1
            continue
        ko_status["comparable"] += 1
        ko = float((last.odds_h, last.odds_d, last.odds_a)[_HAD_CELLS.index(str(t["cell"]))])
        drifts.append(ko / float(t["o_main"]) - 1.0)
    d = np.array(drifts)
    f5 = {
        "n_comparable": int(d.size),
        "exclusions": ko_status,
        "drift_mean": round(float(d.mean()), 6),
        "drift_p10": round(float(np.percentile(d, 10)), 4),
        "drift_p90": round(float(np.percentile(d, 90)), 4),
        "zero_drift_point_mass": round(float(np.mean(d == 0.0)), 4),
        "note": "mean 在 02-attribution.json kickoff_horizon_account.price_drift_mean 在账未引；p10/p90/点质量为审查者复算+本诊断复算",
        "asserts": {
            "mean_matches_ledger": abs(float(d.mean()) - at["kickoff_horizon_account"]["price_drift_mean"]) < 1e-9,
            "p10_-3.49": round(float(np.percentile(d, 10)) * 100, 2) == -3.49,
            "p90_+5.26": round(float(np.percentile(d, 90)) * 100, 2) == 5.26,
            "zero_mass_55pct": round(float(np.mean(d == 0.0)) * 100) == 55,
            "median_0_matches_ledger": float(np.median(d)) == at["kickoff_horizon_account"]["price_drift_median"],
        },
    }

    # ---- 对账门：全部 assert 须真
    failed = [
        f"{grp}.{k}"
        for grp, blk in (("F2", f2), ("F3", f3), ("F4", f4), ("F5", f5))
        for k, v in blk["asserts"].items()
        if not v
    ]
    if failed:
        raise SystemExit(f"[STOP] 诊断对账门失败（与审查结论漂移）：{failed}")

    doc = {
        "built_at": now_iso(),
        "ticket": "edge-correct/02-e69-rerun-power correctness 批修诊断（1 warning+4 info）",
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "mode": "纯计算零模拟零结算改动零读数重跑（批修 F3 新账，不碰既有三账）",
        "f1_provenance_chain": f1,
        "f2_o_to_b_prime_decomposition": f2,
        "f3_cross_role_overlap": f3,
        "f4_mc_binomial_error": f4,
        "f5_kickoff_drift_tail": f5,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    DIAG_JSON.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(
        f"[diag] 四组数字对审查结论逐位 ✓ → {DIAG_JSON.name}"
        f"（{time.time() - t0:.0f}s）"
    )


if __name__ == "__main__":
    main()
