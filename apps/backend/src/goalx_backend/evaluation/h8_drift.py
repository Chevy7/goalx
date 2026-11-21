"""
H8 漂移监测读数面（edge-frontier-20261113 票 01，预注册=同板 prereg-h8.md）。

总账 E-42 的兑现件：阴性结论的「已搜索空间内未发现」只在搜索时的市场
结构下成立——本面每周对三类结构投影出位移读数，任一族内校正后越门 ⇒
H8 漂移事件（红态），触发 prereg-h8 §4 重扫协议（人裁执行，本模块无
任何自动重扫接线）。**监测不作为搜索手段**（2026-11-08 停机规则，E-34）：
读数面只出三读数与绿/黄/红状态，不产生候选、不进任何下注/晋升路径。

三读数（prereg-h8 §1，判据先于读数冻结）：

- **R1 S1 桶读数位移**（21 段族）：JC had SP 末笔简单归一（修订 1=bronze
  sp_history 自包含面：SP 末笔×官方比分同一行，窗与基线同源同口径；
  分桶/统计 ``calibration_segments``/``BUCKET_EDGES`` 与 S1 同仪器），
  滚动 90 日窗段 dev vs 窗前全部可得史基线带；门=|dev_win−dev_base|>
  2·√(SE_win²+SE_base²) 且 n_win≥100；RW stepdown α=0.05（重抽样单元=场）。
- **R2 收盘校准面位移**（3 读数族）：gold ``match_features`` 的
  ``close1x2_cons_h/d/a``（srct 共识收盘，PR#296；经 close_rows 注入缝
  只读消费）；门同 R1 语义（n≥100/向）；BH α=0.05。
- **R3 FLB 带宽变化**（1 读数）：R1 同面 p<0.30 三带 pooled 单池 dev 的
  位移（E-01「长赔向实际频率低于公允 3-4pp」当代带）；单检验 α=0.05。

黄态（prereg-h8 §2，比赛周供给间歇勿虚警）：面级覆盖不足（<100 场/池
观测）或基线带同侧不足 ⇒ 该读数「供给不足-黄」不判门不触发——国际比赛
周 CorpusScope 全联赛休赛形态（srct-odds-outage-20261113 诊断板）落此门。

留痕：``edge_observations``（scanner='h8'，window_key=ISO 周键，同键
REPLACE）；越门=``edge_findings``（复用 edge_scan.insert_findings，人裁
粘滞守卫同 S1）。数据源只读：sqlite + close_rows 注入缝（生产=corpus
duckdb 只读桥 gold_reader.fetch_market_face_rows）。
"""

from __future__ import annotations

import gzip
import json
import math
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from goalx_backend import odds_math as om
from goalx_backend.data.jc_srct_identity import jc_result_published
from goalx_backend.evaluation import edge_scan

#: 读数面身份（edge_observations/edge_findings 的 scanner 键）
SCANNER = "h8"

# ---- 冻结常量（prereg-h8 §5 自由度清单；清单外自由度=零） ----
WINDOW_DAYS = 90  # 滚动窗宽（R1/R2/R3 共用）
GATE_SE = 2.0  # 位移门倍数（|disp| > GATE_SE·SE_合成）
MIN_N = 100  # 面级覆盖地板（S1_MIN_N 同值；win/base 两侧同判）
RW_ALPHA = 0.05  # R1 族内校正显著水平（Romano-Wolf stepdown）
RW_REPLICATES = 2000  # RW Monte Carlo 复制数（S1 同值）
BH_ALPHA = 0.05  # R2 族内校正显著水平（BH step-up）
FLB_PROB_CEILING = 0.30  # R3 长赔界（E-01 口径 p<0.30 三带）
#: R1/R3 JC 十年自包含面（修订 1）：bronze sp_history——SP 末笔×官方比分
#: （sectionsNo999）同一行，69,407 场 2016–2026；窗与基线同源同口径。
BRONZE_JC_REL = ("bronze", "jc", "sp_history.ndjson.gz")

#: 注册检验总数（prereg-h8 §3：族分列 21+3+1=25）
REGISTERED_TESTS: dict[str, int] = {"r1": 21, "r2": 3, "r3": 1, "total": 25}

