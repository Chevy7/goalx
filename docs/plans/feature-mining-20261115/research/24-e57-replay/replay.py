#!/usr/bin/env python3
"""票 24（feature-mining）· E-57 球员画像族——冻结协议单次历史回放分析脚本。

圣经（逐字执行、零协议改动）：prereg
``docs/plans/feature-mining-20261115/research/21-player-profile-prereg-draft.md``
§0–§6 + §8 冻结裁决（2026-11-15，五项全照推荐）。本脚本是冻结设计的
实现；判据/门槛/窗口零改动，任何与 §1–§6 的偏差=立即停止上报。

执行序（§6 fail-loud 复现门为读数前置）：

1. 复现门四件：①快照冻结基准逐位复现（player_valuations 656,301 /
   appearances 1,894,350 / games 88,958 / game_lineups 3,179,016——
   migrations v4 冻结基准注记+``tm_snap_runs`` validated 台账）；②桥账钉值
   复现（``tm_player_bridge_runs.account``——票 08 验收面：links 12,343 /
   queue 5,423 / 弱段 918〔tier1 305/tier3 337/cups 252/tier2 24〕/
   dob_verified=1 4,142）；③XI 面计数（corpus 全 XI 19,044 / 全联赛
   38,765——lineup-edge 票 01 审计口径）；④恒等式内检（#31：逐场 Σπ≡1；
   链接 UNIQUE(tm_player_id) 断言；XI 两侧各 ≥11）。不复现=立即停止上报。
2. 覆盖账（§3.1 判读前置件）：两翼窗×联赛逐格 n、桥接率 tier 分布（引用
   票 08 验收账）、as-of 身价/产出可得率、产率分钟门槛淘汰率、未链 pid
   因果分布；tier2 英冠结构性剔除判读面（§1 tier 纪律）。σ_d 历史面一次性
   功效补齐（§3.2/§8-③ 放行——只入功效不入判据）。
3. H-P1（身价轴）/H-P2（统计轴）单次历史回放（m_full=2，BH 族内 q=0.05，
   单侧改善 α=0.05；H-P3 年龄/位置零门描述随行）；一读不回头（§8-⑤）。
4. 轨迹持久化（#35）：XI×as-of 特征+基线+log-loss 差逐场落盘（JSONL）。

实现约定备案（prereg 显式未钉死处的选择，逐条；均不动门槛/窗口/判据）：

1. **仪器**=E-40 通用仪器（§2 复用授权）：p̂=softmax(log q+g(z))，
   g_k=Σ_f β_{f,k}·z_f（Σ_k β_{f,k}=0 约束参数化）；MAP=L2 岭罚
   （β~N(0,τ²)）L-BFGS 解（fit_route_a.fit_map 逐字移植）。τ 网格
   {0.05,0.10,0.20}（§2 写死）。
2. **τ 选择+出预测零前视**：28 日折网格锚定判读面首场（kickoff 升序），
   逐折 train=kickoff 严格早于折点（expanding，跨翼窗跨死区）、eval=折后
   28 日段；三 τ 全跑同一网格，逐场合并 mean log-loss 最小者=τ*（并列取
   更小 τ——E-40 备案同款）；τ* 折内出预测即读数面（每折只见过去=零
   peeking；τ 超参由 CV 承担不乘族分母——§4 E-40 先例）。首折 train 空
   =warmup 弃用（计数落账）。标准化器=各折训练面拟合（缺失→0=贡献置零，
   E-40 §1.3 约定）。
3. **翼窗拼接**=一个判读面（左 1718+1819+右 2425+2526 按 kickoff 全序；
   死区 2019-24 不入面入边界清单）。翼窗/联赛分层=敏感性臂不入分母（§4）。
4. **as-of 折叠（§1 口径红线）**：D=（kickoff 北京墙钟−12h）的日历日；
   身价取 ``player_valuations.date ≤ D`` 的末值；产出聚合
   ``appearances.date < D``（严格）。季内窗=当季 7 月 1 日起（日历律，
   season 标签推起始年）；90 日窗=[D−90, D)。分钟门槛 450=窗口内 as-of
   分钟 ≥450 该员才入该窗产率（防小样本噪声；淘汰率入覆盖账）。
5. **XI 聚合缺员**：特征级缺失→标准化后 0（E-40 约定，见 2）；供给门槛
   （§4）=全 XI+基线共识可得+XI 内 ≥1 条 ``tm_player_links`` 链接行
   （「全 XI 场×链接行」的最小机械读法）；队列六因行不进判读面（§1
   红线——pid 只经 ``tm_player_links`` 消费）。
6. **基线共识**（§1 基线锚+09 §8-6 定标）：top-8 书（票 05 验收切片同集）
   1x2 收盘价，场内 odds>1.0 有效书 ≥5；逐向取中位价→去水（简单归一主锚
   +Shin 敏感性臂，E-45 式双读）。
7. **H-P3 零门描述**（§2）：两翼窗描述表+结构变量与 log-loss 差的横断面
   Pearson r（95% CI 随报；零晋升门零 p 判读、不进三窗）。
8. **读数保护**：``--read`` 产读数落盘（已存在即拒绝覆盖，一读不回头）；
   ``--smoke``=门前装配冒烟（tiny 切片、零读数落盘、零读数打印）。

用法：``uv run python docs/plans/feature-mining-20261115/research/24-e57-replay/replay.py
--stage smoke|read [--db data/goalx-research-fm24.db]
[--corpus-root ~/goalx-data] [--reports-dir docs/plans/feature-mining-20261115/reports]``
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy import stats
from scipy.optimize import minimize

_REPO_ROOT = Path(__file__).resolve().parents[5]
_SRC = _REPO_ROOT / "apps" / "backend" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from goalx_backend.config import get_settings  # noqa: E402
from goalx_backend.data import close_alignment as ca  # noqa: E402
from goalx_backend.data import tm_player_identity as tpi  # noqa: E402

# ---------------------------------------------------------------------------
# 冻结常量（prereg §1–§5 逐字；不得调整）
# ---------------------------------------------------------------------------

#: 两翼窗（§1 口径红线）：左 1718–1819（票 05 面满季 1718 起）、右 2425–2526
#: （2627 进行季排除）；死区 2019-24=结构性断供入边界清单
LEFT_SEASONS: tuple[str, ...] = ("2017-18", "2018-19")
RIGHT_SEASONS: tuple[str, ...] = ("2024-25", "2025-26")
WING_SEASONS = {"left": LEFT_SEASONS, "right": RIGHT_SEASONS}
ALL_WING_SEASONS: tuple[str, ...] = LEFT_SEASONS + RIGHT_SEASONS

#: tier2 英冠=结构性零链，剔除判读面（§1 tier 纪律/§8-②）
TIER2_LEAGUE = "英冠"

#: 供给门槛（§4 三强制字段逐字）
CONSENSUS_MIN_BOOKS = 5  # 基线共识可得：odds>1.0+≥5 书
MINUS12_HOURS = timedelta(hours=12)  # PIT as-of 红线（§1）
MINUTES_GATE = 450.0  # 产率分钟门槛（§8-④ 冻结）
N_FLOOR = 200  # 假设级 n≥200（E-32 地板）
WINDOW_90D_DAYS = 90  # 滚动双窗之 90 日窗（§8-④）
SEASON_START_MONTH, SEASON_START_DAY = 7, 1  # 季内窗日历律（备案 §4）

#: 检验族（§4）：m_full=2、单侧 α=0.05、BH 族内 q=0.05
M_FULL = 2
ALPHA = 0.05
MDE80_K = 2.802  # MDE₈₀ 系数（E-40/E-05 口径；=Φ⁻¹(1−0.05/2)+0.84，m_full=2 Bonferroni）
E05_REFERENCE_NATS = 0.0087  # 同族参照 E-05 Δlog-loss（§3.2 判读口径）
TAU_GRID: tuple[float, ...] = (0.05, 0.10, 0.20)  # 强收缩网格（§2 写死）
REFIT_DAYS = 28  # 28 日折网格（E-40 §1.3 同律；备案 §2）
FULL_XI_SIZE = 11  # XI 两侧 starters 各恰等 11（lineup-edge 审计口径+prereg §4 断言）
IDENT_TOL = 1e-10  # Σπ≡1 浮点容差

#: 复现门金值（§6 四件；票 08 实跑账+migrations v4 冻结基准注记+prereg §6）
GOLD_SNAPSHOT_COUNTS = {
    "player_valuations": 656_301,
    "appearances": 1_894_350,
    "games": 88_958,
    "game_lineups": 3_179_016,
}
GOLD_BRIDGE_LINKS = 12_343
GOLD_BRIDGE_QUEUE = 5_423
GOLD_BRIDGE_WEAK = 918
GOLD_BRIDGE_WEAK_BY_TIER = {"tier1": 305, "tier3": 337, "cups": 252, "tier2": 24}
GOLD_BRIDGE_DOB_VERIFIED = 4_142
#: XI 面计数（lineup-edge 票 01 审计口径=两侧 starters **恰等** 11）：
#: 全联赛 38,765=行级（sid×fetch）计数（研究 03 §六实测，本档位逐位）；
#: corpus 19,044=sid 去重口径（审计时点面）——语料 append-only 活体：2627
#: 排除季自然增长（审计 803→今 ~1,480）+非 2627 面单场 refetch 漂移
#: （审计 18,241→今 18,240），容差 ±5 内=复现（增长分解随账如实落报）
GOLD_XI_CORPUS = 19_044
GOLD_XI_2627_AUDIT = 803  # 审计时点 2627 段 ==11 计数（审计表 2026-27 行）
GOLD_XI_CORPUS_NON2627 = GOLD_XI_CORPUS - GOLD_XI_2627_AUDIT  # 18,241
GOLD_XI_CORPUS_TOL = 5
GOLD_XI_ALL = 38_765
EXCLUDED_GROWTH_SEASON = "2026-27"

#: 读数日（已赛场次自筛：kickoff 早于分析日）
ANALYSIS_DATE = datetime(2026, 11, 15)

FEATURES_HP1: tuple[str, ...] = ("mv_home", "mv_away", "mv_diff")
FEATURES_HP2: tuple[str, ...] = (
    "ga90s_home",
    "ga90s_away",
    "ga90s_diff",
    "ga90w_home",
    "ga90w_away",
    "ga90w_diff",
)
BLOCK_FEATURES = {"H-P1": FEATURES_HP1, "H-P2": FEATURES_HP2}
DIRECTIONS = ("H", "D", "A")
_DAY_MS = 86_400_000
_STREAM_BATCH = 500_000
_SHIN_BISECT_ITERS = 100


# ---------------------------------------------------------------------------
# 纯函数缝（单测面）
# ---------------------------------------------------------------------------


def devig_simple(h: float, d: float, a: float) -> tuple[float, float, float]:
    """简单归一去水（§1 基线锚主锚）。"""
    raw = (1.0 / h, 1.0 / d, 1.0 / a)
    total = sum(raw)
    return (raw[0] / total, raw[1] / total, raw[2] / total)


def shin_probs_scalar(h: float, d: float, a: float) -> tuple[float, float, float]:
    """Shin 去水（敏感性臂；run_route_a/E-45 同式——二分解 z）。"""
    raw = [1.0 / h, 1.0 / d, 1.0 / a]
    total = sum(raw)
    if total <= 1.0 + 1e-12:
        return (raw[0] / total, raw[1] / total, raw[2] / total)

    def probs_at(z: float) -> list[float]:
        return [
            (math.sqrt(z * z + 4.0 * (1.0 - z) * r * r / total) - z) / (2.0 * (1.0 - z))
            for r in raw
        ]

    lo, hi = 0.0, 0.9999
    if sum(probs_at(hi)) > 1.0:
        z = hi
    else:
        for _ in range(_SHIN_BISECT_ITERS):
            mid = (lo + hi) / 2
            if sum(probs_at(mid)) > 1.0:
                lo = mid
            else:
                hi = mid
        z = (lo + hi) / 2
    probs = probs_at(z)
    s = sum(probs)
    return (probs[0] / s, probs[1] / s, probs[2] / s)


def median_consensus(
    odds_rows: list[tuple[float, float, float]],
) -> tuple[tuple[float, float, float] | None, int]:
    """top-8 书价行 → 逐向中位价（≥5 书才可用；None=共识缺席，不冒充）。"""
    if len(odds_rows) < CONSENSUS_MIN_BOOKS:
        return None, len(odds_rows)
    med = tuple(float(np.median([r[k] for r in odds_rows])) for k in range(3))
    if any(o <= 1.0 for o in med):
        return None, len(odds_rows)
    return med, len(odds_rows)  # type: ignore[return-value]


def asof_cutoff_date(kickoff: datetime) -> datetime.date:
    """PIT 折叠截止 D=（kickoff 北京墙钟−12h）的日历日（§1；L-29 tz 契约）。"""
    return (kickoff - MINUS12_HOURS).date()


def season_start(season: str) -> datetime.date:
    """季内窗起点=当季 7 月 1 日（日历律；'2017-18'→2017-07-01）。"""
    return date(int(season[:4]), SEASON_START_MONTH, SEASON_START_DAY)


def date_int(day: str) -> int:
    """ISO 日期 → yyyymmdd 整数（窗口比较用）。"""
    return int(day[:4] + day[5:7] + day[8:10])


def player_rate(
    minutes: float, ga: float, gate: float = MINUTES_GATE
) -> float | None:
    """窗口产率（goals+assists）/90，分钟加权；窗口分钟 <门槛=None（不入产率）。"""
    if minutes < gate:
        return None
    return ga * 90.0 / minutes


@dataclass(frozen=True)
class AsofStore:
    """链接球员的 as-of 面索引（player_id 排序+逐球员日期前缀和；只读）。"""

    player_ids: np.ndarray  # 排序后去重 player_id（int64）
    val_dates: np.ndarray  # int32 yyyymmdd（与 val_slice 对齐的全局排序键）
    val_values: np.ndarray  # float64 身价（欧元）
    app_pid: np.ndarray  # int64（appearance 行主键，按 (pid, date) 排序）
    app_date: np.ndarray  # int32 yyyymmdd
    app_minutes: np.ndarray  # float64
    app_ga: np.ndarray  # float64 goals+assists
    app_csum_m: np.ndarray  # 前缀和（行 1..i）
    app_csum_ga: np.ndarray
    val_lo: np.ndarray  # 逐球员切片下界（searchsorted 于 player_ids）
    val_hi: np.ndarray
    app_lo: np.ndarray
    app_hi: np.ndarray
    dob: dict[int, str]
    position: dict[int, str]

    def valuation_asof(self, pid: int, d_cut: int) -> float | None:
        """末次 date ≤ D 的身价（无=诚实缺）。"""
        i = int(np.searchsorted(self.player_ids, pid))
        if i >= self.player_ids.size or self.player_ids[i] != pid:
            return None
        lo, hi = int(self.val_lo[i]), int(self.val_hi[i])
        j = int(np.searchsorted(self.val_dates[lo:hi], d_cut, side="right"))
        if j == 0:
            return None
        return float(self.val_values[lo + j - 1])

    def window_sums(self, pid: int, d_lo: int, d_hi: int) -> tuple[float, float]:
        """窗口 [d_lo, d_hi) 的 (Σ分钟, Σ进球+助攻)。"""
        i = int(np.searchsorted(self.player_ids, pid))
        if i >= self.player_ids.size or self.player_ids[i] != pid:
            return (0.0, 0.0)
        lo, hi = int(self.app_lo[i]), int(self.app_hi[i])
        dates = self.app_date[lo:hi]
        left = int(np.searchsorted(dates, d_lo, side="left"))
        right = int(np.searchsorted(dates, d_hi, side="left"))
        if right <= left:
            return (0.0, 0.0)
        total_m = float(self.app_csum_m[lo + right] - self.app_csum_m[lo + left])
        total_ga = float(self.app_csum_ga[lo + right] - self.app_csum_ga[lo + left])
        return total_m, total_ga


def build_asof_store(
    conn: sqlite3.Connection, linked_ids: set[int]
) -> AsofStore:
    """研究库 tm_snap_* → AsofStore（链接球员过滤；行按 (pid,date) 全序）。"""
    pid_param = ",".join(str(p) for p in sorted(linked_ids)) or "-1"
    val_rows = conn.execute(
        f"""
        SELECT CAST(player_id AS INTEGER), date, CAST(market_value_in_eur AS REAL)
        FROM tm_snap_player_valuations
        WHERE CAST(player_id AS INTEGER) IN ({pid_param})
          AND market_value_in_eur IS NOT NULL AND CAST(market_value_in_eur AS REAL) > 0
        """
    ).fetchall()
    app_rows = conn.execute(
        f"""
        SELECT CAST(player_id AS INTEGER), date, CAST(minutes_played AS REAL),
               CAST(COALESCE(goals,0) AS REAL) + CAST(COALESCE(assists,0) AS REAL)
        FROM tm_snap_appearances
        WHERE CAST(player_id AS INTEGER) IN ({pid_param})
          AND minutes_played IS NOT NULL
        """
    ).fetchall()
    dob = {
        int(r[0]): str(r[1])
        for r in conn.execute(
            f"""
            SELECT CAST(player_id AS INTEGER), date_of_birth FROM tm_snap_players
            WHERE CAST(player_id AS INTEGER) IN ({pid_param})
              AND date_of_birth IS NOT NULL AND date_of_birth != ''
            """
        )
    }
    position = {
        int(r[0]): str(r[1] or "")
        for r in conn.execute(
            f"""
            SELECT CAST(player_id AS INTEGER), position FROM tm_snap_players
            WHERE CAST(player_id AS INTEGER) IN ({pid_param})
            """
        )
    }
    val = sorted(
        (int(r[0]), date_int(str(r[1])), float(r[2])) for r in val_rows
    )
    app = sorted(
        (int(r[0]), date_int(str(r[1])), float(r[2] or 0.0), float(r[3] or 0.0))
        for r in app_rows
    )
    player_ids = np.array(sorted({v[0] for v in val} | {a[0] for a in app}), dtype=np.int64)
    val_dates = np.array([v[1] for v in val], dtype=np.int32)
    val_values = np.array([v[2] for v in val], dtype=np.float64)
    app_pid = np.array([a[0] for a in app], dtype=np.int64)
    app_date = np.array([a[1] for a in app], dtype=np.int32)
    app_minutes = np.array([a[2] for a in app], dtype=np.float64)
    app_ga = np.array([a[3] for a in app], dtype=np.float64)
    app_csum_m = np.concatenate([[0.0], np.cumsum(app_minutes)])
    app_csum_ga = np.concatenate([[0.0], np.cumsum(app_ga)])
    # 逐球员切片：valuations 按 (pid, date) 全序——按 pid 边界切
    val_pid = np.array([v[0] for v in val], dtype=np.int64)
    app_lo = np.searchsorted(app_pid, player_ids, side="left")
    app_hi = np.searchsorted(app_pid, player_ids, side="right")
    val_lo = np.searchsorted(val_pid, player_ids, side="left")
    val_hi = np.searchsorted(val_pid, player_ids, side="right")
    return AsofStore(
        player_ids=player_ids,
        val_dates=val_dates,
        val_values=val_values,
        app_pid=app_pid,
        app_date=app_date,
        app_minutes=app_minutes,
        app_ga=app_ga,
        app_csum_m=app_csum_m,
        app_csum_ga=app_csum_ga,
        val_lo=val_lo,
        val_hi=val_hi,
        app_lo=app_lo,
        app_hi=app_hi,
        dob=dob,
        position=position,
    )


# --- E-40 仪器（fit_route_a 逐字移植；单测钉 objective 数值） ---------------


def instrument_probs(q: np.ndarray, z: np.ndarray, theta: np.ndarray) -> np.ndarray:
    """p̂=softmax(log q+g(z))；g_k=Σ_f β_{f,k}·z_f（β_a=−β_h−β_d）。"""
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
    """惩罚 MLE（MAP）：NLL+Σβ²/(2τ²)（约束参数化含 β_a 链式项）。"""
    n, f = z.shape
    theta0 = np.zeros(f * 2)

    def objective(theta: np.ndarray) -> tuple[float, np.ndarray]:
        p = instrument_probs(q, z, theta)
        eps = 1e-12
        nll = -np.log(np.clip(p[np.arange(n), y], eps, None)).sum()
        b = theta.reshape(f, 2)
        beta_sum_sq = (
            (b[:, 0] ** 2).sum()
            + (b[:, 1] ** 2).sum()
            + ((b[:, 0] + b[:, 1]) ** 2).sum()
        )
        prior = beta_sum_sq / (2.0 * tau**2)
        indicator = np.zeros((n, 3))
        indicator[np.arange(n), y] = 1.0
        resid = p - indicator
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


@dataclass(frozen=True)
class Standardizer:
    """z 标准化（训练面均值/sd；缺失→0=贡献置零——E-40 §1.3 约定）。"""

    mean: dict[str, float]
    sd: dict[str, float]

    @classmethod
    def fit(
        cls, rows: list[dict[str, Any]], features: tuple[str, ...]
    ) -> Standardizer:
        stats_: dict[str, tuple[float, float]] = {}
        for name in features:
            vals = np.array(
                [r["z"][name] for r in rows if r["z"].get(name) is not None],
                dtype=float,
            )
            if vals.size < 2 or vals.std() <= 0:
                stats_[name] = (0.0, 1.0)
            else:
                stats_[name] = (float(vals.mean()), float(vals.std()))
        return cls(
            mean={k: v[0] for k, v in stats_.items()},
            sd={k: v[1] for k, v in stats_.items()},
        )

    def row_vector(
        self, row: dict[str, Any], features: tuple[str, ...]
    ) -> np.ndarray:
        return np.array(
            [
                0.0
                if row["z"].get(name) is None
                else (float(row["z"][name]) - self.mean[name]) / self.sd[name]
                for name in features
            ]
        )


def rolling_tau_pass(
    rows: list[dict[str, Any]],
    features: tuple[str, ...],
    tau: float,
    anchor_ms: int,
) -> dict[str, tuple[float, float, float]]:
    """单 τ 28 日折全跑：逐折训练（严格过去）→段内出预测（sid→三向）。"""
    out: dict[str, tuple[float, float, float]] = {}
    last_ms = max(int(r["kickoff_ms"]) for r in rows)
    point = anchor_ms
    while point <= last_ms:
        nxt = point + REFIT_DAYS * _DAY_MS
        train = [r for r in rows if int(r["kickoff_ms"]) < point]
        evals = [r for r in rows if point <= int(r["kickoff_ms"]) < nxt]
        if train and evals:
            std = Standardizer.fit(train, features)
            q = np.array([r["q"] for r in train])
            z = np.array([std.row_vector(r, features) for r in train])
            y = np.array([r["outcome"] for r in train])
            theta, ok = fit_map(q, z, y, tau)
            if not ok:
                raise RuntimeError(f"MAP 未收敛（tau={tau} 折 {point}）")
            qe = np.array([r["q"] for r in evals])
            ze = np.array([std.row_vector(r, features) for r in evals])
            p = instrument_probs(qe, ze, theta)
            for r, prob in zip(evals, p, strict=True):
                out[r["sid"]] = (float(prob[0]), float(prob[1]), float(prob[2]))
        point = nxt
    return out


def choose_tau(
    rows: list[dict[str, Any]],
    features: tuple[str, ...],
    anchor_ms: int,
) -> tuple[dict[float, float], float, dict[float, dict[str, tuple[float, float, float]]]]:
    """τ 网格逐场合并 mean log-loss（并列取更小 τ）；返回 (CV 表, τ*, 逐 τ 预测)。"""
    passes: dict[float, dict[str, tuple[float, float, float]]] = {}
    means: dict[float, float] = {}
    by_sid = {r["sid"]: r for r in rows}
    for tau in TAU_GRID:
        probs = rolling_tau_pass(rows, features, tau, anchor_ms)
        if not probs:
            continue
        losses = [
            -math.log(max(probs[sid][by_sid[sid]["outcome"]], 1e-12))
            for sid in probs
        ]
        means[tau] = float(np.mean(losses))
        passes[tau] = probs
    if not means:
        raise RuntimeError("τ CV 无 eval 损失——装配面异常")
    best = min(means, key=lambda t: (means[t], t))
    return means, best, passes


def paired_reading(prev: np.ndarray, new: np.ndarray) -> dict[str, Any]:
    """主读数统计（d=prev−new，正=改善；单侧 t 主判+DM(1) 共报；E-40 同式）。"""
    d = prev - new
    n = int(d.size)
    if n < 2:
        return {
            "n": n,
            "mean": float(d.mean()) if n else None,
            "p_t": 1.0,
            "note": "n<2——p=1.0 入族（E-32 修订 C）",
        }
    mean = float(d.mean())
    sd = float(np.std(d, ddof=1))
    se = sd / math.sqrt(n)
    out: dict[str, Any] = {
        "n": n,
        "mean": mean,
        "sd": sd,
        "se": se,
        "ci95": [mean - 1.96 * se, mean + 1.96 * se],
        "mde80": MDE80_K * se,
    }
    if se == 0.0:
        out.update(t=None, p_t=1.0)
        out["note"] = "SE=0（d 恒同）——p=1.0 入族（E-32 修订 C）"
        return out
    t = mean / se
    p_t = float(1.0 - stats.t.cdf(t, n - 1))
    e = d - mean
    g0 = float((e * e).mean())
    g1 = float((e[:-1] * e[1:]).sum() / n)
    var_dm = (g0 + 2.0 * g1) / n
    if var_dm > 0:
        dm = mean / math.sqrt(var_dm)
        p_dm = float(1.0 - stats.norm.cdf(dm))
    else:
        dm, p_dm = None, 1.0
    out.update(t=t, p_t=p_t, dm=dm, p_dm=p_dm)
    return out


def rps_mean(prob: np.ndarray, outcome: np.ndarray) -> float:
    """逐行 RPS 均值（E-40 rps_vec 同式，共报口径）。"""
    ch = prob[:, 0]
    cd = prob[:, 0] + prob[:, 1]
    oh = (outcome == 0).astype(float)
    od = (outcome <= 1).astype(float)
    return float(np.mean(0.5 * ((ch - oh) ** 2 + (cd - od) ** 2)))


def bh_adjust(pvals: dict[str, float], m: int | None = None) -> dict[str, float]:
    """BH step-up（m 缺省=族全数 m_full=2——§4 分母钉死）。"""
    m = m or len(pvals)
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    adj: dict[str, float] = {}
    running = 1.0
    for i in range(m - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1), 1.0)
        adj[key] = running
    return adj


def pearson_ci(x: np.ndarray, y: np.ndarray) -> tuple[float, list[float]]:
    """Pearson r+95% CI（Fisher z；H-P3 横断面关联，CI 随报零 p 判读）。"""
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    if x.size < 3:
        return float("nan"), []
    r = float(np.corrcoef(x, y)[0, 1])
    if abs(r) >= 1.0:
        return r, [r, r]
    z = math.atanh(r)
    se = 1.0 / math.sqrt(x.size - 3)
    return r, [math.tanh(z - 1.96 * se), math.tanh(z + 1.96 * se)]


# ---------------------------------------------------------------------------
# 数据装载（全程只读）
# ---------------------------------------------------------------------------


def load_corpus_face(duck_con: duckdb.DuckDBPyConnection) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """fixture_universe 两翼窗行（tier2 剔除+已赛+分析日自筛）。"""
    rows = duck_con.execute(
        """
        SELECT sid, league, season, kickoff, home_goals, away_goals
        FROM fixture_universe
        WHERE season IN (?, ?, ?, ?) AND league != ?
          AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND kickoff IS NOT NULL
        """,
        [*ALL_WING_SEASONS, TIER2_LEAGUE],
    ).fetchall()
    out: list[dict[str, Any]] = []
    dropped = {"kickoff_after_analysis": 0}
    for sid, league, season, kickoff, hg, ag in rows:
        kick = datetime(kickoff.year, kickoff.month, kickoff.day, kickoff.hour, kickoff.minute)
        if kick >= ANALYSIS_DATE:
            dropped["kickoff_after_analysis"] += 1
            continue
        wing = "left" if season in LEFT_SEASONS else "right"
        out.append(
            {
                "sid": str(sid),
                "league": str(league),
                "season": str(season),
                "wing": wing,
                "kickoff": kick,
                "kickoff_ms": int(
                    datetime(
                        kick.year,
                        kick.month,
                        kick.day,
                        kick.hour,
                        kick.minute,
                        tzinfo=_BEIJING,
                    ).timestamp()
                    * 1000
                ),
                "home_goals": int(hg),
                "away_goals": int(ag),
            }
        )
    return out, dropped


_BEIJING = timezone(timedelta(hours=8))


def load_detail_lineups(
    corpus_root: Path,
    universe_sids: set[str],
    face_sids: set[str],
    season_of_sid: dict[str, str],
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """match_detail → face 行 starters + XI 计数（lineup-edge 票 01 审计口径）。

    单遍流式扫 ndjson.gz（只读）：sid 去重取最新 fetched_at（桥同款 >= 规则）。
    XI 口径=两侧 starters **恰等** 11（审计报告口径与 prereg §4 断言同款）：
    xi_all_rows=行级（sid×fetch）==11 计数（金值 38,765 位）；xi_dedup=sid
    去重 ==11；xi_dedup_excl2627=去重后排除 2627 进行季（金值 19,044 位±容差，
    append-only 活体增长分解随账）。
    """
    import gzip

    latest: dict[str, tuple[str, bool]] = {}  # sid → (fetched, full_xi==11)
    starters: dict[str, dict[str, Any]] = {}
    xi_all_rows = 0
    path = corpus_root / "bronze" / "srct" / "match_detail.ndjson.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            payload = row.get("payload") or {}
            lineup = payload.get("lineup") or {}
            home = lineup.get("home_starters") or []
            away = lineup.get("away_starters") or []
            full = len(home) == FULL_XI_SIZE and len(away) == FULL_XI_SIZE
            if full:
                xi_all_rows += 1
            sid = str(row.get("sid"))
            fetched = str(row.get("fetched_at") or "")
            prev = latest.get(sid)
            if prev is not None and prev[0] >= fetched:
                continue
            latest[sid] = (fetched, full)
            if sid in face_sids and full:
                meta = payload.get("meta") or {}
                starters[sid] = {
                    "home_pids": [str(p.get("pid")) for p in home],
                    "away_pids": [str(p.get("pid")) for p in away],
                    "home_club": str(meta.get("home") or ""),
                    "away_club": str(meta.get("away") or ""),
                }
    full_sids = [sid for sid, v in latest.items() if v[1]]
    xi_dedup = len(full_sids)
    xi_dedup_excl = sum(
        1
        for sid in full_sids
        if season_of_sid.get(sid) != EXCLUDED_GROWTH_SEASON
    )
    xi_2627 = xi_dedup - xi_dedup_excl
    return starters, {
        "xi_all_rows": xi_all_rows,
        "xi_dedup": xi_dedup,
        "xi_dedup_excl2627": xi_dedup_excl,
        "xi_2627_growth": xi_2627,
    }


def load_top8_odds(
    db_path: Path, face_sids: set[str], duck_con: duckdb.DuckDBPyConnection
) -> tuple[dict[str, list[tuple[float, float, float]]], str | None]:
    """book_close_alignment → face 场 top-8 书有效价行（odds>1.0；读侧自守）。"""
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rconn.row_factory = sqlite3.Row
    try:
        state = rconn.execute(
            "SELECT watermark_observed_at FROM book_close_state WHERE id=1"
        ).fetchone()
        watermark = str(state[0]) if state else None
        resolved, unmatched = ca._resolve_books(duck_con, ca.TOP8_BOOK_NAMES)
        if unmatched:
            raise SystemExit(f"top-8 书解析失败：{unmatched}")
        top8_ids = set(resolved.values())
        odds: dict[str, list[tuple[float, float, float]]] = {}
        cur = rconn.execute(
            """
            SELECT sid, bookmaker_id, odds_home, odds_draw, odds_away
            FROM book_close_alignment
            """
        )
        while True:
            batch = cur.fetchmany(_STREAM_BATCH)
            if not batch:
                break
            for sid, book, oh, od_, oa in batch:
                if str(sid) not in face_sids or book not in top8_ids:
                    continue
                if oh is None or od_ is None or oa is None:
                    continue
                ohf, odf, oaf = float(oh), float(od_), float(oa)
                if ohf <= 1.0 or odf <= 1.0 or oaf <= 1.0:
                    continue
                odds.setdefault(str(sid), []).append((ohf, odf, oaf))
        return odds, watermark
    finally:
        rconn.close()


# ---------------------------------------------------------------------------
# 复现门（§6 四件；fail-loud：不复现=SystemExit）
# ---------------------------------------------------------------------------


def reproduction_gate(db_path: Path, xi_counts: dict[str, int]) -> dict[str, Any]:
    """快照冻结基准+桥账钉值+XI 计数+恒等式前置断言（逐项 fail-loud）。"""
    rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    rconn.row_factory = sqlite3.Row
    try:
        snap_counts = {
            "player_valuations": rconn.execute(
                "SELECT COUNT(*) FROM tm_snap_player_valuations"
            ).fetchone()[0],
            "appearances": rconn.execute(
                "SELECT COUNT(*) FROM tm_snap_appearances"
            ).fetchone()[0],
            "games": rconn.execute("SELECT COUNT(*) FROM tm_snap_games").fetchone()[0],
            "game_lineups": rconn.execute(
                "SELECT COUNT(*) FROM tm_snap_game_lineups"
            ).fetchone()[0],
        }
        run = tpi.latest_bridge_run(rconn)
        if run is None:
            raise SystemExit("复现门失败：研究库无桥 run 台账（先 tm-player-bridge）")
        account = json.loads(run["account"])
        n_links = rconn.execute("SELECT COUNT(*) FROM tm_player_links").fetchone()[0]
        n_queue = rconn.execute(
            "SELECT COUNT(*) FROM tm_player_bridge_queue"
        ).fetchone()[0]
        n_dv = rconn.execute(
            "SELECT COUNT(*) FROM tm_player_links WHERE dob_verified=1"
        ).fetchone()[0]
        n_uniq_tm = rconn.execute(
            "SELECT COUNT(DISTINCT tm_player_id) FROM tm_player_links"
        ).fetchone()[0]
        n_league_filled = rconn.execute(
            "SELECT COUNT(*) FROM tm_player_links WHERE first_league_cn != ''"
        ).fetchone()[0]
        weak_by_tier = {
            tier: int(stat.get("links_weak", 0))
            for tier, stat in account["tiers"].items()
        }
        weak_total = sum(weak_by_tier.values())
    finally:
        rconn.close()
    checks: list[tuple[str, bool, str]] = [
        (
            f"snapshot_{name}",
            snap_counts[name] == gold,
            f"rows={snap_counts[name]}（金值 {gold}）",
        )
        for name, gold in GOLD_SNAPSHOT_COUNTS.items()
    ]
    checks += [
        ("bridge_links", n_links == GOLD_BRIDGE_LINKS, f"links={n_links}（金值 {GOLD_BRIDGE_LINKS}）"),
        ("bridge_queue", n_queue == GOLD_BRIDGE_QUEUE, f"queue={n_queue}（金值 {GOLD_BRIDGE_QUEUE}）"),
        ("bridge_weak", weak_total == GOLD_BRIDGE_WEAK, f"弱段={weak_total}（金值 {GOLD_BRIDGE_WEAK}）"),
        (
            "bridge_weak_by_tier",
            weak_by_tier == GOLD_BRIDGE_WEAK_BY_TIER,
            f"tier 分布 {weak_by_tier}（金值 {GOLD_BRIDGE_WEAK_BY_TIER}）",
        ),
        (
            "bridge_dob_verified",
            n_dv == GOLD_BRIDGE_DOB_VERIFIED,
            f"dv=1 {n_dv}（金值 {GOLD_BRIDGE_DOB_VERIFIED}）",
        ),
        (
            "links_unique_tm_player_id",
            n_uniq_tm == n_links,
            f"distinct tm_player_id={n_uniq_tm} == links={n_links}（UNIQUE 防双注断言）",
        ),
        (
            "links_first_league_filled",
            n_league_filled == n_links,
            f"first_league_cn 填充 {n_league_filled}/{n_links}",
        ),
        (
            "xi_all_rowlevel",
            xi_counts["xi_all_rows"] == GOLD_XI_ALL,
            f"行级 ==11 计数={xi_counts['xi_all_rows']}（金值 {GOLD_XI_ALL}，本档逐位）",
        ),
        (
            "xi_corpus_dedup",
            abs(xi_counts["xi_dedup_excl2627"] - GOLD_XI_CORPUS_NON2627)
            <= GOLD_XI_CORPUS_TOL,
            f"sid 去重 ==11 排除 2627={xi_counts['xi_dedup_excl2627']}"
            f"（审计口径非 2627 段金值 {GOLD_XI_CORPUS_NON2627}"
            f"±{GOLD_XI_CORPUS_TOL}〔=审计总 {GOLD_XI_CORPUS}−审计 2627 段 "
            f"{GOLD_XI_2627_AUDIT}〕；2627 排除季现值 {xi_counts['xi_2627_growth']} 场"
            f"=append-only 增长已分解、当日总去重 {xi_counts['xi_dedup']}）",
        ),
    ]
    report = {name: {"ok": ok, "detail": detail} for name, ok, detail in checks}
    failed = [c for c in checks if not c[1]]
    if failed:
        raise SystemExit(
            "复现门失败（prereg §6：不复现=立即停止上报，禁止换设计自修）："
            + "; ".join(f"{n}：{d}" for n, _, d in failed)
        )
    return {
        "checks": report,
        "bridge_account_tiers": account["tiers"],
        "anchor_fixtures": int(run["anchor_fixtures"]),
        "parse_version": str(run["parse_version"]),
    }


# ---------------------------------------------------------------------------
# 特征装配（§1.1 冻结常数：身价 log-sum / 产率双窗 450 / as-of −12h）
# ---------------------------------------------------------------------------


def assemble_features(
    face: list[dict[str, Any]],
    starters: dict[str, dict[str, Any]],
    odds: dict[str, list[tuple[float, float, float]]],
    link_of_pid: dict[str, int],
    store: AsofStore,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """判据面+特征块装配（供给门槛 §4 机械执行；覆盖计数随行）。"""
    coverage = {
        "universe_rows": len(face),
        "full_xi": 0,
        "full_xi_fail": 0,
        "consensus_ok": 0,
        "consensus_fail_books": 0,
        "no_top8_rows": 0,
        "no_link_rows": 0,
        "face_rows": 0,
        "mv_avail_matches": 0,
        "ga90s_avail_matches": 0,
        "ga90w_avail_matches": 0,
        "player_slots": 0,
        "player_slots_linked": 0,
        "player_slots_valued": 0,
        "player_slots_rate_season": 0,
        "player_slots_rate_90d": 0,
        "per_league_wing": {},
    }
    rows: list[dict[str, Any]] = []
    for meta in sorted(face, key=lambda r: (r["kickoff_ms"], r["sid"])):
        sid = meta["sid"]
        line = starters.get(sid)
        if line is None:
            coverage["full_xi_fail"] += 1
            continue
        coverage["full_xi"] += 1
        cell = coverage["per_league_wing"].setdefault(
            (meta["league"], meta["wing"]),
            {
                "universe": 0,
                "full_xi": 0,
                "consensus": 0,
                "face": 0,
                "linked_players": 0,
            },
        )
        cell["universe"] += 1
        cell["full_xi"] += 1
        med, n_books = median_consensus(odds.get(sid, []))
        if med is None:
            if n_books > 0:
                coverage["consensus_fail_books"] += 1
            else:
                coverage["no_top8_rows"] += 1
            continue
        coverage["consensus_ok"] += 1
        cell["consensus"] += 1
        d_cut = asof_cutoff_date(meta["kickoff"])
        d_cut_int = date_int(d_cut.isoformat())
        season_lo = date_int(season_start(meta["season"]).isoformat())
        d90_lo = date_int((d_cut - timedelta(days=WINDOW_90D_DAYS)).isoformat())

        z: dict[str, float | None] = {name: None for name in FEATURES_HP1 + FEATURES_HP2}
        struct: dict[str, float | None] = {
            "age_home": None,
            "age_away": None,
            "age_diff": None,
        }
        sums = {
            "mv_home": [],
            "mv_away": [],
            "ga90s_home": [],
            "ga90s_away": [],
            "ga90w_home": [],
            "ga90w_away": [],
        }
        n_linked = 0
        ages_home: list[float] = []
        ages_away: list[float] = []
        pos_counts: dict[str, int] = {}
        for side in ("home", "away"):
            for pid in line[f"{side}_pids"]:
                coverage["player_slots"] += 1
                tm_id = link_of_pid.get(pid)
                if tm_id is None:
                    continue  # 队列六因行不进判读面——pid 无链接行即无画像
                coverage["player_slots_linked"] += 1
                n_linked += 1
                value = store.valuation_asof(tm_id, d_cut_int)
                if value is not None and value > 0:
                    coverage["player_slots_valued"] += 1
                    sums[f"mv_{side}"].append(math.log(value))
                m_s, ga_s = store.window_sums(tm_id, season_lo, d_cut_int)
                rate_s = player_rate(m_s, ga_s)
                if rate_s is not None:
                    coverage["player_slots_rate_season"] += 1
                    sums[f"ga90s_{side}"].append(rate_s)
                m_w, ga_w = store.window_sums(tm_id, d90_lo, d_cut_int)
                rate_w = player_rate(m_w, ga_w)
                if rate_w is not None:
                    coverage["player_slots_rate_90d"] += 1
                    sums[f"ga90w_{side}"].append(rate_w)
                dob = store.dob.get(tm_id)
                if dob:
                    age = (
                        meta["kickoff"].date() - date.fromisoformat(dob)
                    ).days / 365.25
                    (ages_home if side == "home" else ages_away).append(age)
                pos = store.position.get(tm_id)
                if pos:
                    pos_counts[pos] = pos_counts.get(pos, 0) + 1
        if n_linked == 0:
            coverage["no_link_rows"] += 1  # 「全 XI 场×链接行」供给门槛（备案 §5）
            continue
        coverage["face_rows"] += 1
        cell["face"] += 1
        cell["linked_players"] += n_linked
        if sums["mv_home"] or sums["mv_away"]:
            coverage["mv_avail_matches"] += 1
        if sums["ga90s_home"] or sums["ga90s_away"]:
            coverage["ga90s_avail_matches"] += 1
        if sums["ga90w_home"] or sums["ga90w_away"]:
            coverage["ga90w_avail_matches"] += 1
        z["mv_home"] = sum(sums["mv_home"]) if sums["mv_home"] else None
        z["mv_away"] = sum(sums["mv_away"]) if sums["mv_away"] else None
        if z["mv_home"] is not None and z["mv_away"] is not None:
            z["mv_diff"] = z["mv_home"] - z["mv_away"]
        for tag in ("ga90s", "ga90w"):
            h = sum(sums[f"{tag}_home"]) if sums[f"{tag}_home"] else None
            a = sum(sums[f"{tag}_away"]) if sums[f"{tag}_away"] else None
            z[f"{tag}_home"], z[f"{tag}_away"] = h, a
            if h is not None and a is not None:
                z[f"{tag}_diff"] = h - a
        if ages_home:
            struct["age_home"] = float(np.mean(ages_home))
        if ages_away:
            struct["age_away"] = float(np.mean(ages_away))
        if ages_home and ages_away:
            struct["age_diff"] = struct["age_home"] - struct["age_away"]
        q_main = devig_simple(*med)
        q_shin = shin_probs_scalar(*med)
        rows.append(
            {
                "sid": sid,
                "league": meta["league"],
                "season": meta["season"],
                "wing": meta["wing"],
                "kickoff_ms": meta["kickoff_ms"],
                "outcome": (
                    0
                    if meta["home_goals"] > meta["away_goals"]
                    else 1 if meta["home_goals"] == meta["away_goals"] else 2
                ),
                "n_books": n_books,
                "q": q_main,
                "q_shin": q_shin,
                "z": z,
                "struct": struct,
                "pos_counts": pos_counts,
                "n_linked": n_linked,
            }
        )
    return rows, coverage


def identity_checks(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """§6-④ 恒等式内检（违例即停）：Σπ≡1（基线两臂）+特征有限性。"""
    for arm in ("q", "q_shin"):
        dev = max(abs(sum(r[arm]) - 1.0) for r in rows)
        if dev > IDENT_TOL:
            raise SystemExit(f"恒等式 Σπ≡1 违例（{arm}）：max|Σπ−1|={dev:.3e}")
    for r in rows:
        for name, value in r["z"].items():
            if value is not None and not math.isfinite(value):
                raise SystemExit(f"特征非有限值：{r['sid']} {name}={value}")
    return {
        "max_abs_pi_dev": max(
            max(abs(sum(r["q"]) - 1.0), abs(sum(r["q_shin"]) - 1.0)) for r in rows
        ),
        "rows": len(rows),
    }


# ---------------------------------------------------------------------------
# 回放（H-P1/H-P2 主判；H-P3 零门描述）
# ---------------------------------------------------------------------------


def run_block(
    rows: list[dict[str, Any]], hypothesis: str, q_key: str = "q"
) -> dict[str, Any]:
    """单假设回放：τ 网格滚动 CV → τ* 读数面 → 配对主读数（§2 仪器）。"""
    features = BLOCK_FEATURES[hypothesis]
    fit_rows = [
        {"sid": r["sid"], "q": r[q_key], "outcome": r["outcome"], "z": r["z"],
         "kickoff_ms": r["kickoff_ms"]}
        for r in rows
    ]
    anchor = min(int(r["kickoff_ms"]) for r in fit_rows)
    means, tau_star, passes = choose_tau(fit_rows, features, anchor)
    probs = passes[tau_star]
    by_sid = {r["sid"]: r for r in rows}
    eval_rows = [r for r in rows if r["sid"] in probs]
    warmup = len(rows) - len(eval_rows)
    outcome = np.array([r["outcome"] for r in eval_rows], dtype=np.int64)
    idx = np.arange(outcome.size)
    base = np.array(
        [
            -math.log(max(by_sid[r["sid"]][q_key][r["outcome"]], 1e-12))
            for r in eval_rows
        ]
    )
    p_hat = np.array([probs[r["sid"]] for r in eval_rows])
    adj = -np.log(np.clip(p_hat[idx, outcome], 1e-12, None))
    reading = paired_reading(base, adj)
    reading["warmup_rows"] = warmup
    reading["rps_baseline"] = rps_mean(
        np.array([by_sid[r["sid"]][q_key] for r in eval_rows]), outcome
    )
    reading["rps_adjusted"] = rps_mean(p_hat, outcome)
    return {
        "hypothesis": hypothesis,
        "features": list(features),
        "tau_cv_merged_mean_logloss": {str(k): v for k, v in means.items()},
        "tau_star": tau_star,
        "primary": reading,
        "probs_by_sid": probs,
        "eval_sids": [r["sid"] for r in eval_rows],
        "per_match_delta": (base - adj).tolist(),
    }


def subset_reading(
    rows: list[dict[str, Any]],
    block: dict[str, Any],
    mask_sids: set[str],
    label: str,
) -> dict[str, Any] | None:
    """敏感性臂（翼窗/联赛分层，不入分母）：同一 τ* 预测的子面读数。"""
    probs = block["probs_by_sid"]
    by_sid = {r["sid"]: r for r in rows}
    sub = [by_sid[s] for s in block["eval_sids"] if s in mask_sids and s in by_sid]
    if not sub:
        return {"label": label, "n": 0}
    outcome = np.array([r["outcome"] for r in sub], dtype=np.int64)
    idx = np.arange(outcome.size)
    base = np.array(
        [-math.log(max(r["q"][r["outcome"]], 1e-12)) for r in sub]
    )
    p_hat = np.array([probs[r["sid"]] for r in sub])
    adj = -np.log(np.clip(p_hat[idx, outcome], 1e-12, None))
    reading = paired_reading(base, adj)
    return {"label": label, **reading}


def run_hp3(rows: list[dict[str, Any]], deltas: dict[str, dict[str, float]]) -> dict[str, Any]:
    """H-P3 零门描述（§2）：两翼窗描述表+横断面 Pearson r（CI 随报，零 p）。"""
    wings: dict[str, Any] = {}
    for wing in ("left", "right"):
        sub = [r for r in rows if r["wing"] == wing]
        ages_h = [r["struct"]["age_home"] for r in sub if r["struct"]["age_home"] is not None]
        ages_a = [r["struct"]["age_away"] for r in sub if r["struct"]["age_away"] is not None]
        diffs = [r["struct"]["age_diff"] for r in sub if r["struct"]["age_diff"] is not None]
        pos: dict[str, int] = {}
        for r in sub:
            for p, c in r["pos_counts"].items():
                pos[p] = pos.get(p, 0) + c
        pos_total = sum(pos.values()) or 1
        wings[wing] = {
            "n_matches": len(sub),
            "age_home_mean": float(np.mean(ages_h)) if ages_h else None,
            "age_away_mean": float(np.mean(ages_a)) if ages_a else None,
            "age_absdiff_mean": float(np.mean(np.abs(diffs))) if diffs else None,
            "age_matches_with_dob": len(diffs),
            "position_mix": {k: v / pos_total for k, v in sorted(pos.items())},
        }
    assoc: dict[str, Any] = {}
    for hyp, delta_map in deltas.items():
        sids = set(delta_map)
        age_diff = np.array(
            [
                r["struct"]["age_diff"] if r["struct"]["age_diff"] is not None else np.nan
                for r in rows
                if r["sid"] in sids
            ]
        )
        age_mean = np.array(
            [
                np.nan
                if r["struct"]["age_home"] is None or r["struct"]["age_away"] is None
                else 0.5 * (r["struct"]["age_home"] + r["struct"]["age_away"])
                for r in rows
                if r["sid"] in sids
            ]
        )
        d = np.array([delta_map[r["sid"]] for r in rows if r["sid"] in sids])
        r1, ci1 = pearson_ci(age_diff, d)
        r2, ci2 = pearson_ci(age_mean, d)
        assoc[hyp] = {
            "age_diff_vs_delta_pearson": r1,
            "age_diff_ci95": ci1,
            "age_mean_vs_delta_pearson": r2,
            "age_mean_ci95": ci2,
            "note": "横断面关联 CI 随报（§2 H-P3）；零晋升门零 p 判读、不进三窗",
        }
    return {"wings": wings, "association": assoc}


# ---------------------------------------------------------------------------
# 覆盖账（§3.1）与功效补齐（§3.2 只入功效）
# ---------------------------------------------------------------------------


def coverage_tables(coverage: dict[str, Any]) -> dict[str, Any]:
    """两翼窗×联赛逐格 n + 桥接/可得率/门槛淘汰率汇总。"""
    cells = []
    for (league, wing), c in sorted(coverage["per_league_wing"].items()):
        cells.append(
            {
                "league": league,
                "wing": wing,
                "n_universe": c["universe"],
                "n_full_xi": c["full_xi"],
                "n_consensus": c["consensus"],
                "n_face": c["face"],
                "linked_players": c["linked_players"],
            }
        )
    slots = coverage["player_slots"] or 1
    return {
        "cells": cells,
        "summary": {
            k: v
            for k, v in coverage.items()
            if k != "per_league_wing"
        },
        "rates": {
            "slot_link_rate": coverage["player_slots_linked"] / slots,
            "slot_valued_rate": coverage["player_slots_valued"] / slots,
            "slot_rate_season_pass": coverage["player_slots_rate_season"] / slots,
            "slot_rate_90d_pass": coverage["player_slots_rate_90d"] / slots,
            "minutes_gate_elimination_season": 1
            - coverage["player_slots_rate_season"] / max(coverage["player_slots_linked"], 1),
            "minutes_gate_elimination_90d": 1
            - coverage["player_slots_rate_90d"] / max(coverage["player_slots_linked"], 1),
        },
    }


def power_fill(blocks: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """σ_d 历史面一次性补齐（§3.2/§8-③：只入功效不入判据，fail-loud 落账）。"""
    out: dict[str, Any] = {"sigma_d_nats": {}, "mde80_at_observed_n": {}}
    for hyp, block in blocks.items():
        primary = block["primary"]
        sd = primary.get("sd")
        n = primary.get("n")
        if sd is None or n is None:
            continue
        out["sigma_d_nats"][hyp] = sd
        out["mde80_at_observed_n"][hyp] = MDE80_K * sd / math.sqrt(n)
    out["mde80_formula"] = "(Φ⁻¹(1−0.05/2)+0.84)·σ_d/√n=2.802·σ_d/√n（m_full=2 Bonferroni）"
    out["reference"] = f"E-05 Δlog-loss 参照={E05_REFERENCE_NATS} nats（§3.2 判读口径）"
    return out


def verdicts(blocks: dict[str, dict[str, Any]], bh: dict[str, float]) -> dict[str, Any]:
    """§5 判决词两向（诚实纪律：「无法识别」与「无效」分立）。"""
    survivors = sorted(k for k, v in bh.items() if v < ALPHA)
    words: dict[str, str] = {}
    for hyp, block in blocks.items():
        p = block["primary"]
        if hyp in survivors:
            words[hyp] = (
                f"方向A：BH q={bh[hyp]:.4g} < 0.05 存活——球员画像免费面含市场未定价信息，"
                "为可复现特征候选（毕业去向=画像特征 gold 候选+状态面补源票优先级上调）"
            )
        elif p.get("mde80") is not None and p["mde80"] < E05_REFERENCE_NATS:
            words[hyp] = (
                f"无效（已搜索空间内未发现；n={p['n']} Δ={p['mean']:+.6f} nats "
                f"MDE₈₀={p['mde80']:.6f} < E-05 参照 {E05_REFERENCE_NATS}——阴性是判据判的"
                "不是 n 判的）"
            )
        elif p.get("mde80") is not None:
            words[hyp] = (
                f"无法识别（功效不足，MDE₈₀={p['mde80']:.6f} ≥ 参照 {E05_REFERENCE_NATS}，随报）"
            )
        else:
            words[hyp] = f"无法识别（n={p.get('n')}——读数不可算）"
    if survivors:
        family = "方向A（≥1 条 BH 存活）：球员画像免费面含市场未定价信息"
    else:
        family = "方向B（零 BH 存活）：已搜索空间内未发现——⑦第一波收档，重开走 L-30 五类"
    return {
        "survivors": survivors,
        "family_verdict": family,
        "words": words,
        "boundary_list": (
            "边界清单：免费面身价/产出×线性+收缩×两翼窗；状态面（伤病/国家队）、xG、"
            "细粒度打法本就未搜索；死区 2019-24 结构性断供；tier2 英冠结构性剔除（A2 补缺后重判）"
        ),
    }


def jsonify(obj: Any) -> Any:
    """numpy → JSON 安全类型（递归）。"""
    if isinstance(obj, dict):
        return {str(k): jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonify(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return jsonify(obj.tolist())
    return obj


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("smoke", "read"), required=True)
    parser.add_argument("--db", default=str(_REPO_ROOT / "data/goalx-research-fm24.db"))
    parser.add_argument(
        "--corpus-root", default=str(get_settings().corpus_root)
    )
    parser.add_argument(
        "--reports-dir",
        default=str(_REPO_ROOT / "docs/plans/feature-mining-20261115/reports"),
    )
    parser.add_argument("--smoke-days", type=int, default=150)
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    corpus_root = Path(args.corpus_root)
    reports_dir = Path(args.reports_dir)
    reports_dir.mkdir(parents=True, exist_ok=True)
    out_json = reports_dir / "24-e57-replay.json"
    out_txt = reports_dir / "24-raw-output.txt"
    traj = reports_dir / "24-e57-trajectory.jsonl"
    cells_csv = reports_dir / "24-e57-coverage-cells.csv"

    def say(msg: str) -> None:
        print(msg, flush=True)

    duck_con = duckdb.connect(
        str(corpus_root / "duckdb" / "corpus.duckdb"), read_only=True
    )
    try:
        say("[0/7] fail-loud 复现门（prereg §6 四件）……")
        season_of_sid = {
            str(r[0]): str(r[1])
            for r in duck_con.execute("SELECT sid, season FROM fixture_universe").fetchall()
        }
        face_meta, _dropped = load_corpus_face(duck_con)
        face_sids = {m["sid"] for m in face_meta}
        say(
            f"      两翼窗 universe 行 {len(face_meta)}"
            f"（左 {sum(1 for m in face_meta if m['wing']=='left')}"
            f"/右 {sum(1 for m in face_meta if m['wing']=='right')}；tier2 英冠剔除在查询侧）"
        )
        starters, xi_counts = load_detail_lineups(
            corpus_root, set(season_of_sid), face_sids, season_of_sid
        )
        gate = reproduction_gate(db_path, xi_counts)
        say(
            f"      门过：快照四数+桥账（links/queue/弱段/dv）+XI 计数"
            f"（行级 {xi_counts['xi_all_rows']}/去重排除 2627 {xi_counts['xi_dedup_excl2627']}）"
        )

        say("[1/7] 判读面装配（top-8 中位共识+XI×桥 as-of 特征）……")
        odds, watermark = load_top8_odds(db_path, face_sids, duck_con)
        rconn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rconn.row_factory = sqlite3.Row
        try:
            link_of_pid = {
                str(r[0]): int(r[1])
                for r in rconn.execute(
                    "SELECT srct_pid, tm_player_id FROM tm_player_links"
                )
            }
            queue_reasons = dict(
                rconn.execute(
                    "SELECT reason, COUNT(*) FROM tm_player_bridge_queue GROUP BY reason"
                ).fetchall()
            )
            store = build_asof_store(rconn, set(link_of_pid.values()))
        finally:
            rconn.close()
        rows, coverage = assemble_features(
            face_meta, starters, odds, link_of_pid, store
        )
        ident = identity_checks(rows)
        say(
            f"      判读面 n={len(rows)}（恒等式过：{ident}）；"
            f"slot 链接率 {coverage['player_slots_linked']}/{coverage['player_slots']}"
        )
        if not rows:
            raise SystemExit("判读面为空——装配异常，停止")

        if args.stage == "smoke":
            say("[smoke] tiny 切片装配+拟合冒烟（零读数落盘、零读数打印）……")
            t0 = min(r["kickoff_ms"] for r in rows)
            sub = [r for r in rows if r["kickoff_ms"] < t0 + args.smoke_days * _DAY_MS]
            if len(sub) < 40:
                sub = rows[: max(60, len(rows) // 10)]
            for hyp, features in BLOCK_FEATURES.items():
                anchor = min(int(r["kickoff_ms"]) for r in sub)
                fit_rows = [
                    {"sid": r["sid"], "q": r["q"], "outcome": r["outcome"],
                     "z": r["z"], "kickoff_ms": r["kickoff_ms"]}
                    for r in sub
                ]
                probs = rolling_tau_pass(fit_rows, features, TAU_GRID[0], anchor)
                by_sid_local = {r["sid"]: r for r in sub}
                n_diff = sum(
                    1
                    for sid, p in probs.items()
                    if max(abs(p[k] - by_sid_local[sid]["q"][k]) for k in range(3)) > 1e-9
                )
                if n_diff == 0:
                    raise SystemExit(
                        f"smoke 防退化断言失败：{hyp} 预测与基线全同——特征装配退化"
                        "（零贡献=Standardizer/特征读值 bug），停止（读数前抓住）"
                    )
                n_z = sum(
                    1 for r in sub if any(r["z"].get(f) is not None for f in features)
                )
                say(
                    f"      {hyp}：切片 {len(sub)} 行 τ={TAU_GRID[0]} 出预测 "
                    f"{len(probs)} 行（{n_diff} 行 p̂≠q 防退化；特征非空 {n_z} 行）"
                    "——机械运转 ok"
                )
            say("smoke ok：门前复现+装配+拟合可执行；读数未产出")
            return 0

        for target in (out_json, out_txt, traj):
            if target.exists():
                raise SystemExit(
                    f"读数产物已存在：{target.name}——一读不回头（§8-⑤），拒绝覆盖重跑"
                    "（覆盖 CSV=供给账可随行重算，不属读数件）"
                )

        say("[2/7] 覆盖账（两翼窗×联赛逐格 n）+队列因果分布……")
        cov = coverage_tables(coverage)
        cov["queue_reasons_excluded_from_face"] = {
            k: int(v) for k, v in queue_reasons.items()
        }
        with cells_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(cov["cells"][0].keys()))
            writer.writeheader()
            writer.writerows(cov["cells"])
        say(
            f"      face n={cov['summary']['face_rows']}；slot 链接率 "
            f"{cov['rates']['slot_link_rate']:.3f}；450 分钟门槛淘汰（季内/90日）= "
            f"{cov['rates']['minutes_gate_elimination_season']:.3f}/"
            f"{cov['rates']['minutes_gate_elimination_90d']:.3f}"
        )

        say("[3/7] H-P1/H-P2 单次历史回放（m_full=2，一读不回头）……")
        blocks = {hyp: run_block(rows, hyp) for hyp in BLOCK_FEATURES}
        for hyp, block in blocks.items():
            p = block["primary"]
            say(
                f"      {hyp}：τ*={block['tau_star']}（CV "
                f"{ {k: round(v, 6) for k, v in block['tau_cv_merged_mean_logloss'].items()} }）"
                f"｜n={p['n']}（warmup {p['warmup_rows']}）Δ={p['mean']:+.6f}"
                f" SE={p['se']:.6f} t={p.get('t')} p_t={p['p_t']:.4g}"
                f" DM={p.get('dm')} p_dm={p.get('p_dm', 1.0):.4g}"
                f" MDE80={p.get('mde80', float('nan')):.6f}"
                f"｜RPS {p['rps_baseline']:.6f}→{p['rps_adjusted']:.6f}"
            )
        pvals = {hyp: blocks[hyp]["primary"]["p_t"] for hyp in blocks}
        adj = bh_adjust(pvals, m=M_FULL)
        say(
            f"      BH（族 m_full={M_FULL}，单侧 α={ALPHA}）："
            + "；".join(f"{k} p={v:.4g}→adj={adj[k]:.4g}" for k, v in pvals.items())
        )

        say("[4/7] 敏感性臂（只报不判）：翼窗/联赛分层+Shin 臂……")
        arms: dict[str, Any] = {"per_wing": {}, "per_league_group": {}, "shin": {}}
        for hyp, block in blocks.items():
            for wing in ("left", "right"):
                sids = {r["sid"] for r in rows if r["wing"] == wing}
                arms["per_wing"][f"{hyp}|{wing}"] = subset_reading(rows, block, sids, wing)
            for label, leagues in (
                ("tier1", {"英超", "西甲", "德甲", "意甲", "法甲"}),
                ("tier3", {"荷甲", "葡超", "土超", "比甲", "苏超", "瑞超", "挪超"}),
                ("cups", {"欧冠杯", "欧罗巴杯"}),
            ):
                sids = {r["sid"] for r in rows if r["league"] in leagues}
                arms["per_league_group"][f"{hyp}|{label}"] = subset_reading(
                    rows, block, sids, label
                )
            shin_block = run_block(rows, hyp, q_key="q_shin")
            arms["shin"][hyp] = {
                "tau_star": shin_block["tau_star"],
                "primary": shin_block["primary"],
            }

        say("[5/7] H-P3 年龄/位置零门描述（零晋升门零 p）……")
        deltas = {
            hyp: dict(zip(blocks[hyp]["eval_sids"], blocks[hyp]["per_match_delta"]))
            for hyp in blocks
        }
        hp3 = run_hp3(rows, deltas)
        say(f"      两翼窗描述：{json.dumps(hp3['wings'], ensure_ascii=False)[:220]}")

        say("[6/7] σ_d 功效补齐（只入功效不入判据）+判决词……")
        power = power_fill(blocks)
        verd = verdicts(blocks, adj)
        say(f"      σ_d：{json.dumps(power['sigma_d_nats'])}")
        say(f"      判决：{verd['family_verdict']}")
        for hyp, w in verd["words"].items():
            say(f"        {hyp}：{w}")

        say("[7/7] 落盘（JSON/摘要/轨迹 JSONL/覆盖 CSV）……")
        with traj.open("w", encoding="utf-8") as f:
            for r in rows:
                rec = {
                    "sid": r["sid"],
                    "league": r["league"],
                    "season": r["season"],
                    "wing": r["wing"],
                    "kickoff_ms": r["kickoff_ms"],
                    "outcome": r["outcome"],
                    "n_books": r["n_books"],
                    "q": r["q"],
                    "q_shin": r["q_shin"],
                    "z": r["z"],
                    "struct": r["struct"],
                    "pos_counts": r["pos_counts"],
                    "n_linked": r["n_linked"],
                    "hp1_delta": deltas["H-P1"].get(r["sid"]),
                    "hp2_delta": deltas["H-P2"].get(r["sid"]),
                }
                f.write(json.dumps(jsonify(rec), ensure_ascii=False) + "\n")
        payload = {
            "ticket": "24-e57-replay",
            "read_at": datetime.now(tz=_BEIJING).isoformat(timespec="seconds"),
            "analysis_date": ANALYSIS_DATE.date().isoformat(),
            "prereg": "docs/plans/feature-mining-20261115/research/21-player-profile-prereg-draft.md#§8",
            "stage": "read（单次历史回放，一读不回头）",
            "face_pins": {
                "watermark_observed_at": watermark,
                "bridge_run": {
                    "anchor_fixtures": gate["anchor_fixtures"],
                    "parse_version": gate["parse_version"],
                    "tiers": gate["bridge_account_tiers"],
                },
            },
            "reproduction_gate": gate["checks"],
            "identity_checks": ident,
            "coverage": cov,
            "blocks": {
                hyp: {
                    "hypothesis": b["hypothesis"],
                    "features": b["features"],
                    "tau_cv_merged_mean_logloss": b["tau_cv_merged_mean_logloss"],
                    "tau_star": b["tau_star"],
                    "primary": b["primary"],
                }
                for hyp, b in blocks.items()
            },
            "bh": {
                "m_full": M_FULL,
                "alpha_one_sided": ALPHA,
                "pvals": pvals,
                "adj": adj,
            },
            "sensitivity_arms": arms,
            "hp3_descriptive": hp3,
            "power_fill": power,
            "verdicts": verd,
            "frozen_constants": {
                "wings": {k: list(v) for k, v in WING_SEASONS.items()},
                "tier2_excluded": TIER2_LEAGUE,
                "minutes_gate": MINUTES_GATE,
                "consensus_min_books": CONSENSUS_MIN_BOOKS,
                "minus12h": "D=(kickoff 北京−12h).date()；身价 date≤D、产出 date<D",
                "tau_grid": list(TAU_GRID),
                "refit_days": REFIT_DAYS,
                "n_floor": N_FLOOR,
            },
        }
        with out_json.open("w", encoding="utf-8") as f:
            json.dump(jsonify(payload), f, ensure_ascii=False, indent=2)
        with out_txt.open("w", encoding="utf-8") as f:
            f.write(_summary_text(payload))
        say(f"      JSON {out_json}")
        say(f"      TXT {out_txt}")
        say(f"      轨迹 {traj}（{len(rows)} 行）")
        say(f"      覆盖 {cells_csv}")
    finally:
        duck_con.close()
    return 0


def _summary_text(payload: dict[str, Any]) -> str:
    """stdout/落盘摘要（全部数字 n/t/CI 随行）。"""
    lines = [
        f"E-57 球员画像族历史回放读数摘要（读数日 {payload['read_at']}；prereg §8 冻结协议）",
        f"复现门：{sum(1 for c in payload['reproduction_gate'].values() if c['ok'])}"
        f"/{len(payload['reproduction_gate'])} 项全过（快照四数/桥账/XI 计数/UNIQUE 断言）",
        f"判读面：n={payload['coverage']['summary']['face_rows']}"
        f"（universe {payload['coverage']['summary']['universe_rows']}"
        f"→全 XI {payload['coverage']['summary']['full_xi']}"
        f"→共识 {payload['coverage']['summary']['consensus_ok']}→face）",
        f"slot 链接率 {payload['coverage']['rates']['slot_link_rate']:.4f}"
        f"；450 分钟门槛淘汰（季内/90日）="
        f"{payload['coverage']['rates']['minutes_gate_elimination_season']:.4f}"
        f"/{payload['coverage']['rates']['minutes_gate_elimination_90d']:.4f}",
    ]
    for hyp, b in payload["blocks"].items():
        p = b["primary"]
        dm = p.get("dm")
        lines.append(
            f"{hyp}：τ*={b['tau_star']}｜n={p['n']}（warmup {p.get('warmup_rows', 0)}）"
            f" Δ={p['mean']:+.6f} SE={p['se']:.6f} t={p.get('t')} p_t={p['p_t']:.4g}"
            + (f" DM={dm:+.3f} p_dm={p.get('p_dm', 1.0):.4g}" if dm is not None else " DM=NA")
            + f" MDE80={p['mde80']:.6f} CI95=[{p['ci95'][0]:+.6f},{p['ci95'][1]:+.6f}]"
            + f"｜RPS {p['rps_baseline']:.6f}→{p['rps_adjusted']:.6f}"
        )
    bh = payload["bh"]
    lines.append(
        f"BH（m_full={bh['m_full']}，单侧 α={bh['alpha_one_sided']}）："
        + "；".join(f"{k} p={v:.4g}→adj={bh['adj'][k]:.4g}" for k, v in bh["pvals"].items())
    )
    lines.append(f"判决：{payload['verdicts']['family_verdict']}")
    for hyp, w in payload["verdicts"]["words"].items():
        lines.append(f"  {hyp}：{w}")
    lines.append(f"σ_d（只入功效）：{json.dumps(payload['power_fill']['sigma_d_nats'])}")
    lines.append(f"H-P3 描述（零门）：{json.dumps(payload['hp3_descriptive']['wings'], ensure_ascii=False)}")
    for hyp, a in payload["hp3_descriptive"]["association"].items():
        lines.append(
            f"  {hyp} 关联：age_diff r={a['age_diff_vs_delta_pearson']:.4f} "
            f"CI95={a['age_diff_ci95']}；age_mean r={a['age_mean_vs_delta_pearson']:.4f}"
        )
    lines.append("敏感性臂（只报不判）：")
    for key, arm in payload["sensitivity_arms"]["per_wing"].items():
        if arm and arm.get("n"):
            lines.append(
                f"  {key}：n={arm['n']} Δ={arm['mean']:+.6f} p_t={arm['p_t']:.4g}"
            )
    for key, arm in payload["sensitivity_arms"]["per_league_group"].items():
        if arm and arm.get("n"):
            lines.append(
                f"  {key}：n={arm['n']} Δ={arm['mean']:+.6f} p_t={arm['p_t']:.4g}"
            )
    for hyp, arm in payload["sensitivity_arms"]["shin"].items():
        p = arm["primary"]
        lines.append(
            f"  Shin 臂 {hyp}：τ*={arm['tau_star']} n={p['n']} Δ={p['mean']:+.6f} p_t={p['p_t']:.4g}"
        )
    lines.append(f"边界：{payload['verdicts']['boundary_list']}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
