"""
U11 信号②a 自动腿：分玩法 overround rolling 周读（edge-deep 票 13，E-49）。

E-36 重扫唤醒信号②「JC 规则抽水变化」的读数仪（census §d 缺口 A）——
``h8_drift._parse_jc_terminal`` 玩法面的泛化：had/hhad/ttg/crs/hafu 五玩法
末笔 Σ(1/SP)（had/hhad=h/d/a 三格（hhad 另带 goalLine 盘口，不入和）、
ttg=s0..s7 八格剔 ``sNf`` 封盘旗、crs 31 格、hafu 9 格——票 16 键结构），
数据源=H8 R1 同一 bronze 十年自包含面（sp_history latest-per-sid，
2016–2026；装载核心复用 ``h8_drift.load_bronze_jc_payloads``）。

读数（周拍，window_key=ISO 周键）：滚动 90 日窗（止于读数周周日）vs
紧邻前 90 日窗的分玩法 overround 均值位移；门=|Δmean| > 2·SE_合成
（样本 SE=stdev/√n，双侧 n≥地板 100）。断点史即回溯校验锚——
``era_face`` 纯函数出断点前后等窗读数：2019-02-11（73%→71%）与
2020-11-01（71%→70%）在 bronze 面内须可复检出；2014-10-01 断点早于
bronze 面（2016 起）**不可复检**，如实注记、挂 lottery.gov.cn 公告页
存档补核（本票爬拍薄面）。

红线（spec U11 US22「非 EV 面」）：监测读数不当搜索手段（E-34）、不进
三窗、不产候选——本模块只落 ``edge_observations``（scanner=
'jc-overround'，**键另起勿复用 'h8'**），永不写 ``edge_findings``。
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Iterable
from datetime import date, timedelta
from statistics import fmean, stdev
from typing import Any, cast

from goalx_backend.evaluation import edge_scan
from goalx_backend.evaluation.h8_drift import load_bronze_jc_payloads, week_window

#: 读数面身份（edge_observations 的 scanner 键；与 "h8" 分立）
SCANNER = "jc-overround"

#: 五玩法（票 16 全档键结构：had/hhad 三格、ttg 八格剔 sNf、crs 31 格、hafu 9 格）
PLAYS: tuple[str, ...] = ("had", "hhad", "ttg", "crs", "hafu")
_HAD_KEYS: tuple[str, ...] = ("h", "d", "a")
_TTG_KEYS: tuple[str, ...] = tuple(f"s{i}" for i in range(8))
_HAFU_KEYS: tuple[str, ...] = ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa")
_CRS_KEYS: tuple[str, ...] = (
    "s-1sh",
    "s-1sd",
    "s-1sa",
    "s00s00",
    "s00s01",
    "s00s02",
    "s00s03",
    "s00s04",
    "s00s05",
    "s01s00",
    "s01s01",
    "s01s02",
    "s01s03",
    "s01s04",
    "s01s05",
    "s02s00",
    "s02s01",
    "s02s02",
    "s02s03",
    "s02s04",
    "s02s05",
    "s03s00",
    "s03s01",
    "s03s02",
    "s03s03",
    "s04s00",
    "s04s01",
    "s04s02",
    "s05s00",
    "s05s01",
    "s05s02",
)
KEYS_BY_PLAY: dict[str, tuple[str, ...]] = {
    "had": _HAD_KEYS,
    "hhad": _HAD_KEYS,
    "ttg": _TTG_KEYS,
    "crs": _CRS_KEYS,
    "hafu": _HAFU_KEYS,
}

# ---- 冻结常量（读数判据先于读数冻结；清单外自由度=零） ----
WINDOW_DAYS = 90  # 滚动窗宽（win 与 prev 两窗等宽紧邻）
GATE_SE = 2.0  # 位移门倍数（|Δmean| > GATE_SE·SE_合成）
MIN_N = 100  # 双侧面级覆盖地板（按玩法各判）
ERA_HALF_DAYS = 90  # 断点回溯校验的等窗半宽（era_face 缺省）

#: 读数三态（监测状态机：黄=覆盖不足不判门；红=位移越门=信号②唤醒读数）
STATUS_OK = "ok"
STATUS_INSUFFICIENT = "insufficient"
STATUS_DRIFT = "drift"

#: bronze 面不可读注记（成因分立：面源故障 ≠ 供给间歇——宁缺毋假）
BRONZE_ERROR_NOTE = "JC 十年面不可读（bronze 缺席/损坏）。宁缺毋假。"


def to_sp(value: object) -> float | None:
    """SP 数值化；None/≤1.0/坏值 → None（弃锚口径，票 16 同式）。"""
    if value is None:
        return None
    try:
        number = float(str(value))
    except ValueError:
        return None
    return number if number > 1.0 else None


def playtype_terminal(payload: dict[str, Any], play: str) -> tuple[str, float] | None:
    """
    单场单玩法终值解析（``_parse_jc_terminal`` 玩法面泛化）。

    末笔=``oddsHistory.{play}List`` 最后一行；overround=该玩法全档位
    Σ(1/SP)——任一档位缺/≤1 弃锚（不冒充部分和）；日=末笔 updateDate。
    空玩法列表（非 JC 面/未开售历史）=合法空 → None。
    """
    history = cast("dict[str, Any]", payload.get("oddsHistory") or {})
    rows = cast("list[dict[str, Any]]", history.get(f"{play}List") or [])
    if not rows:
        return None
    close = rows[-1]
    day = str(close.get("updateDate") or "")
    if not day:
        return None
    total = 0.0
    for key in KEYS_BY_PLAY[play]:
        sp = to_sp(close.get(key))
        if sp is None:
            return None
        total += 1.0 / sp
    return day, total


def terminal_overrounds(
    payloads: Iterable[dict[str, Any]],
) -> tuple[dict[str, list[tuple[str, float]]], dict[str, Any]]:
    """面装载：逐玩法 (day, overround) 列 + 覆盖账（玩法缺席如实分列）。"""
    by_play: dict[str, list[tuple[str, float]]] = {play: [] for play in PLAYS}
    coverage: dict[str, Any] = {"n_bronze": 0, "n_parsed": dict.fromkeys(PLAYS, 0)}
    for payload in payloads:
        coverage["n_bronze"] += 1
        for play in PLAYS:
            parsed = playtype_terminal(payload, play)
            if parsed is not None:
                by_play[play].append(parsed)
                coverage["n_parsed"][play] += 1
    return by_play, coverage


# ---- 纯函数：位移门 / 断点 era 面（测试直证） ----


#: 样本 SE 可算的最小样本量（n<2 时 SE=0——常数位移如实越门）
_SE_MIN_N = 2


def _mean_face(values: list[float]) -> dict[str, float | int]:
    """样本均值面（纯）：n/mean/se（SE=stdev/√n）。"""
    n = len(values)
    se = stdev(values) / math.sqrt(n) if n >= _SE_MIN_N else 0.0
    return {"n": n, "mean": fmean(values) if values else float("nan"), "se": se}


def overround_gate(
    win_values: list[float], prev_values: list[float], *, min_n: int | None = None
) -> dict[str, Any]:
    """
    位移门（纯）：滚动窗 vs 紧邻前窗的 overround 均值位移判定。

    disp=mean_win−mean_prev，SE_合成=√(SE_win²+SE_prev²)（样本 SE）；
    越门=双侧 n≥地板 且 |disp| > GATE_SE·SE_合成。覆盖不足=黄不判门。
    """
    floor = MIN_N if min_n is None else min_n
    win = _mean_face(win_values)
    prev = _mean_face(prev_values)
    se_combined = math.sqrt(float(win["se"]) ** 2 + float(prev["se"]) ** 2)
    disp = float(win["mean"]) - float(prev["mean"])
    crossed = (
        win["n"] >= floor and prev["n"] >= floor and abs(disp) > GATE_SE * se_combined
    )
    if crossed:
        status = STATUS_DRIFT
    elif win["n"] < floor or prev["n"] < floor:
        status = STATUS_INSUFFICIENT
    else:
        status = STATUS_OK
    return {
        "n_win": win["n"],
        "n_prev": prev["n"],
        "mean_win": round(float(win["mean"]), 6) if win_values else None,
        "mean_prev": round(float(prev["mean"]), 6) if prev_values else None,
        "disp": round(disp, 6) if win_values and prev_values else None,
        "se": round(se_combined, 6),
        "threshold": round(GATE_SE * se_combined, 6),
        "crossed": crossed,
        "status": status,
    }


def era_face(
    day_values: list[tuple[str, float]],
    break_day: str,
    *,
    days: int = ERA_HALF_DAYS,
    min_n: int | None = None,
) -> dict[str, Any]:
    """
    断点回溯校验面（纯）：[bp−days, bp) vs [bp, bp+days) 等窗均值位移。

    2019-02-11 / 2020-11-01 断点复检的判据面（bronze 只读快照上跑，
    结果进报告不进库）；2014-10-01 早于 bronze 面不可复检（调用方注记）。
    """
    floor = MIN_N if min_n is None else min_n
    before_from = (date.fromisoformat(break_day) - timedelta(days=days)).isoformat()
    after_to = (date.fromisoformat(break_day) + timedelta(days=days)).isoformat()
    before = [v for day, v in day_values if before_from <= day < break_day]
    after = [v for day, v in day_values if break_day <= day < after_to]
    gate = overround_gate(after, before, min_n=floor)
    return {
        "breakpoint": break_day,
        "days": days,
        "mean_before": gate["mean_prev"],
        "mean_after": gate["mean_win"],
        "n_before": gate["n_prev"],
        "n_after": gate["n_win"],
        "disp": gate["disp"],
        "se": gate["se"],
        "threshold": gate["threshold"],
        "crossed": gate["crossed"],
        "status": gate["status"],
    }


# ---- 周读编排：分玩法读数 + 留痕（observations only） ----


def compute_overround_week(
    payloads: Iterable[dict[str, Any]],
    iso_year: int,
    iso_week: int,
    *,
    bronze_error: bool = False,
) -> dict[str, Any]:
    """
    周读（纯）：五玩法 win/prev 双窗读数面。

    win=[读数周周日−89, 周日]，prev=紧邻前 90 日窗；day=各玩法末笔
    updateDate。面级状态=任一玩法越门即 drift、全玩法覆盖不足即
    insufficient；分玩法状态在 ``plays`` 内分列。bronze 不可读=
    insufficient + 成因注记（不冒充供给间歇）。
    """
    window_from, window_end = week_window(iso_year, iso_week)
    prev_end = (date.fromisoformat(window_from) - timedelta(days=1)).isoformat()
    prev_from = (
        date.fromisoformat(window_from) - timedelta(days=WINDOW_DAYS)
    ).isoformat()
    window_key = f"{iso_year}-W{iso_week:02d}"
    by_play, coverage = terminal_overrounds(payloads)
    plays: dict[str, dict[str, Any]] = {}
    for play in PLAYS:
        values = by_play[play]
        win_values = [v for day, v in values if window_from <= day <= window_end]
        prev_values = [v for day, v in values if prev_from <= day <= prev_end]
        plays[play] = overround_gate(win_values, prev_values)
    if bronze_error:
        statuses = [STATUS_INSUFFICIENT]
    elif any(p["crossed"] for p in plays.values()):
        statuses = [STATUS_DRIFT]
    elif all(p["status"] == STATUS_INSUFFICIENT for p in plays.values()):
        statuses = [STATUS_INSUFFICIENT]
    else:
        statuses = [STATUS_OK]
    report: dict[str, Any] = {
        "face": "jc-overround-weekly",
        "iso_year": iso_year,
        "iso_week": iso_week,
        "window_key": window_key,
        "window": {"from": window_from, "to": window_end, "days": WINDOW_DAYS},
        "prev": {"from": prev_from, "to": prev_end, "days": WINDOW_DAYS},
        "gate": {"gate_se": GATE_SE, "min_n": MIN_N, "window_days": WINDOW_DAYS},
        "plays": plays,
        "coverage": coverage,
        "status": statuses[0],
    }
    if bronze_error:
        report["note"] = BRONZE_ERROR_NOTE
    return report


def land_week(conn: sqlite3.Connection, report: dict[str, Any]) -> None:
    """
    留痕：``edge_observations``（scanner='jc-overround'，同周键 REPLACE）。

    红线接线：本读数面**无 findings 落账路径**（越门=信号②唤醒读数，
    人裁消费——rescan_signals/晨检只读，不产候选）。
    """
    edge_scan.record_observation(conn, SCANNER, str(report["window_key"]), report)
    conn.commit()


def latest_overround_face(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """读面：最新周读观测行（晨检/四信号面消费；无行=None——未首跑不绿冒充）。"""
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


def latest_window_keys(conn: sqlite3.Connection, *, limit: int = 2) -> list[str]:
    """读面：最新 k 个周读 window_key（字典序=年-周单调；晨检缺周探测用）。"""
    rows = conn.execute(
        """
        SELECT window_key FROM edge_observations
        WHERE scanner = ? ORDER BY window_key DESC LIMIT ?
        """,
        (SCANNER, limit),
    ).fetchall()
    return [str(row[0]) for row in rows]


__all__ = [
    "BRONZE_ERROR_NOTE",
    "ERA_HALF_DAYS",
    "GATE_SE",
    "KEYS_BY_PLAY",
    "MIN_N",
    "PLAYS",
    "SCANNER",
    "STATUS_DRIFT",
    "STATUS_INSUFFICIENT",
    "STATUS_OK",
    "WINDOW_DAYS",
    "compute_overround_week",
    "era_face",
    "land_week",
    "latest_overround_face",
    "latest_window_keys",
    "load_bronze_jc_payloads",
    "overround_gate",
    "playtype_terminal",
    "terminal_overrounds",
    "to_sp",
]