READING_R1 = "r1_bucket_displacement"
READING_R2 = "r2_close_displacement"
READING_R3 = "r3_flb_bandwidth"
READINGS: tuple[str, ...] = (READING_R1, READING_R2, READING_R3)

#: R3 单读数的 findings/越门键（_land_findings 与 crossed_keys 同键——correctness F1）
R3_FINDING_KEY = "flb:p00-30"

#: 缺周探测所需最少周键数（correctness F3：最新两键间连续性）
_GAP_PROBE_KEYS = 2

#: 读数三态（读数面状态机：黄=供给不足不判门；红=族内校正后越门）
STATUS_OK = "ok"
STATUS_INSUFFICIENT = "insufficient"
STATUS_DRIFT = "drift"

#: 供给不足注记原文（prereg-h8 §2；晨检 detail 与 payload 同文——勿虚警）
SUPPLY_NOTE = (
    "供给不足-黄（比赛周供给间歇预期形态：国际比赛周 CorpusScope 全联赛"
    "休赛，预计复赛恢复——srct-odds-outage-20261113 诊断板先例；勿虚警）"
)

#: R2 收盘行注入缝（生产=tasks 侧 corpus duckdb 只读桥包
#: gold_reader.fetch_market_face_rows；行形状=match_features 面 dict，
#: 本模块只取 day/close1x2_cons_*/home_goals/away_goals）
CloseRows = Callable[[], list[dict[str, Any]]]

#: R1/R3 JC 面注入缝（生产=tasks 侧 bronze 十年自包含面装载；返回
#: (窗行, 窗 match 三元组, 基线行, 覆盖账)——修订 1：窗与基线同源同口径）
JcFace = Callable[
    [],
    tuple[
        list[edge_scan.ObsRow],
        list[tuple[float, float, float]],
        list[edge_scan.ObsRow],
        dict[str, int],
    ],
]


def load_bronze_jc_payloads(path: str) -> dict[str, dict[str, Any]]:
    """
    Bronze sp_history → latest-per-sid payload（append-only 后行胜出）。

    末笔时刻单调性=E-40 三轴 review 审计先例（0 违例）；isCancel 行不进 latest。
    """
    latest: dict[str, dict[str, Any]] = {}
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = cast("dict[str, Any]", json.loads(line))
            payload = cast("dict[str, Any]", rec.get("payload") or {})
            if payload.get("isCancel"):
                continue
            latest[str(rec["sid"])] = payload
    return latest


def _in_play_snapshot(payload: dict[str, Any]) -> bool:
    """数字比分×无开奖组合 = 收口拍赛中截面（批 2 终态闸两处共用判据）。"""
    score = payload.get("sectionsNo999")
    return isinstance(score, str) and ":" in score and not jc_result_published(payload)


def _parse_jc_terminal(
    payload: dict[str, Any],
) -> tuple[str, tuple[float, float, float], int, int] | None:
    """
    单场终值解析：末笔 SP 三价+官方比分；守门=有比分/可解析/min(odds)>1。

    批 2 终态闸：数字比分须带开奖组合佐证（``jc_result_published``）——
    无佐证的 sectionsNo999 是收口拍赛中动态截面（当终场用=标签污染，
    srct-identity-repair 批 2 根因），守门拒收。
    """
    history = cast("dict[str, Any]", payload.get("oddsHistory") or {})
    had = cast("list[dict[str, Any]]", history.get("hadList") or [])
    if not had:
        return None
    close = had[-1]
    day = str(close.get("updateDate") or "")
    score = payload.get("sectionsNo999")
    if not day or not isinstance(score, str) or ":" not in score:
        return None
    if _in_play_snapshot(payload):
        return None
    try:
        odds = (float(close["h"]), float(close["d"]), float(close["a"]))
        home_goals, away_goals = (int(part) for part in score.split(":"))
    except (KeyError, TypeError, ValueError):
        return None
    if min(odds) <= 1.0:
        return None
    return day, odds, home_goals, away_goals


