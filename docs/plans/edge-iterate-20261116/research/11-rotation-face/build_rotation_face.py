#!/usr/bin/env python3
"""票 11 轮换/状态转换特征面装配+派生+覆盖账（Seam 3 研究脚本，不进生产测试）。

规格=冻结预注册 docs/plans/edge-iterate-20261116/prereg/08-rotation-state-draft.md
（2026-11-17 人裁批准）。本脚本零新增规格自由度；实现层约定（预注册未显式
钉死处）逐一备案于本头（骨架=build_coach_face.py E-44 头注同款约定的本线
移植；探针实测数=2026-11-17 本票运行票首件核实）：

数据面（全只读，零网络零写库）：
- corpus duckdb（~/goalx-data/duckdb/corpus.duckdb）：match_features（universe
  +轮换邻场域）+match_detail（XI 在场标记/阵型，审计侧）；
- bronze 源T match_detail（~/goalx-data/bronze/srct/match_detail.ndjson.gz，
  108,296 行）：home/away_starters 玩家 pid 集=①事实层（11+11 行入特征面，
  sid 直连 corpus）；
- bronze JC SP 史（~/goalx-data/bronze/jc/sp_history.ndjson.gz）：had 末笔
  三向+末笔时刻=q 锚与 PIT 守卫输入（E-40 同源；build_face 仪器复用）；
- 桥=研究库 jc_srct_identity（tier∈{tier1,tier2,tier4} ∧ linked，票面口径；
  快照只读）；
- 赛前积分=主库 prematch_standings（E-48 H13 重建件，快照只读）。

口径钉死（脚本头+覆盖账双写；探针 2026-11-17 实测支撑）：
1. **切片**：英伦合并=英超+英冠（主切片；苏超不在面=prematch_standings 无
   行+JC 锚 2022/23 断供双缺，E-44 §4.3 先例）；E0英超/E1英冠次切片。
2. **窗**：E-40 三窗（搜索 2016/17–2021/22 / 验证 2022/23–2023/24 / 确认
   2024/25–2025/26，season 键=语料）；2015/16=热身不入面、2026/27 不入窗。
3. **XI 面**：11+11 starters 行入特征面；2019/20–2023/24 曾按「源侧无
   名单死区」（E-15 冻结根因）处理——票 07 考古证伪：raw 存档页 100% 在
   且名单齐全，空列=v1/v3 双解析 bug（edge-correct 票 11 已修，bronze
   回补后死区入面；覆盖账逐窗如实计数）。
4. **PIT 守卫（prereg §3）**：末笔时刻=bronze sp_history hadList 末笔
   updateDate+updateTime（E-40 同源——与 q 锚同一物理事件；prereg §3 点名
   的 corpus jc_sp_change_event 不承担守卫输入：该表 kickoff 大多 NULL 且
   其事件流不含 bronze 快照的赛后终值晚笔——交叉审计 52/5,720 例 bronze
   末笔晚数小时至数日=赛后终值记录形态，该类被 bronze 口径 PIT 滤〔末笔≥
   kickoff 弃用〕保守剔除）；合格=0 < kickoff−末笔 ≤ 75min（XI 典型公布
   −75±30min 先于收盘可观测；凌晨场停售远早于 XI 被剔除）；末笔≥kickoff=
   PIT 违例弃用+计数（E-40 同款）。
5. **守卫误分类率估计（票面验收件；修复件 5=分时代公布带）**：XI 公布
   提前量 s 分布按时代取带（票 07 §6 文献面考据，媒体转引官方公告）——
   英超 2024/25 季起 −75min、EFL 2025/26 季起 −75min、此前数十年 −60min，
   各叠加源站转发抖动 ±30min（−75 时代 s~U[45,105]、−60 时代 s~U[30,90]）。
   误分类 P(XI 晚于末笔)=P(s<t)=0 若 t≤带下沿，否则 (t−带下沿)/60。
   旧统一 U[45,105] 假设对 −60 时代早季系统性低估（t=60 实 0.5 旧记
   0.25；t=75 实 0.75 旧封顶 0.5）——旧读数 5.06% 以旧带中心 75 计。
   报告合格场均值+分时代均值+at-risk 份额。假设依赖如实声明（E-15 前向
   真值探针积累后可回校，prereg §5）。
6. **轮换邻场域**：corpus 全域（英超/英冠/苏超/欧冠杯/欧罗巴杯等 corpus
   在库联赛∩XI 面）同队相邻场=decade_team_schedule 同队相邻场语义；该表
   研究库实为 0 行（未重建）——邻场索引由 corpus match_features 直接派生
   （decade_team_schedule 重建源同为 corpus，data/decade_context.py rebuild）
   =同源口径。**队名折叠=剥除中立场标记「(中)」后缀**（srct_identity 同站
   折同款；correctness 复查实证：桑德兰(中)/赫尔城(中) 变体行会裂流——
   折后并流，变体行数入覆盖账）；跨季改名（莱切斯特城→莱斯特城类）不折
   （受控别名域），落入 XI 死区零效应如实入账。prev=该队 kickoff 严格早于
   当场的最近一场 XI 在场比赛；国内杯赛（英足总杯/英联赛杯）不在 corpus=
   已声明边界（prereg §5 未搜索项）。**修复件 4c（票 11）**：prev/recent
   链加边界两守卫——同季（跨季邻场=转会/死区断流）+ 逐链间隔 ≤45 天
   （PREV_MAX_GAP_DAYS，阈依据：2022 世界杯暂停 38 天=历史最长赛季内
   停摆、国际窗/冬歇 ~2 周、补赛推迟 4-6 周——45 天全覆盖，跨季夏休
   ≥90 天与票 07 §4③ 实测最大 3,381 天病态链全截断）；被边界截断=prev
   置 None 退回+覆盖账单列 prev_boundary_truncated_sides（截断≠真无）。
7. **①轮换幅度（判读步）**：z=首发变动数按出场序列加权——对每个被轮出
   球员 p∈XI_prev∖XI_cur，w_p=当场比赛之前该队最近 ≤8 场 XI（含上一场）
   中 p 首发场次占比（分母=min(8, 场数)；场数 0 ⇒ w≡0）；rotation_
   weighted=Σw_p；主−客差进入。替补深度/阵型变更=伴随描述臂（prereg §2①
   点名两臂）；未加权变动数=①自身基础量（「首发变动数」本体的未加权形）
   随账共报，均不进判读族。
8. **②状态转换（判读步，6 特征主−客差；修复件 4a/4b）**：线位（写死）——
   E0 {冠军线=第1, 欧战线=第5, 安全线=第17, 降级线=第18}；E1 {冠军线=第1,
   欧战线→直接升级线=第2（E1 无欧战资格，结构类比线，此处声明）, 安全线
   =第21, 降级线=第22}。线分=as-of 联赛积分表第 r 顺位分——as-of 表由
   prematch_standings 重建（同季同联赛；当季首场前=0 分；构造性 PIT）。
   **修复件 4a（防四线坍缩）+批修 F6（统一量纲）**：dist_k=(自身赛前分−
   线分)/(线分+1)（C=1 防 0 分线除零——拉普拉斯式 +1，全线同一公式族
   同一比率量纲；旧口径线分>0 走 (own−line)/线分、=0 裸绝对差混形）——
   绝对差 own−line 在主−客差下线分消去、四列恒等积分差（票 07 §4②
   原函数钉死四列全 10.0，单自由度），相对形保号（≥线正）、零点=踩线、
   对线松紧敏感，「接近哪条线」状态在差形式下存活。
   **修复件 4b（真 as-of）+批修 F3（排除窗锚 t）**：他队 as-of 分=该队
   t 之后首行的 pts_pre（=t 前全部已赛分）；该队 t 前最近场 kickoff>
   t−12h（同赛日早场/进行中场）⇒ 战果不可观测，退该场赛前分（与
   prematch 表 12h 赛日窗同口径——旧窗锚下一行 kickoff：19:30 场进行
   中 pts_asof(20:00) 已含其最终战果=前视+口径分裂）；季末无后续行且
   末场 12h 窗外=末行 pts_pre+末场战果分（corpus 赛果查表）——旧「t
   前最近行 pts_pre」缺最近一轮战果（一轮滞后，票 07 §4① 实证），已废。
   特征：dist_{title,europe,safety,relegation}（线分
   相对形）；lines_crossed=自上一已赛场到本场跨线数 Σ|above_now−
   above_prev|（above=自身分≥线分，绝对分判跨线；当季首场=None→置零
   退回）；prog_x_nearest=played_pre/轮数（E0=38/E1=46）×最近线带符号
   距离（并列取线序 title→europe→safety→relegation 先者）。
9. **③资格（停赛/伤停/欧战注册）**：库内无数据（E-57 已裁）——规格注册
   不判读（E-40 ③b 先例），本面不装配。
10. **读数样本（判读前置）**：步级=锚（过守卫）∧该步特征双侧覆盖；面级
    四重交（票面）=锚∧守卫∧XI（当+链）∧standings——覆盖账逐切片×逐窗
    计数，≥200 进读数（E-44 联合面版）。
11. **特征进入形式**=主队−客队差（E-40 同款）；缺失→None=置零退回上一
    步+覆盖账单列，不插补。

产物：
- reports/11-rotation-face.coverage.json（机器账：universe/XI 审计/桥锚/
  守卫+误分类估计/standings/逐切片×逐窗四重交与步级覆盖+特征三态+门槛）；
- stdout 摘要表（人读报告素材，钉进 reports/11-rotation-face.md）。

--stage selftest=小 fixture 断言（守卫窗/误分类/出场序列权/线分顺位/状态
特征各钉一例，独立手算期望值）；--stage build=全量装配+覆盖账。
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb

HERE = Path(__file__).resolve().parent
BACKEND_SRC = HERE.parents[4] / "apps" / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))
_E40_FACE_DIR = HERE.parents[2] / "edge-research-20261112" / "research" / "10-feature-surface"
sys.path.insert(0, str(_E40_FACE_DIR))

from build_face import WINDOW_BY_SEASON, bj_ms, load_jc_bronze  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
CORPUS_DEFAULT = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BRONZE_SRCT_DEFAULT = Path.home() / "goalx-data" / "bronze" / "srct" / "match_detail.ndjson.gz"
BRONZE_JC_DEFAULT = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
RESEARCH_DEFAULT = Path("/tmp/rotation-face/goalx-research-ro.db")
MAIN_DEFAULT = Path("/tmp/rotation-face/goalx-ro.db")
REPORTS_DIR = HERE.parents[1] / "reports"
CACHE = HERE / "_cache"

GB_LEAGUES = ("英超", "英冠")  # 主切片域（苏超不进面，头注 §1）
SLICES: dict[str, tuple[str, ...]] = {
    "英伦合并": ("英超", "英冠"),
    "E0英超": ("英超",),
    "E1英冠": ("英冠",),
}
#: PIT 守卫窗（prereg §3：kickoff−末笔 ≤75min；末笔≥kickoff=违例弃用）
GUARD_MIN = 75
#: XI 公布带半宽（抖动 ±30min；票 07 §6 分时代考据）
XI_BAND_JITTER_MIN = 30
#: 分时代公布中心（票 07 §6 文献面考据，媒体转引官方公告）：英超 2024/25
#: 季起 −75min（2024-06 宣布）、EFL 2025/26 季起 −75min，此前数十年 −60min
XI_ANNOUNCE_75_MIN_SEASON: dict[str, str] = {"英超": "2024-25", "英冠": "2025-26"}
#: ①出场序列权窗口：当场比赛之前该队最近 ≤8 场 XI（含上一场；头注 §7）
REGULARITY_WINDOW = 8
#: prev-XI 邻场链边界（票 11 修复件 4c；票 07 §4③ 普查：无边界时确认窗
#: 3.6% 侧 prev 跨季、最大间隔 3,381 天≈9.3 年——2015/16→2024/25 跨死区
#: 病态链）。阈=45 天：覆盖赛程内一切正常间隔（国际比赛窗 ~2 周、冬歇
#: ~2 周、2022 世界杯暂停 38 天=历史最长赛季内停摆、补赛推迟 4-6 周），
#: 截断跨季（夏休 ≥90 天）与病态跨死区/转会断流；超出→prev/recent 置
#: None 退回+覆盖账单列
PREV_MAX_GAP_DAYS = 45
#: ②线距平滑常数（correctness F6）：统一变换 (own−line)/(line+C)，C=1
#: ——防 0 分线（早季/榜尾线）除零的拉普拉斯式 +1 伪计数；全线同一公式
#: 族同一比率量纲（旧口径 0 分线退化裸绝对差与 >0 线 (own−line)/line
#: 混形——lines{40,20,0,0} own=20 时 dist 含两个 20.0「分」列）
LINE_DIST_C = 1
#: ②as-of 排除窗（correctness F3）：窗锚在 t 而非下一行 kickoff——该队
#: t 前最近一场 kickoff>t−12h（同赛日早场/进行中场）⇒ 其战果不可观测，
#: 退用该场赛前分；12h=prematch_standings 赛日窗同口径
#: （MATCHDAY_WINDOW_HOURS，票 29 §C 定峰）——消除面内自身侧（表
#: pts_pre）与他队线分（旧下一行锚）的 12h 口径分裂
ASOF_EXCLUDE_WINDOW_MS = 12 * 3_600_000
#: ②线位（1-based 联赛表顺位；E1 欧战线→直接升级线=头注 §8 声明）
LINE_RANKS: dict[str, dict[str, int]] = {
    "英超": {"title": 1, "europe": 5, "safety": 17, "relegation": 18},
    "英冠": {"title": 1, "europe": 2, "safety": 21, "relegation": 22},
}
LINE_ORDER = ("title", "europe", "safety", "relegation")
TOTAL_ROUNDS: dict[str, int] = {"英超": 38, "英冠": 46}
#: 预注册消融序特征清单（①轮换幅度→②状态转换；③资格=注册不判读不装配）
FEATURES_1 = ("rotation_weighted_diff",)
FEATURES_2 = (
    "dist_title_diff",
    "dist_europe_diff",
    "dist_safety_diff",
    "dist_relegation_diff",
    "lines_crossed_diff",
    "prog_x_nearest_diff",
)
ALL_FEATURES = (*FEATURES_1, *FEATURES_2)
DESC_FEATURES = (
    "rotation_count_diff",
    "bench_depth_diff",
    "formation_change_diff",
)
ALL_WINDOWS = ("搜索", "验证", "确认", "热身2015-16", "未入窗2026-27")


# --------------------------------------------------------------- 数据记录


@dataclass(frozen=True)
class XiRow:
    """一场 XI 事实行（bronze srct match_detail；pid 集=首发身份）。"""

    sid: str
    home_pids: frozenset[str]
    away_pids: frozenset[str]
    home_bench_n: int
    away_bench_n: int
    home_formation: str | None
    away_formation: str | None


@dataclass(frozen=True)
class AdjacentEntry:
    """轮换邻场索引一行（team_idx 元素；corpus 全域∩XI 面）。"""

    kickoff_ms: int
    sid: str
    side: str  # home | away（该队在该场的侧）
    season: str  # 当季边界判据（修复件 4c：prev/recent 不跨季）


@dataclass(frozen=True)
class TeamStream:
    """一队的 XI 在场比赛流（kickoff 升序）+bisect 键列（预计算）。"""

    entries: tuple[AdjacentEntry, ...]
    keys: tuple[tuple[int, str], ...]  # (kickoff_ms, sid)，与 entries 同序


@dataclass(frozen=True)
class StandRow:
    """prematch_standings 一行（team×sid）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    team: str
    pts_pre: int
    played_pre: int


