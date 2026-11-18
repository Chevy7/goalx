#!/usr/bin/env python3
"""票 02 · E-69 重读消费 + 整票口径注入功效 + 主腿收益归因（edge-correct 板，2026-11-18）。

规格=板 spec + issues/02 + prereg §9 修订 2 附录（commit ec5ba20d 冻结，先于
本 run append-only 落盘）。输入面=edge-correct 票 01 修复后工件（五判据回归
门全绿；A 完整候选面 3,561 票/B 旧过滤面 3,128/恢复行走盘子集 433）。三件
读数：

1. **重读消费（让球平补贴热门重判）**：A/B 双分母 ROI/周簇读数=01-readings
   一读不回头消费（复算仅为身份复核断言）；「让球平补贴热门」账（实证 vs
   隐含平格频率差、热门选择增益 vs 平价）在四面重判——O 旧窗（对冻结件
   10-dc-gate-event-frozen.json 钉值复现=实现校验门）/ A' 修复后完整候选面
   / B' 修复面∩旧键集 / A'−B' 恢复行子账。审查算术反例（纯筛样本可机械
   改善 ~1.79pp）随读数检验：方向未知，如实报。
2. **整票口径功效（prereg §9 逐字）**：注入 p*=min((1+δ)/o_main,1)；
   每场一赛果传播（主腿 sid 一均匀/配腿 pair mid 一均匀，同场共享、跨票
   相关性修复）；δ 网格=整票口径 {0,3%,8%,16.39%}+主腿口径对照 {0,3%}
   （同批结果按旧命名并列）；500 模拟/档；检测=sim 内周簇 Bootstrap CI
   →§4 支(i)/(ii)/(iii) 计数；误放率锚=δ=0 档支(i) 占比。
3. **主腿收益归因（审查方向二A）**：同一批主腿选择上并列三账——主腿单独
   结算影子收益（无单关资格仅归因不作可执行）/实际可售整票收益/配腿+
   相关性+税增减（分解恒等式逐票断言）；失败分层=主腿无优势/优势不够付
   配腿/可售时点信息消失（kickoff 视界末笔价同线同格影子账）/税与集中度。

实现层约定（先于 run 冻结，C1-C9/E-67 头注先例）：

- **D1 消费件身份门**：01 工件 digest（s1'/s2'/carrier/p̂ 对 01 audit 钉值）
  复核拒跑；tickets.parquet 无 01 钉值 digest——身份门=内部一致性断言族
  （结算复现 hit 标志/派彩恒等式/A·B·恢复行三读数对 01-readings 钉值
  逐位复现）。
- **D2 补贴账口径**：emp/imp 三格频率+draw_subsidy_pp+flat_parity+市场锚
  （max-q 格同结算）逐面；O 面全数字对冻结件钉值断言（|Δ|<1e-9 量级），
  A' 市场锚对 01-readings 钉值断言。
- **D3 功效自检门（fail-loud，先于读数落账）**：边际频率 z 门（主腿按票
  /配腿按场，|z|<4）；同 pair mid 共享结果断言；CRN 单调包含断言；
  整票 EV 换算恒等式断言（未 clip 子集 (1+δ)·q_pair·o_pair−1 逐位）；
  配腿隐含区间长度==pair_q 断言。
- **D4 判读口径**：power=支(i) 占比；分支计数逐字 §4；bootstrap=sim 内
  周簇 percentile 95%（B=10,000、seed=20261118，重采样指标跨 sim 固定
  =旧 C8 每调用重播同 seed 的等价向量化；对 naive 实现逐位对账断言）。
- **D5 归因分解**：整票利润=主腿影子+配腿影子+串联结构项（恒等式逐票
  断言）；kickoff 影子账=同线同格才可比（异线/缺笔剔除计数随账）。
- **D6 判读词纪律**：区间跨零=未识别；不外推 E-56 全部用途；不外推关闭
  该消费方式（待人裁按读数落账后再裁）。
- **D7 一读不回头**：各 stage 读数 JSON 存在即拒跑。
- **D8 种子**：bootstrap=20261118（B=10,000）；O 面复现=旧钉值 seed
  20261117（仅校验臂）；模拟结果种子=20261118+1000+sim（§9）。

阶段：``subsidy``（读数一）→ ``power``（读数二）→ ``attribute``（读数三）
→ ``report``。机器账=02-reread.json / 02-power.json / 02-attribution.json
+ 02-e69-power.md（种子固定可复算）。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 研究票：docs/ 下脚本不入产品 lint（pyproject ruff exclude=docs）
import duckdb
import numpy as np
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]  # worktree 根（脚本在 docs/plans/<板>/research/02-…）
BACKEND_SRC = REPO / "apps" / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

from goalx_backend.evaluation import replay_clock as rc  # noqa: E402

#: 主仓库（板工件/旧窗工件在主库 .scratch，worktree 不复制未跟踪件）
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
OLD_GATE_EVENT = (
    MAIN_REPO / "docs" / "plans" / "edge-iterate-20261116" / "reports"
    / "10-dc-gate-event-frozen.json"
)
ARTIFACTS = BOARD_SCRATCH / "reports" / "01-artifacts"
FACES_AUDIT = BOARD_SCRATCH / "reports" / "01-faces-audit.json"
PIPELINE_AUDIT = BOARD_SCRATCH / "reports" / "01-pipeline-audit.json"
READINGS_01 = BOARD_SCRATCH / "reports" / "01-readings.json"
REPORTS = REPO / "docs" / "plans" / "edge-correct-20261118" / "reports"
REREAD_JSON = REPORTS / "02-reread.json"
POWER_JSON = REPORTS / "02-power.json"
ATTR_JSON = REPORTS / "02-attribution.json"
REPORT_MD = REPORTS / "02-e69-power.md"
PREREG = (
    REPO / "docs" / "plans" / "edge-iterate-20261116" / "prereg"
    / "04-real-sp-replay.md"
)

BEIJING = timezone(timedelta(hours=8))
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
RESEARCH_DB = REPO / "data" / "goalx-research.db"

#: 冻结常数（prereg §3/§7/§9 + 票 01 先例）
STAKE = 2.0
BOOT_SEED = 20261118
BOOT_B = 10_000
OLD_SEED = 20261117  # O 面钉值复现专用（旧 C7 seed）
SIM_BASE = BOOT_SEED + 1000  # §9：结果种子=20261118+1000+sim
INJECT_SIMS = 500
#: §9 δ 网格（主腿注入水平）：整票口径四档 + 主腿口径对照（0/3% 同批并列）
DELTA_WT = (0.0, 0.03, 0.08, 0.1639)
DELTA_WT_LABEL = {
    0.0: "整票 EV(1.13 锚)=1.00/1.13−1=−11.50%",
    0.03: "整票 EV=1.03/1.13−1=−8.85%（=旧 §5 主腿 +3% 的整票真值）",
    0.08: "整票 EV=1.08/1.13−1=−4.42%",
    0.1639: "整票 EV=1.1639/1.13−1=+3.00%（整票 +3% 等效主腿）",
}
VIG_ANCHOR = 1.13  # §9：配腿 booksum 近似锚
_HAD_CELLS = ("h", "d", "a")


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def read_parquet(path: Path) -> list[dict[str, Any]]:
    return pq.read_table(path).to_pylist()


def bj_day_key(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=BEIJING).date().isoformat()


def digest_rows(rows: list[dict[str, Any]], cols: tuple[str, ...]) -> str:
    canon = json.dumps(
        [{c: r.get(c) for c in cols} for r in sorted(rows, key=lambda r: str(r["sid"]))],
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return sha16(canon)


def prereg_commit() -> str:
    out = subprocess.run(
        ["git", "log", "-1", "--format=%H", "--", str(PREREG)],
        capture_output=True, text=True, check=True, cwd=str(REPO),
    ).stdout.strip()
    return out


# --------------------------------------------------------------- 冻结件载入


def _load_script(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_e56() -> Any:
    return _load_script(
        REPO / "docs" / "plans" / "feature-mining-20261115" / "research"
        / "23-e56-replay" / "run_e56_replay.py",
        "e56_fix02",
    )


def _load_run10() -> Any:
    return _load_script(
        REPO / "docs" / "plans" / "edge-iterate-20261116" / "research"
        / "10-real-sp-replay" / "run_10_real_sp_replay.py",
        "run10_fix02",
    )


# --------------------------------------------------------------- 共用读数件


def _cluster_bootstrap(
    weeks: np.ndarray, stakes: np.ndarray, profits: np.ndarray, seed: int
) -> dict[str, float]:
    """周簇重采样 ROI percentile 95% CI（票 01/票 10 C7 同款实现，逐字）。"""
    rng = np.random.default_rng(seed)
    uniq = np.unique(weeks)
    p_pool = np.array([profits[weeks == c].sum() for c in uniq])
    s_pool = np.array([stakes[weeks == c].sum() for c in uniq])
    idx = rng.integers(0, len(uniq), size=(BOOT_B, len(uniq)))
    draws = p_pool[idx].sum(axis=1) / s_pool[idx].sum(axis=1)
    return {
        "n_clusters": int(len(uniq)),
        "point": float(p_pool.sum() / s_pool.sum()),
        "ci_lo": float(np.percentile(draws, 2.5)),
        "ci_hi": float(np.percentile(draws, 97.5)),
    }


def _bet_bootstrap(
    stakes: np.ndarray, profits: np.ndarray, seed: int
) -> dict[str, float]:
    """注级重采样 CI（伴随双报；票 01/票 10 C7 同款，逐字）。"""
    rng = np.random.default_rng(seed)
    n = len(stakes)
    idx = rng.integers(0, n, size=(BOOT_B, n))
    draws = profits[idx].sum(axis=1) / stakes[idx].sum(axis=1)
    return {
        "n_bets": int(n),
        "point": float(profits.sum() / stakes.sum()),
        "ci_lo": float(np.percentile(draws, 2.5)),
        "ci_hi": float(np.percentile(draws, 97.5)),
    }


def _verdict_branch(ci: dict[str, float]) -> str:
    """prereg §4 判读词三支（分支字母；words 见 §4 原文）。"""
    if ci["ci_lo"] > 0.0:
        return "i"
    if ci["ci_hi"] <= 0.0:
        return "iii"
    return "ii"


def _apply_tax(
    tickets: list[dict[str, Any]], payouts: np.ndarray
) -> tuple[np.ndarray, dict[str, Any]]:
    """期级税（票 01 C6 同款：同人同期同游戏合并、>1 万全额 20%）。"""
    periods: dict[tuple[str, str], float] = {}
    for tk, pay in zip(tickets, payouts, strict=True):
        key = (tk["sales_day"], "parlay2")
        periods[key] = periods.get(key, 0.0) + float(pay)
    taxed = payouts.copy()
    n_hit = 0
    for i, (tk, pay) in enumerate(zip(tickets, payouts, strict=True)):
        if periods[(tk["sales_day"], "parlay2")] > 10_000.0 and pay > 0:
            taxed[i] = pay * (1.0 - 0.20)
            n_hit += 1
    return taxed, {
        "periods": len(periods),
        "tax_triggered_periods": sum(1 for v in periods.values() if v > 10_000.0),
        "taxed_tickets": n_hit,
    }


def _settle_main(goals_h: int, goals_a: int, line: float, cell: str) -> bool:
    if not float(line).is_integer():
        raise AssertionError(f"非整数线拒结算：{line}")
    margin = goals_h - goals_a + int(line)
    if cell == "h":
        return margin > 0
    if cell == "d":
        return margin == 0
    return margin < 0


def _settle_had(goals_h: int, goals_a: int, cell: str) -> bool:
    if cell == "h":
        return goals_h > goals_a
    if cell == "d":
        return goals_h == goals_a
    return goals_h < goals_a


def _ticket_reading(
    tickets: list[dict[str, Any]], label: str, *, key: str = "profit"
) -> dict[str, Any]:
    """一面票集读数（税后周簇+注级；零票=结构读数）。"""
    if not tickets:
        return {"face": label, "tickets": 0, "note": "零票=合法结构读数"}
    stakes = np.array([t["stake"] for t in tickets])
    payouts = np.array([t["payout"] for t in tickets])
    taxed, tax_acct = _apply_tax(tickets, payouts)
    profits = (
        taxed - stakes if key == "profit"
        else np.array([t[key] for t in tickets], dtype=float)
    )
    weeks = np.array([t["week"] for t in tickets])
    return {
        "face": label,
        "tickets": len(tickets),
        "hits": int(sum(1 for t in tickets if t["payout"] > 0)),
        "roi_point": float(profits.sum() / stakes.sum()),
        "week_cluster_ci": _cluster_bootstrap(weeks, stakes, profits, BOOT_SEED),
        "bet_ci": _bet_bootstrap(stakes, profits, BOOT_SEED),
        "tax": tax_acct,
    }


# --------------------------------------------------------------- 共用装配


def _load_01_artifacts() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """01 工件载入 + D1 身份门（digest 对 audit 钉值）。"""
    tickets = read_parquet(ARTIFACTS / "tickets.parquet")
    p_hat = read_parquet(ARTIFACTS / "p_hat_asof.parquet")
    s2_rows = read_parquet(ARTIFACTS / "s2_hhad_asof.parquet")
    faces_doc = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    pipe_doc = json.loads(PIPELINE_AUDIT.read_text(encoding="utf-8"))
    obs = {
        "s2_hhad_asof": digest_rows(
            s2_rows,
            ("sid", "jc_match_id", "o_h", "o_d", "o_a", "last_line", "sp_time_ms"),
        ),
        "p_hat_asof": digest_rows(
            p_hat, ("sid", "jc_match_id", "p_hat", "t_stop_ms")
        ),
    }
    pinned = {
        "s2_hhad_asof": faces_doc["digests"]["s2_hhad_asof"],
        "p_hat_asof": pipe_doc["digest"],
    }
    for key, got in obs.items():
        if got != pinned[key]:
            raise SystemExit(f"[STOP] 01 工件 digest 漂移：{key} {got} != {pinned[key]}")
    sayln("[load] D1 身份门：s2'/p̂ digest 对 01 audit 钉值 ✓")
    readings01 = json.loads(READINGS_01.read_text(encoding="utf-8"))
    return tickets, p_hat, {"s2": s2_rows, "faces": faces_doc, "pipe": pipe_doc, "readings": readings01}


def _assert_close(got: float, pinned: float, tol: float, what: str) -> None:
    if not abs(got - pinned) <= tol:
        raise SystemExit(f"[STOP] 钉值复现失败：{what} got={got!r} pinned={pinned!r} tol={tol}")


def _assert_ci(
    got: dict[str, float], pinned: dict[str, float], what: str, tol: float = 1e-9
) -> None:
    for k in ("point", "ci_lo", "ci_hi"):
        _assert_close(float(got[k]), float(pinned[k]), tol, f"{what}.{k}")


def _subsidy_account(
    rows: list[dict[str, Any]],
    *,
    odds: Any,
    implied: Any,
    line_of: Any,
    fixtures: dict[str, Any],
    sid_of: Any,
    anchor_seed: int,
    week_key_of: Any,
) -> dict[str, Any]:
    """补贴账+市场锚（run_10 stage_replay 停跑诊断同式；empirical vs implied 同窗同结算）。"""
    emp = [0, 0, 0]
    imp = [0.0, 0.0, 0.0]
    mk_stakes: list[float] = []
    mk_profits: list[float] = []
    mk_weeks: list[str] = []
    n_missing_fx = 0
    for r in rows:
        fx = fixtures.get(sid_of(r))
        if fx is None:
            n_missing_fx += 1
            continue
        o = odds(r)
        q = implied(r)
        line = float(line_of(r))
        if not line.is_integer():
            raise AssertionError(f"非整数线：{line}")
        margin = int(fx.home_goals) - int(fx.away_goals) + int(line)
        emp[0 if margin > 0 else (1 if margin == 0 else 2)] += 1
        for i in range(3):
            imp[i] += float(q[i])
        msel = int(np.argmax(q))
        mhit = _settle_main(
            int(fx.home_goals), int(fx.away_goals), line, _HAD_CELLS[msel]
        )
        mk_stakes.append(STAKE)
        mk_profits.append(STAKE * float(o[msel]) - STAKE if mhit else -STAKE)
        mk_weeks.append(week_key_of(r))
    n = sum(emp)
    if n == 0 or not mk_stakes:
        raise SystemExit("[STOP] 补贴账零结算行——装配异常")
    parity = float(
        np.mean([1.0 / float(np.sum(1.0 / np.array(odds(r), dtype=float))) - 1.0 for r in rows])
    )
    anchor = _cluster_bootstrap(
        np.array(mk_weeks), np.array(mk_stakes), np.array(mk_profits), anchor_seed
    )
    return {
        "rows": len(rows),
        "settled": n,
        "missing_fixture": n_missing_fx,
        "empirical_freq_hda": [round(e / n, 6) for e in emp],
        "market_implied_mean_hda": [round(v / n, 6) for v in imp],
        "draw_subsidy_pp": round((imp[1] - emp[1]) / n * 100, 4),
        "flat_parity_mean": parity,
        "market_anchor_week_cluster_ci": anchor,
        "favorite_selection_gain_pp": round((anchor["point"] - parity) * 100, 4),
    }


# --------------------------------------------------------------- stage: subsidy


def stage_subsidy() -> None:
    """读数一：A/B 双分母消费（钉值复现断言）+ 让球平补贴热门四面重判。"""
    if REREAD_JSON.exists():
        raise SystemExit(f"一读不回头：{REREAD_JSON} 已存在，拒跑")
    t0 = time.time()
    tickets, p_hat, ctx = _load_01_artifacts()
    s2_rows = ctx["s2"]
    readings01 = ctx["readings"]
    e56 = _load_e56()
    run10 = _load_run10()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fixtures = e56.load_fixtures(duck)
    finally:
        duck.close()
    s2_by_mid = {str(r["jc_match_id"]): r for r in s2_rows}
    old_keys = {(str(r["sid"]), str(r["mid"])) for r in read_parquet(OLD_WINDOW)}
    window = read_parquet(OLD_WINDOW)

    # ---- D1 内部一致性断言族：结算/派彩/三面读数对 01-readings 钉值逐位复现
    for t in tickets:
        fx = fixtures[str(t["sid"])]
        s2 = s2_by_mid[str(t["mid"])]
        assert _settle_main(
            int(fx.home_goals), int(fx.away_goals), float(s2["last_line"]), str(t["cell"])
        ) == bool(t["main_hit"]), f"main_hit 复现失败 sid={t['sid']}"
        exp_pay = STAKE * float(t["o_main"]) * float(t["pair_odds"]) if (t["main_hit"] and t["pair_hit"]) else 0.0
        assert abs(exp_pay - float(t["payout"])) < 1e-9, f"payout 恒等式失败 sid={t['sid']}"
    faces = {
        "A_full_candidate_face": [t for t in tickets],
        "B_old_filtered_face": [t for t in tickets if t["in_old_face"]],
        "restored_subset": [t for t in tickets if not t["in_old_face"]],
    }
    _assert_ci(
        _cluster_bootstrap(
            np.array([t["week"] for t in faces["A_full_candidate_face"]]),
            np.array([t["stake"] for t in faces["A_full_candidate_face"]]),
            np.array([t["profit"] for t in faces["A_full_candidate_face"]]),
            BOOT_SEED,
        ),
        readings01["dual_denominators"]["A_full_candidate_face"]["companion_reading"]["week_cluster_ci"],
        "A 伴随面周簇读数复现",
    )
    _assert_ci(
        _cluster_bootstrap(
            np.array([t["week"] for t in faces["B_old_filtered_face"]]),
            np.array([t["stake"] for t in faces["B_old_filtered_face"]]),
            np.array([t["profit"] for t in faces["B_old_filtered_face"]]),
            BOOT_SEED,
        ),
        readings01["dual_denominators"]["B_old_filtered_face"]["companion_reading"]["week_cluster_ci"],
        "B 伴随面周簇读数复现",
    )
    _assert_ci(
        _cluster_bootstrap(
            np.array([t["week"] for t in faces["restored_subset"]]),
            np.array([t["stake"] for t in faces["restored_subset"]]),
            np.array([t["profit"] for t in faces["restored_subset"]]),
            BOOT_SEED,
        ),
        readings01["dual_denominators"]["restored_subset_reading"]["week_cluster_ci"],
        "恢复行走盘子集周簇读数复现",
    )
    sayln("[subsidy] D1 复现断言：A/B 伴随面周簇读数对 01-readings 钉值逐位 ✓")

    # ---- O 旧窗补贴账（对冻结件钉值断言=实现校验门）
    gate_frozen = json.loads(OLD_GATE_EVENT.read_text(encoding="utf-8"))
    pinned_sub = gate_frozen["subsidy_account"]
    acct_o = _subsidy_account(
        window,
        odds=lambda r: (r["o_h"], r["o_d"], r["o_a"]),
        implied=lambda r: (r["q_h"], r["q_d"], r["q_a"]),
        line_of=lambda r: r["line"],
        fixtures=fixtures,
        sid_of=lambda r: str(r["sid"]),
        anchor_seed=OLD_SEED,
        week_key_of=lambda r: run10.match_week_key(bj_day_key(int(r["kickoff_ms"]))),
    )
    _assert_close(acct_o["empirical_freq_hda"][1], pinned_sub["empirical_freq_hda"][1], 5e-5, "O.emp_draw")
    _assert_close(acct_o["market_implied_mean_hda"][1], pinned_sub["market_implied_mean_hda"][1], 5e-5, "O.imp_draw")
    _assert_close(acct_o["draw_subsidy_pp"], pinned_sub["draw_subsidy_pp"], 5e-3, "O.draw_subsidy_pp")
    _assert_close(acct_o["flat_parity_mean"], gate_frozen["flat_parity_mean"], 1e-6, "O.flat_parity")
    _assert_ci(acct_o["market_anchor_week_cluster_ci"], gate_frozen["market_anchor_week_cluster_ci"], "O 市场锚", 1e-9)
    sayln(
        f"[subsidy] O 旧窗复现：emp_draw {acct_o['empirical_freq_hda'][1]:.4f} vs 钉值 "
        f"{pinned_sub['empirical_freq_hda'][1]:.4f}；补贴 {acct_o['draw_subsidy_pp']:.2f}pp ✓"
    )

    # ---- A'/B'/恢复行补贴账（修复后工件，t_stop 价；同结算同式）
    def _fixed_face(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in rows:
            s2 = s2_by_mid.get(str(r["jc_match_id"]))
            if s2 is None:
                raise SystemExit(f"[STOP] p̂ 行缺 s2：{r['jc_match_id']}")
            out.append((r, s2))
        return out  # type: ignore[return-value]

    face_rows = _fixed_face(p_hat)
    wk = lambda rs: run10.match_week_key(  # noqa: E731
        bj_day_key(int(rs[0]["kickoff_ms"]))
    )
    acct_common = dict(
        odds=lambda rs: (rs[1]["o_h"], rs[1]["o_d"], rs[1]["o_a"]),
        implied=lambda rs: (rs[1]["q_h"], rs[1]["q_d"], rs[1]["q_a"]),
        line_of=lambda rs: rs[1]["last_line"],
        fixtures=fixtures,
        sid_of=lambda rs: str(rs[0]["sid"]),
        anchor_seed=BOOT_SEED,
        week_key_of=wk,
    )
    acct_a = _subsidy_account(face_rows, **acct_common)
    acct_b = _subsidy_account(
        [rs for rs in face_rows if (str(rs[0]["sid"]), str(rs[0]["jc_match_id"])) in old_keys],
        **acct_common,
    )
    acct_restored = _subsidy_account(
        [rs for rs in face_rows if (str(rs[0]["sid"]), str(rs[0]["jc_match_id"])) not in old_keys],
        **acct_common,
    )
    _assert_ci(
        acct_a["market_anchor_week_cluster_ci"],
        readings01["market_anchor_week_cluster_ci"],
        "A' 市场锚（对 01-readings 钉值）",
    )
    draw_shift_rowset = (acct_a["empirical_freq_hda"][1] - acct_b["empirical_freq_hda"][1]) * 100
    sayln(
        f"[subsidy] A' emp_draw {acct_a['empirical_freq_hda'][1]:.4f} / B' "
        f"{acct_b['empirical_freq_hda'][1]:.4f} / 恢复行 {acct_restored['empirical_freq_hda'][1]:.4f}"
        f"（补贴 {acct_a['draw_subsidy_pp']:+.2f} / {acct_b['draw_subsidy_pp']:+.2f} /"
        f" {acct_restored['draw_subsidy_pp']:+.2f}pp；行集平格频移 {draw_shift_rowset:+.2f}pp）"
    )

    # 判读（预冻结纪律：如实报方向）
    if acct_a["draw_subsidy_pp"] > 0.5:
        subsidy_verdict = "修复后补贴仍在（>0.5pp）"
    elif acct_a["draw_subsidy_pp"] < -0.5:
        subsidy_verdict = "修复后补贴反转（<-0.5pp：平格实证频率高于隐含）"
    else:
        subsidy_verdict = "修复后补贴消失（|pp|≤0.5，量级在噪声内）"

    readings = {
        "built_at": now_iso(),
        "stage": "subsidy",
        "ticket": "edge-correct/02-e69-rerun-power 读数一",
        "prereg_appendix_commit": prereg_commit(),
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "seeds": {"bootstrap": BOOT_SEED, "old_face_repro": OLD_SEED, "B": BOOT_B},
        "consumed": {
            "tickets_digest_note": (
                "tickets.parquet 无 01 钉值 digest——身份门=结算/派彩恒等式断言"
                "+A/B/恢复行三读数对 01-readings 钉值逐位复现（D1）"
            ),
            "s2_hhad_asof": ctx["faces"]["digests"]["s2_hhad_asof"],
            "p_hat_asof": ctx["pipe"]["digest"],
            "dual_denominators_consumed": {
                k: readings01["dual_denominators"][k]["companion_reading"]["week_cluster_ci"]
                for k in ("A_full_candidate_face", "B_old_filtered_face")
            },
            "restored_subset_consumed": readings01["dual_denominators"]["restored_subset_reading"]["week_cluster_ci"],
        },
        "subsidy_reread": {
            "O_old_window_reproduced": acct_o,
            "A_prime_full_fixed_face": acct_a,
            "B_prime_fixed_cap_old_keys": acct_b,
            "A_minus_B_restored_rows": acct_restored,
            "rowset_draw_freq_shift_pp": round(draw_shift_rowset, 4),
            "audit_counterexample_pp": 1.79,
            "favorite_gain": {
                "O": acct_o["favorite_selection_gain_pp"],
                "A_prime": acct_a["favorite_selection_gain_pp"],
                "B_prime": acct_b["favorite_selection_gain_pp"],
            },
            "verdict": subsidy_verdict,
            "note": (
                "「让球平补贴热门」重判：O 面（旧过滤面）补贴与热门增益对冻结件逐位复现；"
                "A'/B' 同一固定时钟管线只差候选面；价格视界效应（O→B'）与行集效应"
                "（B'→A'）分解随账；判读词=如实报方向，不外推 E-56 全部用途"
            ),
        },
        "old_reading_invalidated_note": readings01["old_reading_invalidated"]["note"],
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    REREAD_JSON.write_text(
        json.dumps(readings, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[subsidy] 读数一落账 {REREAD_JSON.name}（{time.time() - t0:.0f}s）")


# --------------------------------------------------------------- stage: power


def stage_power() -> None:
    """读数二：整票口径注入功效（prereg §9 逐字；D3 自检门先行）。"""
    if POWER_JSON.exists():
        raise SystemExit(f"一读不回头：{POWER_JSON} 已存在，拒跑")
    t0 = time.time()
    tickets, _, _ = _load_01_artifacts()
    run10 = _load_run10()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        had = run10._load_had_candidates(duck)
    finally:
        duck.close()
    n = len(tickets)

    # ---- 票面结构断言（§9 前提）：sid/mid 票级唯一
    assert len({t["sid"] for t in tickets}) == n, "sid 票级唯一性失败（§9 前提）"
    assert len({t["mid"] for t in tickets}) == n, "mid 票级唯一性失败"

    # ---- 配腿隐含累计区间（≤t_dec 末笔三价简单归一；同场共享 U）
    pair_mids = sorted({str(t["pair_mid"]) for t in tickets})
    pair_idx_of = {m: i for i, m in enumerate(pair_mids)}
    lo = np.empty(n)
    hi = np.empty(n)
    for i, t in enumerate(tickets):
        ticks = had.get(str(t["pair_mid"]), ())
        tick = rc.sp_tick_at_or_before(ticks, int(t["t_dec_ms"]))
        if tick is None:
            raise SystemExit(f"[STOP] 配腿无 ≤t_dec 笔（票 01 不可能）：{t['pair_mid']}")
        _, _, oh, od, oa = tick
        prices = (float(oh), float(od), float(oa))
        inv = tuple(1.0 / o for o in prices)
        s = sum(inv)
        q_triple = tuple(v / s for v in inv)
        ci = _HAD_CELLS.index(str(t["pair_cell"]))
        # 与票 01 记录的一致性断言（选择=同快照同分布）
        assert abs(q_triple[ci] - float(t["pair_q"])) < 1e-12, f"pair_q 复现失败 {t['pair_mid']}"
        assert abs(prices[ci] - float(t["pair_odds"])) < 1e-12, f"pair_odds 复现失败 {t['pair_mid']}"
        assert int(np.argmax(q_triple)) == ci or q_triple[int(np.argmax(q_triple))] <= q_triple[ci] + 1e-15, (
            f"配腿选择格复现失败 {t['pair_mid']}"
        )
        lo[i] = sum(q_triple[:ci])
        hi[i] = lo[i] + q_triple[ci]
    # D3：区间长度==pair_q（换算恒等式的一半）
    assert np.max(np.abs((hi - lo) - np.array([float(t["pair_q"]) for t in tickets]))) < 1e-12

    # ---- 周簇 bootstrap 向量化（D4：指标跨 sim 固定=旧 C8 每 sim 重播同 seed 的等价）
    weeks = np.array([str(t["week"]) for t in tickets])
    uniq_weeks, week_codes = np.unique(weeks, return_inverse=True)
    n_weeks = len(uniq_weeks)
    stakes = np.array([float(t["stake"]) for t in tickets])
    s_pool = np.array([stakes[week_codes == w].sum() for w in range(n_weeks)])
    rng_idx = np.random.default_rng(BOOT_SEED)
    idx = rng_idx.integers(0, n_weeks, size=(BOOT_B, n_weeks))
    offsets = np.arange(BOOT_B) * n_weeks
    counts = np.bincount(
        (idx + offsets[:, None]).ravel(), minlength=BOOT_B * n_weeks
    ).reshape(BOOT_B, n_weeks).astype(float)
    denom = counts @ s_pool

    def _sim_ci(p_pool: np.ndarray) -> dict[str, float]:
        draws = (counts @ p_pool) / denom
        return {
            "point": float(p_pool.sum() / s_pool.sum()),
            "ci_lo": float(np.percentile(draws, 2.5)),
            "ci_hi": float(np.percentile(draws, 97.5)),
        }

    # 向量化对账断言（对 naive §4 实现逐位，浮点求和次生差 <1e-9）
    rng_chk = np.random.default_rng(BOOT_SEED)
    idx_chk = rng_chk.integers(0, n_weeks, size=(BOOT_B, n_weeks))
    assert np.array_equal(idx, idx_chk)
    p_chk = np.random.default_rng(7).normal(-0.2, 1.0, n_weeks)
    naive = p_chk[idx_chk].sum(axis=1) / s_pool[idx_chk].sum(axis=1)
    fast = (counts @ p_chk) / denom
    assert np.max(np.abs(naive - fast)) < 1e-9, "bootstrap 向量化对账失败"

    # ---- 预抽 500 sim 均匀（跨 δ 共用=共同随机数；§9 种子）
    u_main = np.empty((INJECT_SIMS, n))
    u_pair = np.empty((INJECT_SIMS, len(pair_mids)))
    for sim in range(INJECT_SIMS):
        rng = np.random.default_rng(SIM_BASE + sim)
        u_main[sim] = rng.random(n)
        u_pair[sim] = rng.random(len(pair_mids))
    pair_col = np.array([pair_idx_of[str(t["pair_mid"])] for t in tickets])
    pair_hit = (u_pair[:, pair_col] >= lo[None, :]) & (u_pair[:, pair_col] < hi[None, :])
    # D3：同 pair mid 共享结果断言（sim 0；同场票结果恒等）
    by_mid: dict[str, list[int]] = {}
    for i, t in enumerate(tickets):
        by_mid.setdefault(str(t["pair_mid"]), []).append(i)
    for mid, ii in by_mid.items():
        if len(ii) > 1:
            vals = {bool(pair_hit[0, i]) for i in ii}
            assert len(vals) == 1, f"共享配腿结果分歧（构造性不可能）：{mid}"
            break
    # 共享性探针：最大同场票数
    max_shared = max(len(v) for v in by_mid.values())

    o_main = np.array([float(t["o_main"]) for t in tickets])
    o_pair = np.array([float(t["pair_odds"]) for t in tickets])
    q_pair = hi - lo
    booksum_pair = 1.0 / (q_pair * o_pair)  # 逐票配腿 booksum（q·o=1/Σinv）

    # D3：整票 EV 换算恒等式断言（未 clip 子集）
    for delta in DELTA_WT:
        p_raw = (1.0 + delta) / o_main
        unclipped = p_raw <= 1.0
        if unclipped.any():
            lhs = p_raw[unclipped] * q_pair[unclipped] * o_main[unclipped] * o_pair[unclipped] - 1.0
            rhs = (1.0 + delta) * q_pair[unclipped] * o_pair[unclipped] - 1.0
            assert np.max(np.abs(lhs - rhs)) < 1e-9, f"整票 EV 换算恒等式失败 δ={delta}"
    # D3：CRN 单调包含（sim 0：δ 升档主腿命中集单调扩张）
    w0 = u_main[0] < np.minimum(1.0 / o_main, 1.0)
    w3 = u_main[0] < np.minimum((1.0 + DELTA_WT[-1]) / o_main, 1.0)
    assert np.all(~(w0 & ~w3)), "CRN 单调包含失败（构造性不可能）"

    # ---- D3 边际频率 z 门（配腿按场：δ 无关先算；跨场独立；同场阈值不一致的场剔除计数）
    mixed = 0
    obs_p = 0.0
    exp_p = 0.0
    var_p = 0.0
    for mid, ii in by_mid.items():
        intervals = {(round(lo[i], 15), round(hi[i], 15)) for i in ii}
        if len(intervals) > 1:
            mixed += 1
            continue
        p_m = hi[ii[0]] - lo[ii[0]]
        wins = pair_hit[:, ii[0]].sum()
        obs_p += float(wins)
        exp_p += INJECT_SIMS * float(p_m)
        var_p += INJECT_SIMS * float(p_m * (1.0 - p_m))
    z_p = (obs_p - exp_p) / math.sqrt(var_p)
    assert abs(z_p) < 4.0, f"配腿边际 z 门失败 z={z_p:.2f}"

    # ---- 主循环（δ 网格 × 500 sim；分支计数 §4 逐字）
    deltas_block: dict[str, Any] = {}
    marginal_checks: dict[str, Any] = {}
    for delta in DELTA_WT:
        p_star = np.minimum((1.0 + delta) / o_main, 1.0)
        main_win = u_main < p_star[None, :]
        # D3 边际频率 z 门（主腿按票：sid 唯一 ⇒ 独立）
        exp_m = INJECT_SIMS * float(p_star.sum())
        var_m = INJECT_SIMS * float((p_star * (1.0 - p_star)).sum())
        z_m = (float(main_win.sum()) - exp_m) / math.sqrt(var_m)
        assert abs(z_m) < 4.0, f"主腿边际 z 门失败 δ={delta} z={z_m:.2f}"
        marginal_checks[f"{delta:.4f}"] = {
            "main_z": round(z_m, 3),
            "pair_z_by_match": round(z_p, 3),
            "pair_matches": len(by_mid),
            "pair_matches_mixed_thresholds": mixed,
        }
        # 500 sim 判读
        branch_counts = {"i": 0, "ii": 0, "iii": 0}
        roi_pts: list[float] = []
        for sim in range(INJECT_SIMS):
            win = main_win[sim] & pair_hit[sim]
            pay = np.where(win, stakes * o_main * o_pair, 0.0)
            p_pool = np.bincount(week_codes, weights=pay - stakes, minlength=n_weeks)
            ci = _sim_ci(p_pool)
            branch_counts[_verdict_branch(ci)] += 1
            roi_pts.append(ci["point"])
        ev_model = p_star * q_pair * o_main * o_pair - 1.0
        deltas_block[f"{delta:.4f}"] = {
            "delta_main_leg": delta,
            "whole_ticket_ev_1_13_anchor": (1.0 + delta) / VIG_ANCHOR - 1.0,
            "whole_ticket_ev_label": DELTA_WT_LABEL[delta],
            "power_branch_i": branch_counts["i"] / INJECT_SIMS,
            "branch_ii": branch_counts["ii"] / INJECT_SIMS,
            "branch_iii": branch_counts["iii"] / INJECT_SIMS,
            "roi_point_mean": float(np.mean(roi_pts)),
            "p_star_clip_tickets": int(np.sum((1.0 + delta) / o_main > 1.0)),
            "achieved_whole_ticket_ev_mean": float(ev_model.mean()),
            "achieved_ev_unclipped_mean": float(
                ev_model[(1.0 + delta) / o_main <= 1.0].mean()
            ),
        }
        sayln(
            f"[power] δ={delta:.2%}: 支(i) {branch_counts['i'] / INJECT_SIMS:.1%} /"
            f" 支(ii) {branch_counts['ii'] / INJECT_SIMS:.1%} /"
            f" 支(iii) {branch_counts['iii'] / INJECT_SIMS:.1%}；"
            f"达成整票 EV {ev_model.mean():+.2%}（1.13 锚 "
            f"{(1.0 + delta) / VIG_ANCHOR - 1.0:+.2%}）；主腿边际 z {z_m:+.2f}"
        )

    readings = {
        "built_at": now_iso(),
        "stage": "power",
        "ticket": "edge-correct/02-e69-rerun-power 读数二（prereg §9 逐字）",
        "prereg_appendix_commit": prereg_commit(),
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "seeds": {"sim_outcome": SIM_BASE, "sims": INJECT_SIMS, "bootstrap": BOOT_SEED, "B": BOOT_B},
        "mechanism": {
            "main": "p*=min((1+δ)/o_main,1)；主腿角色按 sid 一均匀（票级唯一=断言）",
            "pair": "配腿角色按 pair mid 一均匀，≤t_dec 末笔三价简单归一累计区间",
            "shared": f"同场共享同一均匀（跨票相关性修复）；最大同场票数 {max_shared}",
            "selection": "选择/票面=票 01 A 完整候选面 3,561 票冻结（C8 语义）",
            "tax": "税不入模拟（2 元整注结构性不触发，C6 同构）",
        },
        "pair_booksum": {
            "mean": float(booksum_pair.mean()),
            "median": float(np.median(booksum_pair)),
            "p05": float(np.percentile(booksum_pair, 5)),
            "p95": float(np.percentile(booksum_pair, 95)),
            "vig_anchor_1_13": VIG_ANCHOR,
        },
        "deltas": deltas_block,
        "main_leg_control_relabel": {
            "0.0000": "主腿口径对照=整票网格 δ=0 同批结果（旧 §5 命名重消费）",
            "0.0300": "主腿口径对照=整票网格 δ=3% 同批结果（旧 §5 语义：主腿 +3% ⇒ 整票 −8.85%）",
        },
        "self_checks": marginal_checks
        | {
            "crn_monotone": "PASS（sim 0：δ 升档主腿命中集单调扩张）",
            "ev_identity": "PASS（未 clip 子集 (1+δ)·q_pair·o_pair−1 逐位）",
            "bootstrap_vectorized_vs_naive": "PASS（max|Δ|<1e-9）",
            "shared_pair_result": "PASS（同 pair mid 票结果恒等）",
        },
        "old_conclusion_renamed": (
            "旧读数「注入正边（主腿 +3%）仍零功效」已在票 01 标失效改名：主腿注入+配腿"
            "抽水 ⇒ 整票 EV=(1+δ)/1.13−1；+3% 主腿注入=整票 −8.85%，支(i) 零检出是"
            "结构必然。本读数为整票口径重做（§9）"
        ),
    }
    POWER_JSON.write_text(
        json.dumps(readings, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[power] 读数二落账 {POWER_JSON.name}（{time.time() - t0:.0f}s）")


# --------------------------------------------------------------- stage: attribute


def stage_attribute() -> None:
    """读数三：同一批主腿选择上并列三账 + 失败分层归因。"""
    if ATTR_JSON.exists():
        raise SystemExit(f"一读不回头：{ATTR_JSON} 已存在，拒跑")
    t0 = time.time()
    tickets, _, ctx = _load_01_artifacts()
    s2_by_mid = {str(r["jc_match_id"]): r for r in ctx["s2"]}
    readings01 = ctx["readings"]
    e56 = _load_e56()
    run10 = _load_run10()
    from goalx_backend.data import jc_hhad_features as jcf  # noqa: E402

    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fixtures = e56.load_fixtures(duck)
        hhad_ticks = jcf.load_hhad_ticks(duck)
    finally:
        duck.close()
    mid_side = run10._bridge_mid_side()
    n = len(tickets)
    stake = np.array([float(t["stake"]) for t in tickets])
    weeks = np.array([str(t["week"]) for t in tickets])

    # ---- 三账并列（同主腿选择；影子账=无单关资格仅归因不作可执行）
    for t in tickets:  # D1 内部一致性：配腿结算复现（官方比分 1X2）
        pair_fx = fixtures.get(mid_side.get(str(t["pair_mid"]), ""))
        assert pair_fx is not None, f"配腿结算权威缺席：{t['pair_mid']}"
        assert _settle_had(
            int(pair_fx.home_goals), int(pair_fx.away_goals), str(t["pair_cell"])
        ) == bool(t["pair_hit"]), f"pair_hit 复现失败 {t['pair_mid']}"
    main_hit = np.array([bool(t["main_hit"]) for t in tickets])
    pair_hit = np.array([bool(t["pair_hit"]) for t in tickets])
    o_main = np.array([float(t["o_main"]) for t in tickets])
    o_pair = np.array([float(t["pair_odds"]) for t in tickets])
    payout_ticket = np.array([float(t["payout"]) for t in tickets])
    profit_ticket = payout_ticket - stake
    profit_main_shadow = np.where(main_hit, stake * o_main, 0.0) - stake
    profit_pair_shadow = np.where(pair_hit, stake * o_pair, 0.0) - stake
    interaction = (
        stake * o_main * o_pair * (main_hit & pair_hit).astype(float)
        - stake * o_main * main_hit.astype(float)
        - stake * o_pair * pair_hit.astype(float)
        + stake
    )
    # D5 分解恒等式逐票断言（两种写法互证 + 对账）
    assert np.max(np.abs(interaction - (profit_ticket - profit_main_shadow - profit_pair_shadow))) < 1e-9, (
        "归因分解恒等式失败"
    )

    def _acct(profits: np.ndarray, label: str, hits: int) -> dict[str, Any]:
        return {
            "face": label,
            "tickets": n,
            "hits": hits,
            "stake_total": float(stake.sum()),
            "profit_total": float(profits.sum()),
            "roi_point": float(profits.sum() / stake.sum()),
            "week_cluster_ci": _cluster_bootstrap(weeks, stake, profits, BOOT_SEED),
            "bet_ci": _bet_bootstrap(stake, profits, BOOT_SEED),
        }

    whole_acct = _acct(profit_ticket, "整票账（实际可售结构结算）", int((payout_ticket > 0).sum()))
    main_acct = _acct(
        profit_main_shadow, "主腿影子账（单独结算；无单关资格仅归因不作可执行）", int(main_hit.sum())
    )
    pair_acct = _acct(profit_pair_shadow, "配腿影子账（机械配腿单独结算）", int(pair_hit.sum()))
    inter_acct = _acct(
        interaction, "串联结构项（相关性+双重抽水结构；分解恒等式逐票闭合）", int((main_hit & pair_hit).sum())
    )
    _assert_ci(
        whole_acct["week_cluster_ci"],
        readings01["dual_denominators"]["A_full_candidate_face"]["companion_reading"]["week_cluster_ci"],
        "整票账对 01 A 伴随面钉值",
    )

    # ---- 可售时点信息消失账：同线同格 kickoff 视界末笔价影子
    ko_price: list[float] = []
    ko_status: dict[str, int] = {"missing_tick": 0, "line_changed": 0, "comparable": 0}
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
            ko_price.append(float("nan"))
            continue
        last = valid[-1]
        if float(last.goal_line) != float(s2["last_line"]):
            ko_status["line_changed"] += 1
            ko_price.append(float("nan"))
            continue
        ko_status["comparable"] += 1
        ko_price.append(
            float((last.odds_h, last.odds_d, last.odds_a)[_HAD_CELLS.index(str(t["cell"]))])
        )
    ko_arr = np.array(ko_price)
    comp = ~np.isnan(ko_arr)
    profit_main_kick = np.where(
        main_hit[comp], stake[comp] * ko_arr[comp], 0.0
    ) - stake[comp]
    kick_acct = {
        "face": "主腿影子账·kickoff 视界末笔价（同线同格才可比）",
        "tickets": int(comp.sum()),
        "exclusions": ko_status,
        "roi_point": float(profit_main_kick.sum() / stake[comp].sum()),
        "week_cluster_ci": _cluster_bootstrap(
            weeks[comp], stake[comp], profit_main_kick, BOOT_SEED
        ),
        "bet_ci": _bet_bootstrap(stake[comp], profit_main_kick, BOOT_SEED),
        "price_drift_median": float(np.median(ko_arr[comp] / o_main[comp] - 1.0)),
        "price_drift_mean": float(np.mean(ko_arr[comp] / o_main[comp] - 1.0)),
    }
    # 模型 EV 衰减（同选择同模型概率，价换 kickoff）
    ev_stop = np.array([float(t["ev_ticket"]) for t in tickets])
    q_pair = np.array([float(t["pair_q"]) for t in tickets])
    p_main = np.array([float(t["p_main"]) for t in tickets])
    ev_kick = np.where(
        comp,
        p_main * q_pair * np.nan_to_num(ko_arr, nan=1.0) * o_pair - 1.0,
        np.nan,
    )
    ev_decay = {
        "ev_ticket_stop_mean": float(ev_stop.mean()),
        "ev_ticket_kickoff_mean_comparable": float(np.nanmean(ev_kick)),
        "note": "同选择同模型概率，主腿价换 kickoff 视界末笔（可比子集）",
    }

    # ---- 税与集中度
    _, tax_acct = _apply_tax(tickets, payout_ticket)
    week_profit: dict[str, float] = {}
    week_stake: dict[str, float] = {}
    for w, p, s in zip(weeks, profit_ticket, stake, strict=True):
        week_profit[w] = week_profit.get(w, 0.0) + float(p)
        week_stake[w] = week_stake.get(w, 0.0) + float(s)
    neg_weeks = {w: v for w, v in week_profit.items() if v < 0}
    worst5 = sorted(week_profit.items(), key=lambda kv: kv[1])[:5]
    total_loss = float(-profit_ticket.sum())
    pair_counts = Counter(str(t["pair_mid"]) for t in tickets)
    restored_mask = np.array([not bool(t["in_old_face"]) for t in tickets])
    cell_counts = Counter(str(t["cell"]) for t in tickets)
    concentration = {
        "weeks": len(week_profit),
        "loss_weeks": len(neg_weeks),
        "worst5_weeks": [
            {"week": w, "profit": round(v, 2), "share_of_total_loss": round(-v / total_loss, 4)}
            for w, v in worst5
        ],
        "worst5_share_of_total_loss": round(sum(-v for _, v in worst5) / total_loss, 4),
        "restored_subset": {
            "tickets": int(restored_mask.sum()),
            "loss_share_of_total": round(
                float(-profit_ticket[restored_mask].sum()) / total_loss, 4
            ),
            "cell_mix": dict(Counter(str(t["cell"]) for t in tickets if not t["in_old_face"])),
        },
        "pair_legs": {
            "distinct_pair_mids": len(pair_counts),
            "max_tickets_on_one_pair": int(pair_counts.most_common(1)[0][1]),
            "top5_pair_ticket_share": round(
                sum(c for _, c in pair_counts.most_common(5)) / n, 4
            ),
        },
        "main_cell_mix": dict(cell_counts),
        "tax": tax_acct | {"note": "2 元整注构造性不触发（结构性非税失败）"},
    }

    # ---- 失败分层（描述性判读；D6 纪律）
    gap_whole_minus_main = whole_acct["roi_point"] - main_acct["roi_point"]
    layers = {
        "L1_main_leg_no_edge": {
            "main_shadow_roi": main_acct["roi_point"],
            "ci": main_acct["week_cluster_ci"],
            "reading": (
                "主腿影子账单独结算即深负 ⇒ 主腿无优势层成立"
                if main_acct["week_cluster_ci"]["ci_hi"] <= 0
                else "主腿影子账 CI 跨零/为正 ⇒ 主腿层未识别或有残值（如实报）"
            ),
        },
        "L2_edge_vs_pair_vig": {
            "whole_minus_main_pp": round(gap_whole_minus_main * 100, 2),
            "pair_shadow_roi": pair_acct["roi_point"],
            "structure_term_roi": inter_acct["roi_point"],
            "note": (
                "整票−主腿影子=配腿+串联结构代价；配腿影子≈had 热门抽水读数、"
                "串联结构项=相关性+双抽水结构差"
            ),
        },
        "L3_info_disappears_at_sale_time": {
            "kickoff_minus_stop_roi_pp": round(
                (kick_acct["roi_point"] - main_acct["roi_point"]) * 100, 2
            ),
            "kick_roi": kick_acct["roi_point"],
            "ev_decay": ev_decay,
            "price_drift_median": kick_acct["price_drift_median"],
        },
        "L4_tax_and_concentration": concentration,
    }

    readings = {
        "built_at": now_iso(),
        "stage": "attribute",
        "ticket": "edge-correct/02-e69-rerun-power 读数三（审查方向二A）",
        "prereg_appendix_commit": prereg_commit(),
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "seeds": {"bootstrap": BOOT_SEED, "B": BOOT_B},
        "three_accounts": {
            "main_leg_shadow": main_acct,
            "whole_ticket": whole_acct,
            "pair_leg_shadow": pair_acct,
            "structure_term": inter_acct,
            "identity_check": "PASS（整票利润=主腿影子+配腿影子+串联结构项，逐票 |Δ|<1e-9）",
        },
        "kickoff_horizon_account": kick_acct,
        "failure_layers": layers,
    }
    ATTR_JSON.write_text(
        json.dumps(readings, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(
        f"[attribute] 三账：主腿影子 {main_acct['roi_point']:+.2%} / 整票 "
        f"{whole_acct['roi_point']:+.2%} / 配腿影子 {pair_acct['roi_point']:+.2%} /"
        f" 串联结构 {inter_acct['roi_point']:+.2%}；kickoff 影子 "
        f"{kick_acct['roi_point']:+.2%}（{time.time() - t0:.0f}s）"
    )


# --------------------------------------------------------------- stage: report


def stage_report() -> None:
    """02-e69-power.md（三读数报告）。"""
    rr = json.loads(REREAD_JSON.read_text(encoding="utf-8"))
    pw = json.loads(POWER_JSON.read_text(encoding="utf-8"))
    at = json.loads(ATTR_JSON.read_text(encoding="utf-8"))
    # 产码身份链断言（票 02 correctness 批修 F1①）：三 stage JSON 须出自同一版
    # 脚本——中间改脚本（stage 间落盘不同 sha16）在渲染前 fail-loud 拒报。
    stage_hashes = {
        REREAD_JSON.name: str(rr["script_sha256_16"]),
        POWER_JSON.name: str(pw["script_sha256_16"]),
        ATTR_JSON.name: str(at["script_sha256_16"]),
    }
    if len(set(stage_hashes.values())) != 1:
        raise SystemExit(
            "[STOP] 产码身份链断裂：三 stage JSON 的 script_sha256_16 不一致（"
            + " / ".join(f"{k}={v}" for k, v in stage_hashes.items())
            + "）——中间改脚本须整链重跑后再渲染（F1 防复发断言）"
        )
    sub = rr["subsidy_reread"]

    def _face_line(acct: dict[str, Any], name: str) -> str:
        ci = acct["market_anchor_week_cluster_ci"]
        return (
            f"- {name}：{acct['rows']} 行（结算 {acct['settled']}）；平格实证 "
            f"{acct['empirical_freq_hda'][1]:.4f} vs 隐含 {acct['market_implied_mean_hda'][1]:.4f}"
            f"（补贴 {acct['draw_subsidy_pp']:+.2f}pp）；平价 {acct['flat_parity_mean']:.2%}；"
            f"市场锚 {ci['point']:.2%} CI [{ci['ci_lo']:.2%}, {ci['ci_hi']:.2%}]；"
            f"热门选择增益 {acct['favorite_selection_gain_pp']:+.2f}pp"
        )

    delta_lines = []
    for key, blk in pw["deltas"].items():
        delta_lines.append(
            f"- δ={blk['delta_main_leg']:.2%}（{blk['whole_ticket_ev_label']}）："
            f"支(i) {blk['power_branch_i']:.1%} / 支(ii) {blk['branch_ii']:.1%} /"
            f" 支(iii) {blk['branch_iii']:.1%}；roi_point_mean {blk['roi_point_mean']:+.2%}；"
            f"达成整票 EV {blk['achieved_whole_ticket_ev_mean']:+.2%}"
            f"（1.13 锚 {blk['whole_ticket_ev_1_13_anchor']:+.2%}；"
            f"clip {blk['p_star_clip_tickets']} 票）"
        )
    ta = at["three_accounts"]
    lines = [
        "# 02 E-69 重读消费 + 整票口径功效 + 主腿归因——读数报告",
        "",
        "- 票：edge-correct 票 02（输入面=票 01 修复后工件；prereg §9 附录"
        f" @{rr['prereg_appendix_commit'][:12]} 冻结先于 run）",
        f"- 执行：{rr['built_at']}；机器账=02-reread.json / 02-power.json / "
        "02-attribution.json（种子固定可复算）",
        "- 判读词纪律（随票预冻结）：区间跨零=未识别；不外推 E-56 全部用途；"
        "不外推关闭该消费方式（待人裁按读数落账后再裁）",
        "",
        "## 1 读数一 · 双分母消费 +「让球平补贴热门」重判",
        "",
        "### 1.1 双分母 ROI/周簇（票 01 一读不回头消费；本票复算逐位对钉值）",
        "",
        "- A 完整候选面 3,561 票：税后周簇 ROI −23.59% CI [−30.16%, −17.02%]",
        "- B 旧过滤面 3,128 票：−13.01% CI [−20.33%, −5.50%]",
        "- 恢复行走盘子集 433 票：0 中奖（−100%）",
        "",
        "### 1.2 补贴账四面（empirical vs implied 同窗同结算）",
        "",
        _face_line(sub["O_old_window_reproduced"], "O 旧窗（旧过滤面+旧时钟价；对冻结件钉值逐位复现 ✓）"),
        _face_line(sub["A_prime_full_fixed_face"], "A' 修复后完整候选面（t_stop 价）"),
        _face_line(sub["B_prime_fixed_cap_old_keys"], "B' 修复面∩旧键集（t_stop 价）"),
        _face_line(sub["A_minus_B_restored_rows"], "A'−B' 恢复行子账"),
        "- 分解：价格视界效应（O→B'）+行集效应（B'→A'，平格频移 "
        f"{sub['rowset_draw_freq_shift_pp']:+.2f}pp vs 审查算术反例 ~1.79pp）",
        f"- 重判：**{sub['verdict']}**；热门选择增益 O {sub['favorite_gain']['O']:+.2f}pp → "
        f"A' {sub['favorite_gain']['A_prime']:+.2f}pp / B' {sub['favorite_gain']['B_prime']:+.2f}pp",
        "",
        "## 2 读数二 · 整票口径注入功效（prereg §9；500 sim×δ）",
        "",
        *delta_lines,
        "- 主腿口径对照：δ=0 与 δ=3% 行=旧 §5 命名对同批结果的重消费"
        "（主腿 +3% ⇒ 整票 EV −8.85%）；误放率锚=δ=0 档支(i) 占比",
        f"- 配腿 booksum：均值 {pw['pair_booksum']['mean']:.4f}（1.13 锚的实测对账）",
        "- 自检门（D3 fail-loud）：边际 z 门/共享结果断言/CRN 单调/EV 换算恒等式"
        "/bootstrap 向量化对账全过",
        "",
        "## 3 读数三 · 主腿收益归因（同一批主腿选择，三账并列）",
        "",
        f"- 主腿影子账（单独结算，无单关资格仅归因）：{ta['main_leg_shadow']['roi_point']:+.2%}"
        f" CI [{ta['main_leg_shadow']['week_cluster_ci']['ci_lo']:.2%},"
        f" {ta['main_leg_shadow']['week_cluster_ci']['ci_hi']:.2%}]"
        f"（中奖 {ta['main_leg_shadow']['hits']}/{ta['main_leg_shadow']['tickets']}）",
        f"- 整票账（实际可售结构）：{ta['whole_ticket']['roi_point']:+.2%}"
        f" CI [{ta['whole_ticket']['week_cluster_ci']['ci_lo']:.2%},"
        f" {ta['whole_ticket']['week_cluster_ci']['ci_hi']:.2%}]",
        f"- 配腿影子账：{ta['pair_leg_shadow']['roi_point']:+.2%}；串联结构项："
        f"{ta['structure_term']['roi_point']:+.2%}（分解恒等式逐票闭合 ✓）",
        f"- kickoff 视界价影子（同线同格 {at['kickoff_horizon_account']['tickets']} 票，"
        f"异线/缺笔剔 {at['kickoff_horizon_account']['exclusions']}）："
        f"{at['kickoff_horizon_account']['roi_point']:+.2%}"
        f"（价漂移中位 {at['kickoff_horizon_account']['price_drift_median']:+.2%}）",
        f"- 失败分层：L1 主腿 {json.dumps(at['failure_layers']['L1_main_leg_no_edge']['reading'], ensure_ascii=False)}；"
        f"L2 整票−主腿 {at['failure_layers']['L2_edge_vs_pair_vig']['whole_minus_main_pp']:+.2f}pp"
        f"（配腿影子 {at['failure_layers']['L2_edge_vs_pair_vig']['pair_shadow_roi']:+.2%}）；"
        f"L3 kickoff−t_stop {at['failure_layers']['L3_info_disappears_at_sale_time']['kickoff_minus_stop_roi_pp']:+.2f}pp；"
        "L4 税=结构性 0 触发",
        f"- 集中度：最差 5 周损失份额 {at['failure_layers']['L4_tax_and_concentration']['worst5_share_of_total_loss']:.1%}；"
        f"恢复行损失份额 {at['failure_layers']['L4_tax_and_concentration']['restored_subset']['loss_share_of_total']:.1%}；"
        f"配腿场集中 top5 份额 {at['failure_layers']['L4_tax_and_concentration']['pair_legs']['top5_pair_ticket_share']:.1%}",
        "",
        "## 4 边界与移交",
        "",
        "- 待人裁：重读后预注册可售政策收益上界仍 ≤0（A 面 CI 上界 −17.02%≤0），"
        "是否关闭该消费方式——按读数落账后再裁（本票不外推关闭）",
        "- E-56 用途不外推：本票读数只覆盖该消费方式（机械配腿 2 串 1+EV≥+3% 门）",
        "- 功效结论改名谱系：旧「主腿注入零功效」→ 票 01 注记失效 → 本票整票口径重做",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sayln(f"[report] → {REPORT_MD}")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=("subsidy", "power", "attribute", "report"),
        required=True,
    )
    args = parser.parse_args()
    sayln(f"=== 票 02 E-69 三读数 · stage={args.stage} · {now_iso()} ===")
    sayln(f"[env] repo={REPO} main_repo={MAIN_REPO} research_db={RESEARCH_DB}")
    if args.stage == "subsidy":
        stage_subsidy()
    elif args.stage == "power":
        stage_power()
    elif args.stage == "attribute":
        stage_attribute()
    else:
        stage_report()


if __name__ == "__main__":
    main()