def jc_face_from_payloads(
    payloads: Iterable[dict[str, Any]],
    *,
    window_from: str,
    window_end: str,
) -> tuple[
    list[edge_scan.ObsRow],
    list[tuple[float, float, float]],
    list[edge_scan.ObsRow],
    dict[str, int],
]:
    """
    JC 自包含面（纯）：SP 末笔×官方比分（sectionsNo999）→ 窗/基线两列观测。

    行日=末笔 updateDate（≈停售日，北京钟面日粒度）；基线=day 严格早于
    window_from，窗=[from,end]，窗后弃。解析失败/无比分行入覆盖账跳过。
    """
    win_rows: list[edge_scan.ObsRow] = []
    base_rows: list[edge_scan.ObsRow] = []
    win_probs: list[tuple[float, float, float]] = []
    cov = {
        "n_bronze": 0,
        "n_had": 0,
        "n_scored": 0,
        "n_win": 0,
        "n_base": 0,
        "n_unsettled": 0,  # 批 2 终态闸拒收的赛中截面行（数字比分无开奖佐证）
    }
    for payload in payloads:
        cov["n_bronze"] += 1
        history = cast("dict[str, Any]", payload.get("oddsHistory") or {})
        if not history.get("hadList"):
            continue
        cov["n_had"] += 1
        if _in_play_snapshot(payload):
            cov["n_unsettled"] += 1
            continue
        parsed = _parse_jc_terminal(payload)
        if parsed is None:
            continue
        cov["n_scored"] += 1
        day, odds, home_goals, away_goals = parsed
        probs = cast("tuple[float, float, float]", om.normalized_implied(odds))
        letter = edge_scan.outcome_letter(home_goals, away_goals)
        target: list[edge_scan.ObsRow] | None
        probs_target: list[tuple[float, float, float]] | None = None
        if window_from <= day <= window_end:
            target = win_rows
            probs_target = win_probs
            cov["n_win"] += 1
        elif day < window_from:
            target = base_rows
            cov["n_base"] += 1
        else:
            target = None
        if target is None:
            continue
        for position, direction in enumerate(edge_scan.DIRECTIONS):
            target.append(
                edge_scan.ObsRow(
                    direction=direction,
                    prob=probs[position],
                    hit=letter == edge_scan.LETTER_BY_DIRECTION[direction],
                )
            )
        if probs_target is not None:
            probs_target.append(probs)
    return win_rows, win_probs, base_rows, cov


# ---- 纯函数（prereg-h8 §1 各读数的统计口径，测试直证） ----


def week_window(iso_year: int, iso_week: int) -> tuple[str, str]:
    """读数窗（纯）：[周日−89 日..周日] 闭区间（北京墙钟日历周语义）。"""
    end = date.fromisocalendar(iso_year, iso_week, 7)
    start = end - timedelta(days=WINDOW_DAYS - 1)
    return start.isoformat(), end.isoformat()


def displacement_gate(
    n_win: int, dev_win: float, se_win: float, dev_base: float, se_base: float
) -> dict[str, Any]:
    """
    位移门（纯）：位移与合成 SE 的越门判定。

    disp=dev_win−dev_base，SE 合成=√(SE_win²+SE_base²)，
    越门=n_win≥地板 且 |disp| > GATE_SE·SE_合成（prereg-h8 §1 各读数共门）。
    """
    se_combined = math.sqrt(se_win**2 + se_base**2)
    disp = dev_win - dev_base
    return {
        "n": n_win,
        "disp": round(disp, 6),
        "se": round(se_combined, 6),
        "threshold": round(GATE_SE * se_combined, 6),
        "crossed": n_win >= MIN_N and abs(disp) > GATE_SE * se_combined,
    }


def bh_stepup(p_raw: dict[str, float]) -> dict[str, float]:
    """
    BH step-up 校正 p（纯，prereg-h8 §1.2 R2 族）。

    按 p 升序 adj_(i)=min_{j≥i}(m/j·p_(j))，单调化（从大到小取前缀 min）。
    """
    order = sorted(p_raw, key=lambda key: p_raw[key])
    m = len(order)
    adjusted: dict[str, float] = {}
    running = 1.0
    for pos in range(m - 1, -1, -1):
        key = order[pos]
        running = min(running, (m / (pos + 1)) * p_raw[key])
        adjusted[key] = round(running, 6)
    return adjusted


