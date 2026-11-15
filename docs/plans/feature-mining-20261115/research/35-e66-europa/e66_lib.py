#!/usr/bin/env python3
"""票 35 · E-66 欧罗巴超额遮蔽格假设——共享库（prereg-32 逐字执行的读侧）。

规格=冻结预注册 ``research/35-e66-europa-shade-prereg.md``（2026-11-15 协调者
冻结）：「假设：JC 对欧罗巴杯 [1.0,2.0) 赔率带存在系统性超额遮蔽（E-62 实测
2.74-2.81pp，越 E-48 OO-EPC 2.50pp 参照带）——遮蔽方向（压低某腿）是否被赛
果惩罚。判据：遮蔽方向的反向腿（fade the shade）在 JC 实际赔率下扣 13% 抽水
的历史 EV，逐格（两赔率带×两腿）Bootstrap CI；m_full=4 BH。判决词两向：任一
格扣抽水后 EV CI 下界>0（adj≤0.05）⇒『遮蔽格剥削候选』转 CLV 验证；全阴⇒
『超额遮蔽=定价风格非可剥削』归档留门（重开=遮蔽幅度变化）。σ_pub 半机械
红线（E-23）+份额代理红线（E-25）随行；一读不回头。」

零协议改动；冻结协议未显式钉死处按 E-62/E-64 先例以「实现层约定」逐一备案
（共八条，随报告落账）：

1. **数据面=E-62 had 臂原样重建**：本 worktree ``book-close-align --full``
   +``jc-srct-identity --full`` 重建票 05/06 面（金值复现门在前），JC 官方价
   +sharp 共识=``e62_lib`` 同函数同源直用（bit-exact 口径复用：devig_simple/
   vig_shape_band/median_plain/odds_band/sign）。hhad/ttg 臂不消费（prereg
   候选格=had 胜平负带格）；**池面不消费**——E-25 红线只随行标注，E-62 池列
   （pool_n/pool_bias）不在本票复现门内（池无关字段全门覆盖）。
2. **两腿=主胜/客胜**：[1.0,2.0) 带只含球队腿（平局腿收盘价落入该带计数入
   覆盖账、不入格——预期 0，如实留痕）；格=(赔率带∈{[1.0,1.5),[1.5,2.0)})×
   (带内腿=主/客)。
3. **遮蔽方向=E-62 冻结读数，先验钉死**：E-62 两带 shade_dir=+1（带内腿
   隐含被 JC 相对 sharp 抬高=赔率压低）。**fade=对侧球队胜腿**按 JC 实际
   收盘赔率下注（带内主队腿被遮 ⇒ 押客胜；带内客队腿被遮 ⇒ 押主胜）。
   逐格实测 tilt 只作注记并排（禁跑后再定向——forking paths 防线；方向取
   自 E-62 已落账读数，非本票重估）。
4. **扣 13% 抽水=按 JC 实际赔率结算**：单位注实现净值 EV_i=o_fade·I(赢)−1
   （总账 2026-11-12 人裁「实际竞彩 SP 的 op−1 已含水钱，读数不重复扣一次
   抽水」；E-64 备案 8 同款同引）。
5. **Bootstrap**：B=10,000、seed=20261115 全局单 Generator、格按 ``sorted()``
   字典序（band 升序、腿名字母序 away<home）遍历=确定性金值可复现
   （E-64 备案 9 同则）；95% percentile CI（双侧 2.5/97.5）+单侧 add-one
   p=(1+#{均值≤0})/(B+1)；按场聚类 bootstrap=敏感性臂（非门，E-64 cluster
   同则——本票逐格逐场≤1 注，聚类臂应≈主臂，如实并排）。
6. **BH**：m_full=4，空格 p=1.0 占位（E-48/multiple_testing 同约定，占位
   垫底不改真实候选秩次）；raw p 与 adj p 双报；门=CI95 下界>0 ∧ adj≤0.05
   （repo EV 门双侧 5% 惯例）。
7. **判决词两向照 prereg 逐字**：任一格过双门 ⇒「遮蔽格剥削候选」转 CLV
   验证；全阴 ⇒「超额遮蔽=定价风格非可剥削」归档留门（重开=遮蔽幅度变化）。
8. **下注面只测不押**（零真实下注零下注主张）；一读不回头（01 门+面盲于
   赛果判据面，02 唯一一次读数）；主库零写入（corpus 只读、研究库 worktree
   本地重建、产物落 worktree ``.scratch/fm35-out/``）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np

# e62_lib 同源直用（bit-exact 口径复用，备案 1）——票 29 tracked 脚本
_E62_DIR = Path(__file__).resolve().parents[1] / "29-e62-maps"
if str(_E62_DIR) not in sys.path:
    sys.path.insert(0, str(_E62_DIR))

import e62_lib as E62  # noqa: E402

# ---------------------------------------------------------------- 冻结常量

LEAGUE = "欧罗巴杯"
#: 候选格赔率带（prereg：[1.0,1.5) 与 [1.5,2.0) 两带——e62_lib 带序 0/1）
CANDIDATE_BANDS: tuple[int, ...] = (0, 1)
#: 两腿（备案 2）：主胜=0 / 客胜=2（had 三向 [h,d,a]）
SHADE_LEGS: tuple[str, ...] = ("home", "away")
LEG_INDEX: dict[str, int] = {"home": 0, "away": 2}

#: E-62 冻结遮蔽方向（备案 3）：两带 shade_dir=+1（带内腿隐含被抬高）
E62_SHADE_DIR: dict[int, int] = {0: 1, 1: 1}

BOOTSTRAP_B = 10_000
BOOTSTRAP_SEED = 20261115
M_FULL = 4
ALPHA = 0.05

# —— E-62 金值（票 29 机器账 29-e62-maps-machine.json / 报告 29-e62-maps.md） ——

#: 欧罗巴杯 map② 两格（池无关字段；mean_* 单位 pp）
E62_GOLD_EUROPA_CELLS: dict[int, dict[str, float]] = {
    0: {
        "n": 503,
        "mean_tilt_pp": 1.6592375291744754,
        "mean_abs_gap_pp": 2.8060136743802726,
        "mean_vig_band_pp": 4.695099511964124,
        "shade_dir": 1,
    },
    1: {
        "n": 495,
        "mean_tilt_pp": 1.4063725938461842,
        "mean_abs_gap_pp": 2.742185832324742,
        "mean_vig_band_pp": 2.4249877490654215,
        "shade_dir": 1,
    },
}
#: E-62 had 面全局金值（票 29 报告 ① 覆盖账）
E62_GOLD_FACE = {
    "bridge_linked": 29_943,
    "sharp_had_sids": 43_743,
    "sharp_top8_rows": 349_622,
    "jc_had_close_matches": 28_326,
    "had_rows": 23_768,
    "had_drop_sharp_missing": 4_558,
    "had_obs": 71_304,
}
#: 票 05/06 面金值（E-52/E-56/E-59/E-62/E-65 复现链同值）
GOLD_BOOK_CLOSE_ROWS = 8_470_926
GOLD_INVALID_ODDS_ROWS = 64
GOLD_EQUAL_KICKOFF_PAIRS = 20_941
GOLD_COVERAGE_MIN = 0.987


# ---------------------------------------------------------------- 纯函数（判据侧）


def fade_leg(shaded_leg: str) -> str:
    """对侧腿（备案 3）：带内主胜 ⇒ fade 客胜；带内客胜 ⇒ fade 主胜。"""
    return "away" if shaded_leg == "home" else "home"


def outcome_index(home_goals: int, away_goals: int) -> int:
    """赛果腿序（had [h,d,a]）——fixture_universe 比分（源T 权威，E-64 备案 10 同则）。"""
    if home_goals > away_goals:
        return 0
    if home_goals == away_goals:
        return 1
    return 2


def realized_ev(odds_fade: float, fade_leg_name: str, home_goals: int, away_goals: int) -> float:
    """单位注实现净值（备案 4：扣 13% 抽水=按 JC 实际赔率结算，不重复扣）。"""
    return (
        odds_fade - 1.0
        if outcome_index(home_goals, away_goals) == LEG_INDEX[fade_leg_name]
        else -1.0
    )


def cell_key(band: int, shaded_leg: str) -> tuple[int, str]:
    """格键（赔率带序×带内腿）——``sorted()`` 字典序=band 升序、腿名字母序（备案 5 定序）。"""
    return (band, shaded_leg)


def cell_label(band: int, shaded_leg: str) -> str:
    """格显示名。"""
    return f"{E62.BAND_LABELS[band]}|{('主胜遮' if shaded_leg == 'home' else '客胜遮')}"


def bootstrap_cell(
    evs: np.ndarray,
    *,
    rng: np.random.Generator,
    b: int = BOOTSTRAP_B,
) -> dict[str, float]:
    """格 bootstrap：均值、95% percentile CI、单侧 add-one p、t 统计量（备案 5）。

    E-64 ``bootstrap_cell`` 同式同则（逐注重抽、percentile CI、add-one p）。
    """
    n = int(evs.size)
    if n == 0:
        return {"n": 0, "ev_mean": float("nan")}
    mean = float(evs.mean())
    draws = rng.choice(evs, size=(b, n), replace=True).mean(axis=1)
    lo95, hi95 = np.percentile(draws, [2.5, 97.5])
    n_nonpos = int((draws <= 0.0).sum())
    p_one = (1 + n_nonpos) / (b + 1)
    se = float(evs.std(ddof=1)) / np.sqrt(n) if n > 1 else float("nan")
    t_stat = mean / se if se and np.isfinite(se) and se > 0 else float("nan")
    return {
        "n": n,
        "ev_mean": mean,
        "ci95_lo": float(lo95),
        "ci95_hi": float(hi95),
        "p_one_sided_boot": p_one,
        "t_stat": t_stat,
    }


def cluster_bootstrap_cell(
    evs: np.ndarray,
    sids: np.ndarray,
    *,
    rng: np.random.Generator,
    b: int = BOOTSTRAP_B,
) -> dict[str, float]:
    """按场聚类 bootstrap（敏感性臂非门，备案 5；E-64 cluster 同式）。"""
    uniq, inv = np.unique(sids, return_inverse=True)
    m = int(uniq.size)
    n = int(evs.size)
    if n == 0 or m == 0:
        return {"n": 0, "n_matches": 0, "ev_mean": float("nan"), "ci95_lo": float("nan"), "ci95_hi": float("nan")}
    counts = np.bincount(inv, minlength=m).astype(np.float64)
    sums = np.bincount(inv, weights=evs, minlength=m)
    picks = rng.integers(0, m, size=(b, m))
    means = sums[picks].sum(axis=1) / counts[picks].sum(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return {
        "n": n,
        "n_matches": m,
        "ev_mean": float(evs.mean()),
        "ci95_lo": float(lo),
        "ci95_hi": float(hi),
    }


def bh_adjusted_p(pairs: list[tuple[str, float]]) -> dict[str, float]:
    """BH step-up（E-64 库内同式=evaluation.multiple_testing 同式；金值测试钉）。"""
    m = len(pairs)
    if not m:
        return {}
    ranked = sorted(pairs, key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m, 0, -1):
        key, p = ranked[i - 1]
        running = min(running, 1.0, p * m / i)
        adj[key] = running
    return adj


def verdict_from_cells(cells: dict[tuple[int, str], dict[str, Any]]) -> dict[str, Any]:
    """判决词两向（prereg-32 逐字，备案 7）。

    BH 族=传入全四格（空格 p=1.0 占位——m_full=4 占位形态，E-48/
    multiple_testing 同约定）；门=CI95 下界>0 ∧ BH adj≤0.05。
    """
    pairs = [
        (
            cell_label(*k),
            s["p_one_sided_boot"] if s.get("n", 0) > 0 else 1.0,
        )
        for k, s in cells.items()
    ]
    adj = bh_adjusted_p(pairs) if pairs else {}
    winners: list[str] = []
    for k, s in cells.items():
        if s.get("n", 0) == 0:
            continue
        label = cell_label(*k)
        ci_lo = s.get("ci95_lo")
        if ci_lo is not None and ci_lo > 0.0 and adj.get(label, 1.0) <= ALPHA:
            winners.append(label)
    if winners:
        word = "遮蔽格剥削候选（转 CLV 验证票）"
    else:
        word = "超额遮蔽=定价风格非可剥削，归档留门（重开=遮蔽幅度变化）"
    return {"verdict": word, "winners": winners, "adj_p": adj}