@dataclass(frozen=True)
class SideFace:
    """一侧的轮换+状态面（None=面缺→置零退回+覆盖账单列）。"""

    rotation_weighted: float | None = None  # ① 判读
    rotation_count: int | None = None  # ① 基础量（未加权，随账共报）
    bench_depth: int | None = None  # 描述臂
    formation_change: float | None = None  # 描述臂（formation 任一侧缺=None）
    dist: dict[str, float] | None = None  # ② LINE_ORDER→线分相对距离（修复件 4a）
    lines_crossed: float | None = None  # ② 当季首场=None
    prog_x_nearest: float | None = None  # ②
    prev_truncated: bool = False  # 修复件 4c：prev 链被当季/间隔边界截断


@dataclass(frozen=True)
class PrevLink:
    """prev-XI 邻场搜索结果（修复件 4c：边界守卫后的链）。"""

    prev: AdjacentEntry | None
    recent: list[frozenset[str]]  # 近→远（含上一场；同季且逐链 ≤PREV_MAX_GAP_DAYS）
    truncated: bool  # 有可跳过的邻场但被边界截断（区别于真无邻场）


@dataclass(frozen=True)
class RotationRow:
    """一场的轮换/状态面行（特征=主−客差；z 缺失→None=贡献置零）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    anchored: bool  # 桥∧PIT∧守卫（头注 §4——守卫内嵌于锚）
    z: dict[str, float | None]  # ①+② 判读特征（差形式）
    desc: dict[str, float | None]  # 伴随描述臂（差形式）
    prev_truncated_sides: int = 0  # 修复件 4c：被当季/间隔边界截断的侧数（0-2）


def fold_team_name(name: str) -> str:
    """(中) 中立场标记剥除（srct_identity 同站折同款；头注 §6——correctness
    复查实证变体行裂流后引入）。"""
    return name[: -len("(中)")] if name.endswith("(中)") else name


# --------------------------------------------------------------- 纯函数（selftest 钉口径）


def guard_minutes(kickoff_ms: int, published_ms: int) -> float | None:
    """末笔提前量（分钟）；末笔≥kickoff=None（PIT 违例，弃用+计数）。"""
    if published_ms >= kickoff_ms:
        return None
    return (kickoff_ms - published_ms) / 60_000


def guard_ok(minutes: float | None) -> bool:
    """守卫合格=0 < 提前量 ≤ 75min（头注 §4）。"""
    return minutes is not None and 0 < minutes <= GUARD_MIN


def xi_band(league: str, season: str) -> tuple[float, float]:
    """分时代 XI 公布带 (low, high) min（票 07 §6 考据；头注 §5 修复件）。

    英超 2024/25 季起 −75min、EFL 2025/26 季起 −75min，此前 −60min；叠加
    源站转发抖动 ±XI_BAND_JITTER_MIN。−60 时代带 U[30,90]——旧统一
    U[45,105] 对早季中心错置，t∈(60,75] 的合格场误分类被系统性低估。
    """
    center = 75.0 if season >= XI_ANNOUNCE_75_MIN_SEASON.get(league, "\uffff") else 60.0
    return (center - XI_BAND_JITTER_MIN, center + XI_BAND_JITTER_MIN)


def xi_era_label(league: str, season: str) -> str:
    """守卫误分类账的时代标签（公布带中心）。"""
    low, high = xi_band(league, season)
    return f"{league} {season} 带[{low:.0f},{high:.0f}]"


def xi_misclass_prob(guard_min_value: float, league: str, season: str) -> float:
    """
    P(XI 公布晚于末笔 | 守卫合格)——s ~ U[band]（分时代，头注 §5）。

    误分类 ⇔ XI 提前量 s < 末笔提前量 t ⇒ P=0 若 t≤low，否则 (t−low)/带宽
    （守卫 t≤75 ⇒ −75 时代 P≤0.5、−60 时代 P≤0.75）。
    """
    low, high = xi_band(league, season)
    if guard_min_value <= low:
        return 0.0
    return min(1.0, (guard_min_value - low) / (high - low))


def regularity_weights(
    recent: list[frozenset[str]], rotated_out: frozenset[str], window: int = REGULARITY_WINDOW
) -> dict[str, float]:
    """
    出场序列权（头注 §7）：p 在「当场比赛之前最近 ≤window 场该队首发集」
    （recent=近→远序，含上一场）中的首发占比；分母=min(window, len(recent))，
    recent 空 ⇒ 全 0。
    """
    denom = min(window, len(recent))
    if denom == 0:
        return {p: 0.0 for p in rotated_out}
    head = recent[:denom]
    return {p: sum(1 for xi in head if p in xi) / denom for p in rotated_out}


def rotation_weighted_value(
    recent: list[frozenset[str]], prev_xi: frozenset[str], cur_xi: frozenset[str]
) -> float:
    """① 判读特征单侧值：Σ_{p∈XI_prev∖XI_cur} w_p（头注 §7）。"""
    return sum(regularity_weights(recent, prev_xi - cur_xi).values())


def line_points_at(sorted_pts: list[int], rank: int) -> int:
    """as-of 积分表第 rank 顺位分（降序第 rank 个；ties=同分同顺位值）。"""
    return sorted_pts[-rank]


def nearest_signed_dist(dist: dict[str, float]) -> float:
    """最近线带符号距离（|距离|并列取 LINE_ORDER 先者，头注 §8）。"""
    key = min(LINE_ORDER, key=lambda k: (abs(dist[k]), LINE_ORDER.index(k)))
    return dist[key]


def _line_dist(own_pts: int, line_pts: int) -> float:
    """
    单侧线距离=统一变换 (own−line)/(line+LINE_DIST_C)（票 11 修复件 4a
    防四线坍缩 + correctness F6 统一量纲）。

    绝对差 own−line 在主−客差下线分消去 ⇒ 四列 dist_*_diff 恒等积分差
    （票 07 §4② 原函数钉死：四列全 10.0）。相对形保号（≥线为正）、
    零点=踩线、对线松紧敏感（同分差在 title 线与降级线的相对量级不同）
    ——「接近哪条线」状态在差形式下存活。分母 +C（C=1）：防 0 分线
    （早季/榜尾线）除零，且全线同一公式族同一比率量纲——旧口径 0 分线
    退化裸绝对差，lines{40,20,0,0} own=20 时 dist 含两个 20.0「分」列
    与 >0 线比率形单位混和（correctness F6）；双 0 分线同值=同名线
    （均为零分带）语义允许。
    """
    return (own_pts - line_pts) / (line_pts + LINE_DIST_C)


def state_features(
    own_pts: int,
    line_pts_now: dict[str, int],
    played_pre: int,
    total_rounds: int,
    prev_own_pts: int | None,
    line_pts_prev: dict[str, int] | None,
) -> dict[str, Any]:
    """② 单侧特征值（dist/lines_crossed/prog_x_nearest；头注 §8+修复件注）。"""
    dist = {k: _line_dist(own_pts, line_pts_now[k]) for k in LINE_ORDER}
    if prev_own_pts is None or line_pts_prev is None:
        crossed: float | None = None  # 当季首场→置零退回
    else:
        crossed = float(
            sum(
                abs(int(own_pts >= line_pts_now[k]) - int(prev_own_pts >= line_pts_prev[k]))
                for k in LINE_ORDER
            )
        )
    prog = played_pre / total_rounds if total_rounds else 0.0
    return {
        "dist": dist,
        "lines_crossed": crossed,
        "prog_x_nearest": prog * nearest_signed_dist(dist),
    }


def _diff(home: float | None, away: float | None) -> float | None:
    """主−客差；任一侧缺失→None（置零退回，由标准化器承担）。"""
    if home is None or away is None:
        return None
    return home - away


# --------------------------------------------------------------- 数据装载（全只读）


def load_all_fixtures(corpus: Path) -> list[dict[str, Any]]:
    """corpus match_features 全联赛已赛行（GB 切片+轮换邻场域共用源）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT m.sid, m.league, m.season, m.kickoff, m.home, m.away,
               m.home_goals, m.away_goals
        FROM match_features m
        WHERE m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL
          AND m.admin_excluded = false AND m.kickoff IS NOT NULL
        ORDER BY m.kickoff, m.sid
        """
    ).fetchall()
    con.close()
    return [
        {
            "sid": str(sid),
            "league": str(lg),
            "season": str(season),
            "kickoff_ms": bj_ms(k),
            "home": str(h),
            "away": str(a),
            "outcome": 0 if int(hg) > int(ag) else 1 if int(hg) == int(ag) else 2,
        }
        for sid, lg, season, k, h, a, hg, ag in rows
    ]


def load_xi_face(bronze: Path) -> dict[str, XiRow]:
    """bronze srct match_detail → sid→XiRow（11+11 行；缓存 JSON）。"""
    CACHE.mkdir(exist_ok=True)
    cache = CACHE / f"xi_face_{bronze.stat().st_size}.json"
    if cache.exists():
        raw = json.loads(cache.read_text(encoding="utf-8"))
        return {
            sid: XiRow(
                sid=sid,
                home_pids=frozenset(r["h"]),
                away_pids=frozenset(r["a"]),
                home_bench_n=r["hb"],
                away_bench_n=r["ab"],
                home_formation=r["hf"],
                away_formation=r["af"],
            )
            for sid, r in raw.items()
        }
    out: dict[str, XiRow] = {}
    total = 0
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            total += 1
            rec = json.loads(line)
            lu = (rec.get("payload") or {}).get("lineup") or {}
            hs, as_ = lu.get("home_starters") or [], lu.get("away_starters") or []
            if len(hs) != 11 or len(as_) != 11:
                continue  # 死区/缺侧行——覆盖账以 corpus xi_ok 侧计数
            meta = (rec.get("payload") or {}).get("meta") or {}
            sid = str(rec["sid"])
            out[sid] = XiRow(
                sid=sid,
                home_pids=frozenset(str(p["pid"]) for p in hs),
                away_pids=frozenset(str(p["pid"]) for p in as_),
                home_bench_n=len(lu.get("home_bench") or []),
                away_bench_n=len(lu.get("away_bench") or []),
                home_formation=meta.get("home_formation"),
                away_formation=meta.get("away_formation"),
            )
    cache.write_text(
        json.dumps(
            {
                sid: {
                    "h": sorted(r.home_pids),
                    "a": sorted(r.away_pids),
                    "hb": r.home_bench_n,
                    "ab": r.away_bench_n,
                    "hf": r.home_formation,
                    "af": r.away_formation,
                }
                for sid, r in out.items()
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    print(f"[xi] bronze {total} 行 → 11+11 特征面 {len(out)} 行（缓存 {cache.name}）")
    return out


def build_team_index(
    all_fixtures: list[dict[str, Any]], xi: dict[str, XiRow]
) -> dict[str, TeamStream]:
    """team → XI 在场比赛流（corpus 全域∩XI 面，kickoff 升序；头注 §6——
    键=剥除「(中)」中立场标记后的队名，变体行并流不裂）。"""
    idx: dict[str, list[AdjacentEntry]] = {}
    for f in all_fixtures:
        if f["sid"] not in xi:
            continue
        idx.setdefault(fold_team_name(f["home"]), []).append(
            AdjacentEntry(f["kickoff_ms"], f["sid"], "home", f["season"])
        )
        idx.setdefault(fold_team_name(f["away"]), []).append(
            AdjacentEntry(f["kickoff_ms"], f["sid"], "away", f["season"])
        )
    return {
        team: TeamStream(
            entries=tuple(sorted(lst, key=lambda e: (e.kickoff_ms, e.sid))),
            keys=tuple(
                (e.kickoff_ms, e.sid) for e in sorted(lst, key=lambda e: (e.kickoff_ms, e.sid))
            ),
        )
        for team, lst in idx.items()
    }


def find_prev_link(
    stream: TeamStream | None,
    pos: int,
    season: str,
    kickoff_ms: int,
    xi: dict[str, XiRow],
) -> PrevLink:
    """
    prev-XI 邻场+出场序列窗搜索（修复件 4c；头注 §6/§7）。

    边界两守卫（票 07 §4③ 普查驱动：无边界时确认窗 3.6% 侧 prev 跨季、
    最大间隔 3,381 天≈9.3 年跨死区）：同季（跨季邻场=转会/死区断流）且
    与上一纳入场间隔 ≤PREV_MAX_GAP_DAYS（阈=45 天依据见常量注记——
    2022 世界杯暂停 38 天为历史最长赛季内停摆）。截断≠真无：有邻场但被
    边界挡下 ⇒ truncated=True（覆盖账单列）；recent 链逐场续判（断点
    即停，不再向更远跳）。pos=当场比赛在流中的 bisect 位。
    """
    if stream is None:
        return PrevLink(prev=None, recent=[], truncated=False)
    prev: AdjacentEntry | None = None
    recent: list[frozenset[str]] = []
    truncated = False
    gap_ms = PREV_MAX_GAP_DAYS * 86_400_000
    anchor_ms = kickoff_ms  # 链锚：上一纳入场的 kickoff（首步=当场）
    for e in reversed(stream.entries[:pos]):
        if e.season != season:
            truncated = truncated or prev is None  # 季前有邻场但跨季——截断
            break  # 更早只会更跨季
        if anchor_ms - e.kickoff_ms > gap_ms:
            if prev is None:
                truncated = True  # 同季但间隔超阈——病态链截断
            break  # recent 链同样不跨长间隔回跳
        px = xi.get(e.sid)
        if px is None:
            continue  # XI 缺的邻场跳过——「XI 在场相邻场」语义（头注 §6）
        pset = px.home_pids if e.side == "home" else px.away_pids
        if prev is None:
            prev = e
        recent.append(pset)
        anchor_ms = e.kickoff_ms
        if len(recent) >= REGULARITY_WINDOW:
            break
    return PrevLink(prev=prev, recent=recent, truncated=truncated)


def load_bridge(research: str | Path) -> dict[str, str]:
    """jc_srct_identity tier1/2/4 linked → sid→jc_match_id（E0/E1 域）。"""
    con = sqlite3.connect(f"file:{research}?mode=ro", uri=True)
    rows = con.execute(
        """
        SELECT sid, jc_match_id FROM jc_srct_identity
        WHERE status='linked' AND tier IN ('tier1','tier2','tier4')
          AND league_srct IN ('英超','英冠')
        """
    ).fetchall()
    con.close()
    out = {str(sid): str(jc) for sid, jc in rows if sid is not None}
    print(f"[bridge] tier1/2/4 linked sid={len(out)}")
    return out


def load_standings(main: str | Path) -> dict[str, list[StandRow]]:
    """prematch_standings GB → (league,season) → 行列（kickoff 升序）。"""
    con = sqlite3.connect(f"file:{main}?mode=ro", uri=True)
    rows = con.execute(
        """
        SELECT sid, league, season, kickoff, team_name, pts_total_pre, played_pre
        FROM prematch_standings WHERE league IN ('英超','英冠')
        """
    ).fetchall()
    con.close()
    by_key: dict[str, list[StandRow]] = {}
    for sid, league, season, kickoff, team, pts, played in rows:
        ms = int(
            datetime.strptime(str(kickoff), "%Y-%m-%d %H:%M:%S")
            .replace(tzinfo=BEIJING)
            .timestamp()
            * 1000
        )
        by_key.setdefault((str(league), str(season)), []).append(
            StandRow(
                sid=str(sid),
                league=str(league),
                season=str(season),
                kickoff_ms=ms,
                team=str(team),
                pts_pre=int(pts),
                played_pre=int(played),
            )
        )
    for lst in by_key.values():
        lst.sort(key=lambda r: (r.kickoff_ms, r.sid))
    return by_key


class StandingsTable:
    """
    as-of 联赛积分表（头注 §8 + 修复件 4b：真 as-of 下一行口径 +
    correctness F3：排除窗锚 t）。

    pts_asof(team, t)=该队 t 之后首行的 pts_pre（=t 前全部已赛分；旧口径
    取 t 前最近行的 pts_pre，缺该队最近一场战果——一轮滞后，票 07 §4①
    原函数实证）。**排除窗锚 t（F3）**：该队 t 前最近一场 kickoff>t−12h
    （同赛日早场/进行中场）⇒ 其战果在 t 时刻不可观测——退用该场赛前分
    pre_list[j−1]（旧口径窗锚在下一行 kickoff：乙 19:30 场进行中时
    pts_asof(20:00) 已含其最终战果=前视；且同日 <12h 早场与 prematch 表
    12h 赛日窗口径分裂）。t 晚于该队季内末行且末场在 12h 窗外（对手已
    完赛收尾轮、战果可观测）⇒ 末行 pts_pre+末场战果分（corpus 赛果，
    result_pts 查表；零新数据）。
    """

    def __init__(
        self, rows: list[StandRow], result_pts: dict[str, dict[str, int]] | None = None
    ) -> None:
        # by_team: team -> (kickoff_ms 列, pts_pre 列, 「赛后分」列)
        # 赛后分[i] = pts_pre[i+1]（下一行赛前分）；末行 = pts_pre+末场战果分
        self.by_team: dict[str, tuple[list[int], list[int], list[int]]] = {}
        team_rows: dict[str, list[StandRow]] = {}
        for r in rows:
            team_rows.setdefault(r.team, []).append(r)
        for team, trs in team_rows.items():
            ms_list = [r.kickoff_ms for r in trs]
            pre_list = [r.pts_pre for r in trs]
            after_list = [r.pts_pre for r in trs[1:]]
            last = trs[-1]
            last_pts = (result_pts or {}).get(last.sid, {}).get(last.team)
            after_list.append(
                last.pts_pre + last_pts if last_pts is not None else last.pts_pre
            )
            self.by_team[team] = (ms_list, pre_list, after_list)
        self.rows_by_sid_team = {(r.sid, r.team): r for r in rows}

    def pts_asof(self, team: str, t_ms: int) -> int:
        state = self.by_team.get(team)
        if state is None:
            return 0
        ms_list, pre_list, after_list = state
        j = bisect_left(ms_list, t_ms)
        # 排除窗锚 t（correctness F3）：t 前最近场 kickoff>t−12h ⇒ 该场
        # 进行中/同赛日，战果 t 时刻不可观测（prematch 表 12h 赛日窗同
        # 口径）——退用该场赛前分；旧口径直接取下一行 pts_pre（窗锚在
        # 下一行 kickoff）把该场战果并入=前视+口径分裂
        if j > 0 and ms_list[j - 1] > t_ms - ASOF_EXCLUDE_WINDOW_MS:
            return pre_list[j - 1]
        if j < len(ms_list):
            return pre_list[j]  # t 之后首行赛前分=t 前全部已赛分（真 as-of）
        return after_list[-1]  # 季末且末场 12h 窗外：末行赛前分+末场战果分

    def own_row(self, sid: str, team: str) -> StandRow | None:
        return self.rows_by_sid_team.get((sid, team))

    def line_pts_asof(self, t_ms: int) -> dict[int, int]:
        """t 时刻全队 as-of 分降序 → rank→分（第 r 顺位分）。"""
        pts = sorted(self.pts_asof(team, t_ms) for team in self.by_team)
        return {rank: pts[-rank] for rank in range(1, len(pts) + 1)}


# --------------------------------------------------------------- 特征装配


def side_face(
    xi_row: XiRow,
    side: str,
    sid: str,
    kickoff_ms: int,
    team: str,
    league: str,
    team_idx: dict[str, TeamStream],
    xi: dict[str, XiRow],
    table: StandingsTable | None,
    *,
    season: str = "",
) -> SideFace:
    """一侧①+②装配（面缺字段留 None=置零退回+覆盖账单列）。"""
    # —— ① 轮换（邻场=XI 在场最近一场；头注 §6/§7+修复件 4c 边界——流键=折叠队名）
    cur = xi_row.home_pids if side == "home" else xi_row.away_pids
    stream = team_idx.get(fold_team_name(team))
    i = bisect_left(stream.keys, (kickoff_ms, sid)) if stream else 0
    link = find_prev_link(stream, i, season, kickoff_ms, xi)
    prev, recent = link.prev, link.recent
    rot = SideFace(prev_truncated=link.truncated)
    if prev is not None:
        px = xi[prev.sid]
        prev_set = px.home_pids if prev.side == "home" else px.away_pids
        form_cur = xi_row.home_formation if side == "home" else xi_row.away_formation
        form_prev = px.home_formation if prev.side == "home" else px.away_formation
        rot = SideFace(
            rotation_weighted=rotation_weighted_value(recent, prev_set, cur),
            rotation_count=11 - len(cur & prev_set),
            bench_depth=(xi_row.home_bench_n if side == "home" else xi_row.away_bench_n),
            formation_change=(
                None if form_cur is None or form_prev is None else float(form_cur != form_prev)
            ),
            prev_truncated=link.truncated,
        )
    # —— ② 状态转换（standings 缺该场行→dist 全 None；头注 §8）
    if table is None:
        return rot
    own = table.own_row(sid, team)
    if own is None:
        return rot
    ranks_now = table.line_pts_asof(kickoff_ms)
    line_now = {k: ranks_now[r] for k, r in LINE_RANKS[league].items()}
    # by_team=3 元组 (ms, pre, after)（修复件 4b）——correctness F1：本
    # 消费点曾仍按 2 元解包，任一含 standings 的 rotation_row 调用即
    # ValueError（build() 必崩）；after 列本点不消费（终端回补仅在
    # pts_asof）
    ms_list, pts_list, _after = table.by_team.get(team, ([], [], []))
    j = bisect_left(ms_list, kickoff_ms)
    if j > 0:  # 同季上一已赛场（该队场次流序=standings 行 kickoff 序）
        prev_t = ms_list[j - 1]
        prev_own = pts_list[j - 1]
        ranks_prev = table.line_pts_asof(prev_t)
        line_prev = {k: ranks_prev[r] for k, r in LINE_RANKS[league].items()}
    else:
        prev_own, line_prev = None, None
    st = state_features(
        own_pts=own.pts_pre,
        line_pts_now=line_now,
        played_pre=own.played_pre,
        total_rounds=TOTAL_ROUNDS[league],
        prev_own_pts=prev_own,
        line_pts_prev=line_prev,
    )
    return SideFace(
        **{
            **rot.__dict__,
            "dist": st["dist"],
            "lines_crossed": st["lines_crossed"],
            "prog_x_nearest": st["prog_x_nearest"],
        }
    )


def rotation_row(
    f: dict[str, Any],
    xi: dict[str, XiRow],
    team_idx: dict[str, TeamStream],
    table: StandingsTable | None,
    anchored_sids: set[str],
) -> RotationRow | None:
    """一场 → 轮换/状态面行（XI 缺场→None）。"""
    xi_row = xi.get(f["sid"])
    if xi_row is None:
        return None
    home = side_face(
        xi_row,
        "home",
        f["sid"],
        f["kickoff_ms"],
        f["home"],
        f["league"],
        team_idx,
        xi,
        table,
        season=f["season"],
    )
    away = side_face(
        xi_row,
        "away",
        f["sid"],
        f["kickoff_ms"],
        f["away"],
        f["league"],
        team_idx,
        xi,
        table,
        season=f["season"],
    )
    z: dict[str, float | None] = {
        FEATURES_1[0]: _diff(home.rotation_weighted, away.rotation_weighted)
    }
    for k in LINE_ORDER:
        z[f"dist_{k}_diff"] = _diff(
            home.dist[k] if home.dist else None, away.dist[k] if away.dist else None
        )
    z["lines_crossed_diff"] = _diff(home.lines_crossed, away.lines_crossed)
    z["prog_x_nearest_diff"] = _diff(home.prog_x_nearest, away.prog_x_nearest)
    desc = {
        "rotation_count_diff": _diff(
            float(home.rotation_count) if home.rotation_count is not None else None,
            float(away.rotation_count) if away.rotation_count is not None else None,
        ),
        "bench_depth_diff": _diff(
            float(home.bench_depth) if home.bench_depth is not None else None,
            float(away.bench_depth) if away.bench_depth is not None else None,
        ),
        "formation_change_diff": _diff(home.formation_change, away.formation_change),
    }
    return RotationRow(
        sid=f["sid"],
        league=f["league"],
        season=f["season"],
        kickoff_ms=f["kickoff_ms"],
        anchored=f["sid"] in anchored_sids,
        z=z,
        desc=desc,
        prev_truncated_sides=int(home.prev_truncated) + int(away.prev_truncated),
    )


# --------------------------------------------------------------- 覆盖账


def window_label(season: str) -> str:
    if season in WINDOW_BY_SEASON:
        return WINDOW_BY_SEASON[season]
    return "热身2015-16" if season == "2015-16" else "未入窗2026-27"


def coverage_account(
    fixtures: list[dict[str, Any]], rows: dict[str, RotationRow]
) -> dict[str, Any]:
    """逐窗 n/XI/锚/步级双侧覆盖/四重交/特征三态（判读前置件）。"""
    by_window: dict[str, dict[str, Any]] = {
        w: {
            "n": 0,
            "xi_ok": 0,
            "anchored": 0,
            "rot_covered": 0,
            "state_covered": 0,
            "four_fold": 0,
            "prev_boundary_truncated_sides": 0,  # 修复件 4c 覆盖账单列
            "features": {},
            "descriptive": {},
        }
        for w in ALL_WINDOWS
    }
    for f in fixtures:
        bucket = by_window[window_label(f["season"])]
        bucket["n"] += 1
        row = rows.get(f["sid"])
        if row is None:
            continue
        bucket["xi_ok"] += 1
        if row.anchored:
            bucket["anchored"] += 1
        bucket["prev_boundary_truncated_sides"] += row.prev_truncated_sides
        rot_ok = row.z[FEATURES_1[0]] is not None
        state_ok = all(row.z[k] is not None for k in FEATURES_2)
        bucket["rot_covered"] += int(rot_ok)
        bucket["state_covered"] += int(state_ok)
        bucket["four_fold"] += int(row.anchored and rot_ok and state_ok)
        for name in ALL_FEATURES:
            entry = bucket["features"].setdefault(name, {"derivable": 0, "zero_fallback": 0})
            entry["derivable" if row.z[name] is not None else "zero_fallback"] += 1
        for name in DESC_FEATURES:
            value = row.desc[name]
            entry = bucket["descriptive"].setdefault(name, {"derivable": 0, "zero_fallback": 0})
            entry["derivable" if value is not None else "zero_fallback"] += 1
    return by_window


# --------------------------------------------------------------- selftest（小 fixture 断言；期望值全部手算）


def selftest() -> None:
    """守卫窗/误分类/出场序列权/线分顺位/状态特征/as-of/prev 边界/集成
    各钉一例（E-70 修复件 4a/4b/4c/5 的旧行为已改回归门=第 5/6/7/2 组；
    correctness 批修 F6/F3/F1 回归门=第 5 组 0 线钉值/第 6 组窗锚 t/
    第 8 组 rotation_row×StandingsTable 三元组解包）。"""
    kick = bj_ms("2025-03-01T22:00:00")

    # 1) 守卫窗与 PIT 违例：−76min 不合格；−75min 合格；开球后弃用；临场合格
    assert guard_ok(guard_minutes(kick, kick - 76 * 60_000)) is False
    assert guard_ok(guard_minutes(kick, kick - 75 * 60_000)) is True
    assert guard_minutes(kick, kick) is None  # 末笔≥kickoff=违例
    assert guard_ok(guard_minutes(kick, kick - 10 * 60_000)) is True

    # 2) 分时代误分类（修复件 5；旧统一 U[45,105] 对 −60 时代低估）：
    #    −75 时代（英超 2024/25+ / 英冠 2025/26+）带 U[45,105]：
    #    t=45⇒0；t=60⇒0.25；t=75⇒0.5（=旧读数）
    assert xi_misclass_prob(45.0, "英超", "2024-25") == 0.0
    assert abs(xi_misclass_prob(60.0, "英超", "2024-25") - 0.25) < 1e-12
    assert abs(xi_misclass_prob(75.0, "英超", "2024-25") - 0.5) < 1e-12
    assert abs(xi_misclass_prob(75.0, "英冠", "2025-26") - 0.5) < 1e-12
    #    −60 时代带 U[30,90]：t=60⇒0.5（旧 0.25——低估实锤）；t=75⇒0.75
    #    （旧封顶 0.5）；t=30⇒0；英冠 2024-25 仍 −60（EFL 2025/26 才转 −75）
    assert abs(xi_misclass_prob(60.0, "英超", "2022-23") - 0.5) < 1e-12
    assert abs(xi_misclass_prob(75.0, "英超", "2022-23") - 0.75) < 1e-12
    assert xi_misclass_prob(30.0, "英冠", "2019-20") == 0.0
    assert abs(xi_misclass_prob(45.0, "英冠", "2024-25") - 0.25) < 1e-12
    assert abs(xi_misclass_prob(60.0, "英冠", "2024-25") - 0.5) < 1e-12

    # 3) 出场序列权（近→远含上一场）：近 8 场 [prev, m7..m1]（p1 全首发 8/8；
    #    p2 仅 prev+m5 首发 2/8）⇒ rotation_weighted=1+0.25=1.25（轮出 2 人）
    core = frozenset({f"c{i}" for i in range(9)})
    prev = core | {"p1", "p2"}
    cur = core | {"n1", "n2"}
    recent = [prev] + [core | {"p1", "p2" if i == 5 else f"y{i}"} for i in range(7)]
    w = regularity_weights(recent, prev - cur)
    assert w["p1"] == 1.0 and abs(w["p2"] - 2 / 8) < 1e-12
    assert abs(rotation_weighted_value(recent, prev, cur) - 1.25) < 1e-12
    assert 11 - len(cur & prev) == 2  # 未加权变动数=2（对称）
    # 窗内不足 8 场：2 场全首发 ⇒ w=2/2=1.0；0 场 ⇒ w=0
    assert regularity_weights([prev, core | {"p1"}], {"p1"})["p1"] == 1.0
    assert regularity_weights([], {"p1"})["p1"] == 0.0

    # 4) 线分顺位（ties=同分同值）：[0,3,5,8,10,10] → rank1=10/rank3=8/rank6=0
    pts = sorted([0, 3, 5, 8, 10, 10])
    assert line_points_at(pts, 1) == 10
    assert line_points_at(pts, 3) == 8
    assert line_points_at(pts, 6) == 0

    # 5) 状态特征（修复件 4a：dist=线分相对形，四列不坍缩；correctness F6：
    #    统一变换 (own−line)/(line+1)，C=1 防 0 分线除零——全线同一公式族
    #    同一比率量纲，0 分线不再退化裸绝对差与 >0 线混形）：
    #    own=20 线{title:30,europe:20,safety:5,relegation:3} ⇒ dist
    #    title=(20−30)/31=−10/31、europe=0/21=0（踩线）、safety=15/6=2.5、
    #    relegation=17/4；上一场 own_prev=10 同线 ⇒ 跨 europe 线 1 条；
    #    played=19/38；nearest=|0|（europe 踩线）⇒ prog×0
    st = state_features(
        own_pts=20,
        line_pts_now={"title": 30, "europe": 20, "safety": 5, "relegation": 3},
        played_pre=19,
        total_rounds=38,
        prev_own_pts=10,
        line_pts_prev={"title": 30, "europe": 20, "safety": 5, "relegation": 3},
    )
    assert abs(st["dist"]["title"] - (-10 / 31)) < 1e-12
    assert st["dist"]["europe"] == 0.0
    assert abs(st["dist"]["safety"] - 15 / 6) < 1e-12
    assert abs(st["dist"]["relegation"] - 17 / 4) < 1e-12
    assert st["lines_crossed"] == 1.0
    assert st["prog_x_nearest"] == 0.0  # nearest=europe（|0| 最小，非并列）
    # 四线坍缩回归门（票 07 §4② 原函数钉死：绝对差形态下 P_H=40/P_A=30、
    # 线分 50/35/15/5 ⇒ 四列 diff 全 10.0）：统一变换下四列=10/(线分+1)，
    # 互异
    line_pts = {"title": 50, "europe": 35, "safety": 15, "relegation": 5}
    st_h = state_features(40, line_pts, 19, 38, None, None)
    st_a = state_features(30, line_pts, 19, 38, None, None)
    diffs = [st_h["dist"][k] - st_a["dist"][k] for k in LINE_ORDER]
    assert len(set(diffs)) == len(LINE_ORDER)  # 修复前 set{10.0} 单值坍缩
    assert abs(diffs[LINE_ORDER.index("title")] - 10 / 51) < 1e-12
    assert abs(diffs[LINE_ORDER.index("relegation")] - 10 / 6) < 1e-12
    # 并列取 LINE_ORDER 先者：F6 统一变换后跨线异值并列代数不可构造
    # （(e−t)(own+1)=0 ⇒ 同线），并列仅剩同名线（等线分）——europe=safety
    # 同 5 分线 ⇒ dist 同 2/6 双并列且为最近（title |−23/31|、relegation
    # 3 更远）⇒ 取先者 europe（并列值同、序不可由值观测，此处钉行为不钉序）
    st_tie = state_features(
        own_pts=7,
        line_pts_now={"title": 30, "europe": 5, "safety": 5, "relegation": 1},
        played_pre=19,
        total_rounds=38,
        prev_own_pts=0,
        line_pts_prev={"title": 30, "europe": 5, "safety": 5, "relegation": 1},
    )
    assert abs(st_tie["prog_x_nearest"] - (19 / 38) * (2 / 6)) < 1e-12
    # correctness F6 回归：0 分线场景四列钉值（旧口径 lines{40,20,0,0}
    # own=20 ⇒ dist 含两个 20.0 裸「分」与 >0 线比率形单位混和；新口径
    # 统一 (own−line)/(line+1) ⇒ {−20/41, 0, 20/1, 20/1}——同公式族；双
    # 0 分线同值=同名线（均为零分带）语义允许）
    st_z = state_features(
        20, {"title": 40, "europe": 20, "safety": 0, "relegation": 0}, 19, 38, None, None
    )
    assert abs(st_z["dist"]["title"] - (-20 / 41)) < 1e-12
    assert st_z["dist"]["europe"] == 0.0
    assert st_z["dist"]["safety"] == 20.0
    assert st_z["dist"]["relegation"] == 20.0
    st0 = state_features(0, {"title": 0, "europe": 0, "safety": 0, "relegation": 0}, 0, 38, None, None)
    assert st0["lines_crossed"] is None

    # 6) 他队真 as-of（修复件 4b；旧 pts_asof=t 前最近行 pts_pre 缺最近一场
    #    战果=一轮滞后）+ correctness F3 排除窗锚 t（旧窗锚在下一行
    #    kickoff——场进行中即并入其最终战果=前视，且同日 <12h 早场与
    #    prematch 表 12h 赛日窗口径分裂）：甲 rows m1(pre 0)→m2(pre 3，
    #    m1 胜)；t∈(m1,m2) ⇒ 旧 0 新 3；t=m2+30min（场进行中）⇒ 3（旧
    #    口径取下一行=季末终端 4=前视）；t>m2+12h（战果入窗可观测）⇒ 末行
    #    pre+末场战果分（corpus 查表 1 分）=4；自身场 t=own kickoff ⇒ 当行
    #    pts_pre
    m1 = bj_ms("2024-11-02T23:00:00")
    m2 = bj_ms("2024-11-09T23:00:00")
    rows = [
        StandRow("m1", "英超", "2024-25", m1, "甲", 0, 0),
        StandRow("m2", "英超", "2024-25", m2, "甲", 3, 1),
    ]
    table = StandingsTable(rows, result_pts={"m2": {"甲": 1}})
    mid = (m1 + m2) // 2
    assert table.pts_asof("甲", mid) == 3  # 旧口径返回 0（滞后实锤）
    assert table.pts_asof("甲", m2 + 30 * 60_000) == 3  # F3：进行中不含该场战果
    assert table.pts_asof("甲", m2 + 13 * 3_600_000) == 4  # 12h 窗外=季末终端 3+1
    assert table.pts_asof("甲", m2) == 3  # 自身场=当行 pts_pre
    assert table.pts_asof("甲", m1) == 0  # 首场前=0
    assert table.pts_asof("无此队", mid) == 0
    # F3 主场景（审查例：乙 19:30 场进行中 t=20:00——下一行在下周）：旧
    # 口径返下一行 pre=6（含进行中场战果）；新口径该场 kickoff>t−12h ⇒ 退
    # pre_list[j−1]=3；t 晚过 m2+12h ⇒ 6（与 prematch 表 12h 窗口径统一）
    e1 = bj_ms("2024-11-02T23:00:00")
    e2 = bj_ms("2024-11-09T19:30:00")
    e3 = bj_ms("2024-11-16T23:00:00")
    table_e = StandingsTable(
        [
            StandRow("e1", "英超", "2024-25", e1, "乙", 0, 0),
            StandRow("e2", "英超", "2024-25", e2, "乙", 3, 1),
            StandRow("e3", "英超", "2024-25", e3, "乙", 6, 2),
        ]
    )
    assert table_e.pts_asof("乙", e2 + 30 * 60_000) == 3  # 旧口径 6=前视实锤
    assert table_e.pts_asof("乙", e2 + 13 * 3_600_000) == 6

    # 7) prev-XI 边界（修复件 4c；票 07 §4③：无边界时最大间隔 3,381 天跨死区
    #    链 2015/16→2024/25）：跨季邻场截断（truncated≠真无）；同季 ≤45 天
    #    正常链；同季 >45 天病态链截断；recent 链同守卫
    day = 86_400_000

    def _row(sid: str, days: int, season: str) -> tuple[XiRow, AdjacentEntry]:
        pids = frozenset({f"{sid}p{i}" for i in range(11)})
        return (
            XiRow(sid, pids, frozenset({f"a{i}" for i in range(11)}), 9, 9, None, None),
            AdjacentEntry(kick - days * day, sid, "home", season),
        )

    far_xi, far_e = _row("far", 3381, "2015-16")  # 跨死区病态链（9.3 年）
    near_xi, near_e = _row("near", 7, "2024-25")  # 同季正常链
    stream = TeamStream(
        entries=(far_e, near_e),
        keys=((far_e.kickoff_ms, far_e.sid), (near_e.kickoff_ms, near_e.sid)),
    )
    xi_map = {"far": far_xi, "near": near_xi}
    cur_xi = XiRow("cur", frozenset({f"c{i}" for i in range(11)}), frozenset(), 9, 9, None, None)
    xi_map["cur"] = cur_xi
    pos = bisect_left(stream.keys, (kick, "cur"))
    link = find_prev_link(stream, pos, "2024-25", kick, xi_map)
    assert link.prev is not None and link.prev.sid == "near"  # 正常链保留
    assert link.truncated is False and len(link.recent) == 1
    only_far = TeamStream(
        entries=(far_e,), keys=((far_e.kickoff_ms, far_e.sid),)
    )
    link_far = find_prev_link(only_far, 1, "2024-25", kick, {"far": far_xi})
    assert link_far.prev is None  # 修复前跨季链接 3,381 天前
    assert link_far.truncated is True  # 截断≠真无（覆盖账单列）
    stale_e = AdjacentEntry(kick - 50 * day, "stale", "home", "2024-25")
    only_stale = TeamStream(entries=(stale_e,), keys=((stale_e.kickoff_ms, "stale"),))
    link_stale = find_prev_link(only_stale, 1, "2024-25", kick, {"stale": far_xi})
    assert link_stale.prev is None and link_stale.truncated is True  # >45 天截断

    # 8) rotation_row × StandingsTable 集成（correctness F1 回归：修复件 4b
    #    by_team 三元组化 (ms, pre, after) 后 side_face 消费点仍按 2 元解包
    #    ——任一含 standings 的 rotation_row 调用 ValueError，build() 在
    #    HEAD 必崩）：20 队迷你英超表——R1 十场主队全胜（t01..t10=3 分、
    #    t11..t20=0 分），R2 目标场 t01(3,主) vs t12(0,客)；② 特征双侧
    #    非 None 且金值吻合（线分 as-of(d2)：rank1/5=3、rank17/18=0）
    d1 = bj_ms("2024-08-17T22:00:00")
    d2 = bj_ms("2024-08-24T22:00:00")
    t20 = [f"t{i:02d}" for i in range(1, 21)]
    fixtures8: list[dict[str, Any]] = []
    srows8: list[StandRow] = []
    rpt8: dict[str, dict[str, int]] = {}
    xi8: dict[str, XiRow] = {}
    for i in range(10):
        home, away = t20[i], t20[i + 10]
        sid = f"g{i}"
        fixtures8.append(
            {
                "sid": sid,
                "league": "英超",
                "season": "2024-25",
                "kickoff_ms": d1,
                "home": home,
                "away": away,
                "outcome": 0,
            }
        )
        srows8.append(StandRow(sid, "英超", "2024-25", d1, home, 0, 0))
        srows8.append(StandRow(sid, "英超", "2024-25", d1, away, 0, 0))
        rpt8[sid] = {home: 3, away: 0}  # 主队全胜（战果终端回补查表）
        xi8[sid] = XiRow(
            sid,
            frozenset({f"{home}p{k}" for k in range(11)}),
            frozenset({f"{away}p{k}" for k in range(11)}),
            9,
            9,
            "4-3-3",
            "4-4-2",
        )
    tgt = {
        "sid": "tgt",
        "league": "英超",
        "season": "2024-25",
        "kickoff_ms": d2,
        "home": "t01",
        "away": "t12",
        "outcome": 0,
    }
    fixtures8.append(tgt)
    srows8.append(StandRow("tgt", "英超", "2024-25", d2, "t01", 3, 1))
    srows8.append(StandRow("tgt", "英超", "2024-25", d2, "t12", 0, 1))
    rpt8["tgt"] = {"t01": 3, "t12": 0}
    # t01 轮换 1 人（轮出者近 1 场全首发 ⇒ w=1/1=1）；t12 首发零变动
    xi8["tgt"] = XiRow(
        "tgt",
        (xi8["g0"].home_pids - {"t01p0"}) | {"t01new"},
        xi8["g1"].away_pids,
        9,
        9,
        "4-3-3",
        "4-4-2",
    )
    table8 = StandingsTable(srows8, result_pts=rpt8)
    idx8 = build_team_index(fixtures8, xi8)
    row8 = rotation_row(tgt, xi8, idx8, table8, set())
    assert row8 is not None
    assert all(row8.z[k] is not None for k in ALL_FEATURES)  # F1：不崩且②非 None
    assert row8.z["rotation_weighted_diff"] == 1.0  # t01 轮 1 人 w=1 − t12 零轮换
    # 线分 as-of(d2)：十队 3 分（胜者）/十队 0 分 ⇒ rank1=rank5=3、
    # rank17=rank18=0；t01 own=3：dist_title=(3−3)/4=0；t12 own=0：
    # (0−3)/4=−0.75 ⇒ title/europe diff=0.75；safety/relegation：
    # (3−0)/1=3 − 0/1=0 ⇒ 3.0
    assert abs(row8.z["dist_title_diff"] - 0.75) < 1e-12
    assert abs(row8.z["dist_europe_diff"] - 0.75) < 1e-12
    assert abs(row8.z["dist_safety_diff"] - 3.0) < 1e-12
    assert abs(row8.z["dist_relegation_diff"] - 3.0) < 1e-12
    # lines_crossed：t01 0→3 未跨线（above 全 True 同上轮）；t12 0→0 跨
    # title/europe 下线 2 条（above_prev 全 True、above_now=F,F,T,T）⇒ −2
    assert row8.z["lines_crossed_diff"] == -2.0
    assert row8.z["prog_x_nearest_diff"] == 0.0  # 双侧 nearest 均 0（踩线/零分带）

    print(
        "selftest: 8 组断言全过（守卫窗/误分类/出场序列权/线分顺位/状态特征/"
        "as-of/prev 边界/rotation_row×StandingsTable 集成）"
    )


# --------------------------------------------------------------- build


def guarded_anchors(
    gb: list[dict[str, Any]],
    bridge: dict[str, str],
    anchors_by_jc: dict[str, Any],
) -> tuple[dict[str, Any], list[tuple[float, str, str]], dict[str, int]]:
    """
    锚装配共享件（build 与 run 同一逻辑单源）：桥 tier1/2/4→bronze 末笔→
    PIT 滤（末笔≥kickoff 弃用）→守卫（≤75min 剔）——头注 §4。

    返回 (sid→锚, 合格场 (末笔提前量, 联赛, 赛季) 列——分时代误分类估计
    输入, 计数器)。
    """
    anchored: dict[str, Any] = {}
    guard_passes: list[tuple[float, str, str]] = []
    pit_dropped = guard_dropped = bridge_missing = 0
    for f in gb:
        jc = bridge.get(f["sid"])
        a = anchors_by_jc.get(jc) if jc is not None else None
        if a is None:
            bridge_missing += 1
            continue
        mins = guard_minutes(f["kickoff_ms"], a.published_ms)
        if mins is None:
            pit_dropped += 1
            continue
        if not guard_ok(mins):
            guard_dropped += 1
            continue
        anchored[f["sid"]] = a
        guard_passes.append((mins, str(f["league"]), str(f["season"])))
    return anchored, guard_passes, {
        "bridge_or_anchor_missing": bridge_missing,
        "pit_dropped_last_ge_kickoff": pit_dropped,
        "guard_dropped_gt_75min": guard_dropped,
    }


def cross_audit_jc_events(
    corpus: Path, bridge: dict[str, str], gb: list[dict[str, Any]], anchors_by_jc: dict[str, Any]
) -> dict[str, int]:
    """corpus jc_sp_change_event GB 末笔 vs bronze 末笔（±1min 计一致）。"""
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        """
        SELECT match_id, max(published_at) FROM jc_sp_change_event
        WHERE playtype='had' AND league IN ('英超','英冠') GROUP BY 1
        """
    ).fetchall()
    con.close()
    by_jc = {str(m): bj_ms(t) for m, t in rows}
    agree = total = 0
    for f in gb:
        jc = bridge.get(f["sid"])
        if jc is None or jc not in by_jc or jc not in anchors_by_jc:
            continue
        total += 1
        if abs(by_jc[jc] - anchors_by_jc[jc].published_ms) <= 60_000:
            agree += 1
    return {"agree_1min": agree, "total": total}


def build(args: argparse.Namespace) -> None:
    all_fixtures = load_all_fixtures(Path(args.corpus))
    gb = [f for f in all_fixtures if f["league"] in GB_LEAGUES]
    xi = load_xi_face(Path(args.bronze_srct))
    team_idx = build_team_index(all_fixtures, xi)
    bridge = load_bridge(args.research)
    standings_by_key = load_standings(args.main)
    # 修复件 4b 终端回补：sid→{队: 战果分}（corpus 赛果，零新数据）
    result_pts: dict[str, dict[str, int]] = {}
    for f in all_fixtures:
        home_pts, away_pts = (3, 0) if f["outcome"] == 0 else (
            (1, 1) if f["outcome"] == 1 else (0, 3)
        )
        result_pts[f["sid"]] = {f["home"]: home_pts, f["away"]: away_pts}
    tables = {
        key: StandingsTable(rows, result_pts=result_pts)
        for key, rows in standings_by_key.items()
    }

    # 锚（E-40 仪器复用）+桥+守卫（头注 §4——共享件，与 run 同一逻辑单源）
    anchors = load_jc_bronze(Path(args.bronze_jc))
    anchors_by_jc = {a.match_id: a for a in anchors}
    anchored_map, guard_passes, drops = guarded_anchors(gb, bridge, anchors_by_jc)
    anchored_sids = set(anchored_map)
    cross = cross_audit_jc_events(Path(args.corpus), bridge, gb, anchors_by_jc)

    # 特征面装配
    rows: dict[str, RotationRow] = {}
    xi_missing = 0
    for f in sorted(gb, key=lambda x: (x["kickoff_ms"], x["sid"])):
        row = rotation_row(
            f, xi, team_idx, tables.get((f["league"], f["season"])), anchored_sids
        )
        if row is None:
            xi_missing += 1
            continue
        rows[f["sid"]] = row

    # 守卫误分类率估计（头注 §5）
    # 守卫误分类率估计（头注 §5 修复件 5：分时代公布带）
    guard_min_list = [t for t, _, _ in guard_passes]
    mis = [xi_misclass_prob(t, lg, se) for t, lg, se in guard_passes]
    by_era: dict[str, dict[str, Any]] = {}
    for (t, lg, se) in guard_passes:
        low, high = xi_band(lg, se)
        era = f"−{low + XI_BAND_JITTER_MIN:.0f}min 带"
        entry = by_era.setdefault(era, {"n": 0, "mis_sum": 0.0, "at_risk_n": 0})
        entry["n"] += 1
        entry["mis_sum"] += xi_misclass_prob(t, lg, se)
        entry["at_risk_n"] += int(t > low)
    guard_est = {
        "assumption": "分时代公布带（票 07 §6 考据）：英超 2024/25 起 −75min、"
        "EFL 2025/26 起 −75min、此前 −60min，各叠加抖动 ±30min（−75 时代 "
        "s~U[45,105]、−60 时代 s~U[30,90]）；P(XI 晚于末笔|末笔提前量 t)"
        "=0 若 t≤band_low，否则 (t−band_low)/60",
        "guard_passed_n": len(guard_passes),
        "mean_misclass_prob": float(sum(mis) / len(mis)) if mis else None,
        "by_era": {
            era: {
                "n": e["n"],
                "mean_misclass_prob": e["mis_sum"] / e["n"],
                "at_risk_share_t_gt_band_low": e["at_risk_n"] / e["n"],
            }
            for era, e in sorted(by_era.items())
        },
        "guard_minutes_quartiles": (
            [sorted(guard_min_list)[int(len(guard_min_list) * q)] for q in (0.25, 0.5, 0.75)]
            if guard_min_list
            else None
        ),
        "note": "E-15 前向真值探针积累后可回校（prereg §5；估计值非实测）；"
        "旧统一 U[45,105] 假设对 −60 时代早季系统性低估（旧读数 5.06%）",
    }

    account: dict[str, Any] = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "universe": {
            "gb_rows": len(gb),
            "by_league": dict(Counter(f["league"] for f in gb)),
            "xi_face_rows": len(xi),
            "gb_xi_missing": xi_missing,
        },
        "anchor": {
            "bridge_tier124_linked_sids": len(bridge),
            **drops,
            "guard_passed": len(anchored_sids),
            "guard_window_min": GUARD_MIN,
            "jc_event_cross_audit": {
                **cross,
                "note": "52/5,720 分歧全为 bronze 末笔晚数小时至数日（赛后终值记录形态）"
                "——被 bronze 口径 PIT 滤保守剔除（头注 §4）",
            },
        },
        "guard_misclass_estimate": guard_est,
        "standings": {
            "keys": {f"{k[0]}|{k[1]}": len(v) for k, v in standings_by_key.items()},
            "earliest_season": min((k[1] for k in standings_by_key), default=None),
        },
        "rotation_link": {
            "domain": "corpus 全域（英超/英冠/苏超/欧冠杯/欧罗巴杯等）∩XI 面；"
            "decade_team_schedule 研究库 0 行未重建——邻场索引由 corpus 直接派生（同源）",
            "domestic_cups": "英足总杯/英联赛杯不在 corpus=未搜索边界（prereg §5）",
            "regularity_window": REGULARITY_WINDOW,
            "prev_boundary": {
                "same_season": True,
                "max_gap_days": PREV_MAX_GAP_DAYS,
                "note": "修复件 4c（票 07 §4③）：无边界时确认窗 3.6% 侧 prev 跨季、"
                "最大 3,381 天跨死区——截断数单列 prev_boundary_truncated_sides",
            },
            "name_fold": "「(中)」中立场标记剥除并流（srct_identity 同站折同款）",
            "name_variant_rows": sum(
                1 for f in gb if f["home"].endswith("(中)") or f["away"].endswith("(中)")
            ),
        },
        "line_ranks": {
            lg: {
                **{k: v for k, v in ranks.items()},
                **(
                    {"europe_note": "E1 无欧战资格——直接升级线第2名为结构类比线"}
                    if lg == "英冠"
                    else {}
                ),
            }
            for lg, ranks in LINE_RANKS.items()
        },
        "slices": {},
    }
    for name, leagues in SLICES.items():
        slice_fixtures = [f for f in gb if f["league"] in leagues]
        windows = coverage_account(slice_fixtures, rows)
        account["slices"][name] = {
            "windows": windows,
            "entry_threshold_200_four_fold": {
                w: {"four_fold": windows[w]["four_fold"], "met": windows[w]["four_fold"] >= 200}
                for w in ("搜索", "验证", "确认")
            },
        }

    REPORTS_DIR.mkdir(exist_ok=True)
    out = REPORTS_DIR / "11-rotation-face.coverage.json"
    out.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"coverage JSON → {out}")
    print(json.dumps(account["anchor"], ensure_ascii=False))
    print(json.dumps(guard_est, ensure_ascii=False))
    print(json.dumps(account["standings"], ensure_ascii=False))
    for name, entry in account["slices"].items():
        print(f"--- {name} ---")
        for window, bucket in entry["windows"].items():
            if bucket["n"] == 0:
                continue
            print(
                f"{window}: n={bucket['n']} xi_ok={bucket['xi_ok']} "
                f"anchored={bucket['anchored']} rot={bucket['rot_covered']} "
                f"state={bucket['state_covered']} four_fold={bucket['four_fold']}"
            )
        print(
            "entry_threshold_200: "
            + json.dumps(entry["entry_threshold_200_four_fold"], ensure_ascii=False)
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "build"), required=True)
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(CORPUS_DEFAULT)))
    parser.add_argument("--bronze-srct", default=str(BRONZE_SRCT_DEFAULT))
    parser.add_argument("--bronze-jc", default=str(BRONZE_JC_DEFAULT))
    parser.add_argument("--research", default=str(RESEARCH_DEFAULT))
    parser.add_argument("--main", default=str(MAIN_DEFAULT))
    args = parser.parse_args()
    if args.stage == "selftest":
        selftest()
    else:
        build(args)


if __name__ == "__main__":
    main()