def _binom_face(rows: list[edge_scan.ObsRow]) -> dict[str, Any]:
    """观测行组的二项统计（纯）：n/mp̄/af/dev/se（S1 `_binomial_gate` 同式）。"""
    n = len(rows)
    mean_prob = sum(row.prob for row in rows) / n
    actual_freq = sum(row.hit for row in rows) / n
    return {
        "n": n,
        "mean_prob": round(mean_prob, 6),
        "actual_freq": round(actual_freq, 6),
        "dev": round(actual_freq - mean_prob, 6),
        "se": round(math.sqrt(mean_prob * (1.0 - mean_prob) / n), 6),
    }


def pool_face(
    rows: list[edge_scan.ObsRow], *, ceiling: float = FLB_PROB_CEILING
) -> dict[str, Any] | None:
    """
    R3 长赔单池统计（纯）：p<ceiling 观测合并的单池二项统计。

    代数上等价于各带 dev 的 n 加权均值（prereg-h8 §1.3）；空池 None。
    """
    pooled = [row for row in rows if row.prob < ceiling]
    return _binom_face(pooled) if pooled else None


def direction_face(rows: list[edge_scan.ObsRow]) -> dict[str, dict[str, Any]]:
    """
    R2 三向校准统计（纯）：h/d/a 各自的二项统计。

    （cons 为 Shin 去水概率原值，不再二次归一——prereg-h8 §1.2。）
    """
    grouped: dict[str, list[edge_scan.ObsRow]] = {}
    for row in rows:
        grouped.setdefault(row.direction, []).append(row)
    return {
        direction: _binom_face(group) for direction, group in sorted(grouped.items())
    }


def displacement_segments(
    win: dict[str, dict[str, Any]], base: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """
    win/base 段统计 → 同键位移段（纯；R1 接线 RW 的 synth segments）。

    每段携带 n=n_win/mean_prob（窗 mp̄）/dev=disp/se=SE_合成/crossed——
    ``edge_scan.romano_wolf_stepdown`` 的族统计量形状（其 MC 零分布以
    窗内自身三向抽实现向，T=|disp|/SE_合成，分母同 SE_合成 ⇒ 零分布与
    H0「窗 dev=基线 dev」下 T_obs 分布同形，prereg-h8 §1.1）。
    """
    segments: dict[str, dict[str, Any]] = {}
    for key in sorted(set(win) & set(base)):
        w, b = win[key], base[key]
        gate = displacement_gate(
            int(w["n"]),
            float(w["dev"]),
            float(w["se"]),
            float(b["dev"]),
            float(b["se"]),
        )
        # dev=位移（RW 族统计量与 findings metric_value 的统一键位）
        segments[key] = {
            **gate,
            "dev": gate["disp"],
            "mean_prob": w["mean_prob"],
            "actual_freq": w["actual_freq"],
        }
    return segments


# ---- 读数计算（R1/R2/R3 各自：供给面 → 状态机） ----


def _insufficient_reading(
    note: str, coverage: dict[str, Any], *, supply_gap: bool
) -> dict[str, Any]:
    """
    黄读数（不判门不触发），注记成因分立（correctness F2）。

    窗内侧供给不足附间歇原文（prereg-h8 §2——比赛周形态勿虚警）；基线侧
    不足是历史深度事实，不附间歇文案（成因误指会训练操作者无视「勿虚警」）。
    """
    return {
        "status": STATUS_INSUFFICIENT,
        "note": f"{note}{SUPPLY_NOTE if supply_gap else '宁缺毋假。'}",
        "coverage": coverage,
    }


def _r1_reading(
    win_rows: list[edge_scan.ObsRow],
    win_probs: list[tuple[float, float, float]],
    win_n: int,
    base_rows: list[edge_scan.ObsRow],
    base_n: int,
    window_key: str,
) -> dict[str, Any]:
    """R1：21 段位移 + RW stepdown（落账门=未校正门 ∧ p_rw≤α，只收紧）。"""
    coverage = {"n_win": win_n, "n_base": base_n, "floor": MIN_N}
    if win_n < MIN_N:
        return _insufficient_reading(
            "窗内 JC 面覆盖不足（基线带另判）。", coverage, supply_gap=True
        )
    if base_n < MIN_N:
        return _insufficient_reading(
            "基线带覆盖不足（位移无锚可依）。", coverage, supply_gap=False
        )
    segments = displacement_segments(
        edge_scan.calibration_segments(win_rows),
        edge_scan.calibration_segments(base_rows),
    )
    rw = edge_scan.romano_wolf_stepdown(
        win_probs,
        segments,
        alpha=RW_ALPHA,
        replicates=RW_REPLICATES,
        seed=f"rw-{SCANNER}:{window_key}",
    )
    for key, seg in segments.items():
        seg.update(rw[key])
    # 票 09 注（method-audit，2026-11-14）：edge_scan.romano_wolf_stepdown 的
    # crossed_rw 已改纯 RW 门（S1 去∧）；H8 R1 门维持「未校正门 ∧ p_rw≤α」
    # 叠加不变（H8 门不在去∧范围）——此处显式合取保判定逐位同旧。
    crossed = sorted(
        key for key, seg in segments.items() if seg["crossed"] and seg["crossed_rw"]
    )
    return {
        "status": STATUS_DRIFT if crossed else STATUS_OK,
        "coverage": coverage,
        "segments": segments,
        "crossed_rw": crossed,
        "correction": "romano-wolf-stepdown",
    }


def _r2_partition(
    rows: list[dict[str, Any]], window_from: str, window_end: str
) -> tuple[list[edge_scan.ObsRow], list[edge_scan.ObsRow]]:
    """收盘行 → 窗内/基线两列方向观测（cons 齐备已赛行才入面）。"""
    win_rows: list[edge_scan.ObsRow] = []
    base_rows: list[edge_scan.ObsRow] = []
    for row in rows:
        cons_h = row.get("close1x2_cons_h")
        cons_d = row.get("close1x2_cons_d")
        cons_a = row.get("close1x2_cons_a")
        home_goals = row.get("home_goals")
        away_goals = row.get("away_goals")
        if cons_h is None or cons_d is None or cons_a is None:
            continue  # 零资格书整组 NULL（PR#296 口径）：不判位移
        if home_goals is None or away_goals is None:
            continue
        day = str(row["day"])
        if window_from <= day <= window_end:
            target: list[edge_scan.ObsRow] | None = win_rows
        elif day < window_from:
            target = base_rows
        else:
            target = None  # 窗后行（未来场）不进任何面
        if target is None:
            continue
        letter = edge_scan.outcome_letter(int(home_goals), int(away_goals))
        for direction, prob in (
            ("h", float(cons_h)),
            ("d", float(cons_d)),
            ("a", float(cons_a)),
        ):
            target.append(
                edge_scan.ObsRow(
                    direction=direction,
                    prob=prob,
                    hit=letter == edge_scan.LETTER_BY_DIRECTION[direction],
                )
            )
    return win_rows, base_rows


def _r2_reading(
    rows: list[dict[str, Any]], window_from: str, window_end: str
) -> dict[str, Any]:
    """R2：cons 收盘三向位移 + BH step-up（落账门=未校正门 ∧ p_bh≤α）。"""
    win_rows, base_rows = _r2_partition(rows, window_from, window_end)
    n_win = len(win_rows) // 3
    n_base = len(base_rows) // 3
    coverage = {"n_win": n_win, "n_base": n_base, "floor": MIN_N}
    if n_win < MIN_N:
        return _insufficient_reading(
            "窗内 srct 共识收盘覆盖不足（供给断续窗形态）。",
            coverage,
            supply_gap=True,
        )
    if n_base < MIN_N:
        return _insufficient_reading(
            "基线带共识收盘覆盖不足（位移无锚可依）。", coverage, supply_gap=False
        )
    directions = displacement_segments(
        direction_face(win_rows), direction_face(base_rows)
    )
    p_raw = {
        key: math.erfc(abs(float(seg["disp"])) / float(seg["se"]) / math.sqrt(2.0))
        for key, seg in directions.items()
    }
    adjusted = bh_stepup(p_raw)
    crossed_bh: list[str] = []
    for key, seg in directions.items():
        seg["p_raw"] = round(p_raw[key], 6)
        seg["p_bh"] = adjusted[key]
        seg["crossed_bh"] = bool(seg["crossed"]) and seg["p_bh"] <= BH_ALPHA
        if seg["crossed_bh"]:
            crossed_bh.append(key)
    return {
        "status": STATUS_DRIFT if crossed_bh else STATUS_OK,
        "coverage": coverage,
        "directions": directions,
        "crossed_bh": sorted(crossed_bh),
        "correction": "bh-stepup",
    }


def _r3_reading(
    win_rows: list[edge_scan.ObsRow], base_rows: list[edge_scan.ObsRow]
) -> dict[str, Any]:
    """R3：长赔单池位移，单检验 α=0.05 无族（prereg-h8 §1.3）。"""
    win_pool = pool_face(win_rows)
    base_pool = pool_face(base_rows)
    coverage = {
        "n_win": int(win_pool["n"]) if win_pool is not None else 0,
        "n_base": int(base_pool["n"]) if base_pool is not None else 0,
        "floor": MIN_N,
    }
    if win_pool is None or int(win_pool["n"]) < MIN_N:
        return _insufficient_reading("窗内长赔池观测不足。", coverage, supply_gap=True)
    if base_pool is None or int(base_pool["n"]) < MIN_N:
        return _insufficient_reading(
            "基线带长赔池观测不足（位移无锚可依）。", coverage, supply_gap=False
        )
    gate = displacement_gate(
        int(win_pool["n"]),
        float(win_pool["dev"]),
        float(win_pool["se"]),
        float(base_pool["dev"]),
        float(base_pool["se"]),
    )
    return {
        "status": STATUS_DRIFT if gate["crossed"] else STATUS_OK,
        "coverage": coverage,
        "pool": {
            "win": win_pool,
            "base": base_pool,
            "gate": gate,
            "finding": {
                "n": win_pool["n"],
                "mean_prob": win_pool["mean_prob"],
                "actual_freq": win_pool["actual_freq"],
                "dev": gate["disp"],
                "se": gate["se"],
                "crossed": gate["crossed"],
            },
        },
        "crossed": gate["crossed"],
        "correction": "single-test",
    }


# ---- 周读编排：三读数 + 留痕 + 发现落账 ----


def compute_h8_week(
    conn: sqlite3.Connection,
    iso_year: int,
    iso_week: int,
    *,
    close_rows: CloseRows,
    jc_face: JcFace | None = None,
) -> dict[str, Any]:
    """
    周读（幂等=同周键 REPLACE 观测、findings UNIQUE 吸收）。

    三读数计算 + ``edge_observations``（scanner='h8'，window_key=ISO
    周键）留痕 + 越门 ``edge_findings`` 落账（复用 edge_scan.insert_findings）。
    只读数据源：R1/R3 走 jc_face 注入缝（修订 1=bronze JC 十年自包含面，
    窗与基线同源；缝缺席=R1/R3 黄不判门）、R2 走 close_rows 注入缝
    （生产=tasks 侧 duck 只读桥）。触发位=任一读数族内校正后越门
    （prereg-h8 §1.4）；黄读数不参与触发。
    """
    window_from, window_end = week_window(iso_year, iso_week)
    window_key = f"{iso_year}-W{iso_week:02d}"
    if jc_face is None:
        win_rows: list[edge_scan.ObsRow] = []
        win_probs: list[tuple[float, float, float]] = []
        base_rows: list[edge_scan.ObsRow] = []
        jc_cov: dict[str, int] = {"n_win": 0, "n_base": 0, "unwired": 1}
    else:
        win_rows, win_probs, base_rows, jc_cov = jc_face()
    readings = {
        READING_R1: _r1_reading(
            win_rows,
            win_probs,
            int(jc_cov.get("n_win", 0)),
            base_rows,
            int(jc_cov.get("n_base", 0)),
            window_key,
        ),
        READING_R2: _r2_reading(close_rows(), window_from, window_end),
        READING_R3: _r3_reading(win_rows, base_rows),
    }
    if jc_cov.get("bronze_error") or jc_cov.get("unwired"):
        # 成因分立（F2 同族）：面源故障/未接线 ≠ 供给间歇，注记如实
        cause = (
            "JC 十年面不可读（bronze 缺席/损坏）"
            if jc_cov.get("bronze_error")
            else "JC 面未接线（jc_face 缝缺席）"
        )
        for name in (READING_R1, READING_R3):
            readings[name]["note"] = f"{cause}。宁缺毋假。"
    triggered = any(reading["status"] == STATUS_DRIFT for reading in readings.values())
    report: dict[str, Any] = {
        "face": "h8-drift-weekly",
        "iso_year": iso_year,
        "iso_week": iso_week,
        "window_key": window_key,
        "window": {"from": window_from, "to": window_end, "days": WINDOW_DAYS},
        "jc_face_coverage": jc_cov,
        "gate": {
            "gate_se": GATE_SE,
            "min_n": MIN_N,
            "rw_alpha": RW_ALPHA,
            "rw_replicates": RW_REPLICATES,
            "bh_alpha": BH_ALPHA,
            "flb_prob_ceiling": FLB_PROB_CEILING,
        },
        "registered_tests": dict(REGISTERED_TESTS),
        "readings": readings,
        "triggered": triggered,
    }
    _land_findings(conn, window_key, window_from, window_end, readings)
    edge_scan.record_observation(conn, SCANNER, window_key, report)
    conn.commit()
    return report


def _land_findings(
    conn: sqlite3.Connection,
    window_key: str,
    window_from: str,
    window_end: str,
    readings: dict[str, dict[str, Any]],
) -> None:
    """
    越门读数 → 发现台账（scanner='h8'，复用 insert_findings）。

    insert_findings 的 UNIQUE 吸收与人裁粘滞守卫照用；单次调用=单写事务
    （insert_findings 自管 BEGIN IMMEDIATE 不重入）。落账门语义=族内
    校正后终值（crossed_rw 键承载；R2 的 BH 校正与 R3 的单检验在该键位
    等价承载，每段自带 face/correction 注记——与 s1「RW 后落账」同一
    收紧语义）。
    """
    segments: dict[str, dict[str, Any]] = {}
    r1 = readings[READING_R1]
    if r1["status"] == STATUS_DRIFT:
        for key, seg in r1["segments"].items():
            segments[key] = {**seg, "face": READING_R1, "correction": "romano-wolf"}
    r2 = readings[READING_R2]
    if r2["status"] == STATUS_DRIFT:
        for key, seg in r2["directions"].items():
            segments[f"close1x2:{key}"] = {
                **seg,
                "crossed_rw": seg["crossed_bh"],
                "face": READING_R2,
                "correction": "bh-stepup",
            }
    r3 = readings[READING_R3]
    if r3["status"] == STATUS_DRIFT:
        segments[R3_FINDING_KEY] = {
            **r3["pool"]["finding"],
            "crossed_rw": r3["crossed"],
            "face": READING_R3,
            "correction": "single-test",
        }
    if not segments:
        return
    edge_scan.insert_findings(
        conn,
        scanner=SCANNER,
        window=window_key,
        segments=segments,
        extra_notes={"face_window": f"{window_from}..{window_end}"},
    )


def latest_h8_face(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """
    读面：最新周读观测行（晨检项消费；无行=None——未首跑不绿冒充）。

    最新=window_key 字典序（周键零填充 2 位，年-周单调）；同键重跑
    REPLACE，回填旧周不顶替最新周（anchor_sentinel.latest_week_face
    同款语义）。
    """
    row = conn.execute(
        """
        SELECT window_key, payload, created_at FROM edge_observations
        WHERE scanner = ?
        ORDER BY window_key DESC LIMIT 1
        """,
        (SCANNER,),
    ).fetchone()
    if row is None:
        return None
    return {
        "window_key": str(row[0]),
        "created_at": str(row[2]),
        "payload": json.loads(str(row[1])),
    }


def crossed_keys(report: dict[str, Any]) -> list[str]:
    """
    周报 payload → 越门读数键清单（晨检红态 detail 的 scope 用）。

    键与 ``_land_findings`` 的 findings 键同构（R2 带 close1x2: 前缀、
    R3=R3_FINDING_KEY 单键——correctness F1：R3-only 触发时红面不得空 scope）。
    """
    keys: list[str] = []
    readings: dict[str, Any] = report.get("readings", {})
    for name in READINGS:
        reading: dict[str, Any] = readings.get(name, {})
        if name == READING_R3:
            if reading.get("crossed"):
                keys.append(R3_FINDING_KEY)
            continue
        raw: Any = reading.get("crossed_rw") or reading.get("crossed_bh") or ()
        prefix = "close1x2:" if name == READING_R2 else ""
        keys.extend(f"{prefix}{key}" for key in raw)
    return keys


# 修订 2（2026-11-14 人裁批准）：同向已重扫的 90 日冷却注记。
# 台账=执行重扫时人工落一行 edge_observations（§4.5 执行者=人），
# payload={executed_at, window, segment_keys[, faces, verdicts]}；
# 人裁撤销=追加同 window 键的 {"revoked": true} 行（append-only，REPLACE
# 同键顶替原文档化于修订 2 生效记录）。
RESCAN_LEDGER_SCANNER = "h8-rescan-ledger"
RESCAN_NOTE_DAYS = 90
_RESCAN_LEDGER_SQL = """
SELECT payload FROM edge_observations WHERE scanner = ? ORDER BY created_at DESC
"""


def rescan_annotation(
    conn: sqlite3.Connection, crossed: list[str], *, now: datetime
) -> str | None:
    """
    越门键是否落在某次已执行重扫的冷却内（修订 2 注记态判据，纯读）。

    规则=过去 90 日内存在一条重扫台账行（``revoked`` 行除外）且其
    ``segment_keys`` 覆盖当前全部越门键（同向再触发）⇒ 返回注记文案；
    新键/超期/撤销 ⇒ None（照常红）。门值零放松——注记只降晨检告警
    语义，findings 照落、判门照算。
    """
    if not crossed:
        return None
    rows = conn.execute(_RESCAN_LEDGER_SQL, (RESCAN_LEDGER_SCANNER,)).fetchall()
    for (payload_json,) in rows:
        # 台账行由人手工落库（§4.5）——逐行零容错解析防一行坏数据炸整检
        # （correctness F1：naive 时戳/缺键/坏 JSON 一律跳过，判读向红安全）
        try:
            row = json.loads(str(payload_json))
            if row.get("revoked"):
                continue
            executed = datetime.fromisoformat(str(row["executed_at"]))
            if executed.tzinfo is None:
                executed = executed.replace(tzinfo=UTC)
            keys = {str(k) for k in row["segment_keys"]}
            in_cooldown = 0 <= (now - executed).days <= RESCAN_NOTE_DAYS
            window = str(row["window"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if not in_cooldown:
            continue
        if set(crossed) <= keys:
            return (
                f"慢性趋势已处置-注记态（{window} 重扫 "
                f"{executed.date().isoformat()}，{RESCAN_NOTE_DAYS} 日冷却内"
                "同向不重复告警）"
            )
    return None


def latest_window_keys(conn: sqlite3.Connection, *, limit: int = 2) -> list[str]:
    """读面：最新 k 个周读 window_key（字典序=年-周单调；晨检缺周探测用）。"""
    rows = conn.execute(
        """
        SELECT window_key FROM edge_observations
        WHERE scanner = ?
        ORDER BY window_key DESC LIMIT ?
        """,
        (SCANNER, limit),
    ).fetchall()
    return [str(row[0]) for row in rows]


def week_gap_note(keys: list[str], *, command: str = "goalx h8-drift") -> str | None:
    """
    周键序列缺档探测（纯）：最新两键间跳档 ≥2 周 ⇒ 指名缺周（correctness F3）。

    单周 deferred/失败被次周成功静默吸收的可见性面——8 天新鲜线只盯
    「最新行年龄」，不校验序列连续性。键序=字典序降序（最新在前）。
    command=缺周补跑提示命令（U11 读数面同款周键几何，键面复用）。
    """
    if len(keys) < _GAP_PROBE_KEYS:
        return None
    newest = keys[0]
    second = keys[1]
    prev_year, prev_week = (int(part) for part in second.split("-W"))
    prev_end = date.fromisocalendar(prev_year, prev_week, 7)
    # 上一读数周到最新读数周逐周走，缺的中途周全点名
    missing: list[str] = []
    cursor = prev_end + timedelta(days=1)
    while True:
        iso = cursor.isocalendar()
        key = f"{iso[0]}-W{iso[1]:02d}"
        if key >= newest:
            break
        missing.append(key)
        cursor += timedelta(days=7)
    if not missing:
        return None
    return f"周读缺档 {'、'.join(missing)}（deferred/失败周；按周键补跑 {command}）"
