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
3. **XI 面**：11+11 starters 行入特征面；2019/20–2023/24=源侧无名单死区
   （E-15 冻结根因，语料史一致——覆盖账逐窗如实计数）。
4. **PIT 守卫（prereg §3）**：末笔时刻=bronze sp_history hadList 末笔
   updateDate+updateTime（E-40 同源——与 q 锚同一物理事件；prereg §3 点名
   的 corpus jc_sp_change_event 不承担守卫输入：该表 kickoff 大多 NULL 且
   其事件流不含 bronze 快照的赛后终值晚笔——交叉审计 52/5,720 例 bronze
   末笔晚数小时至数日=赛后终值记录形态，该类被 bronze 口径 PIT 滤〔末笔≥
   kickoff 弃用〕保守剔除）；合格=0 < kickoff−末笔 ≤ 75min（XI 典型公布
   −75±30min 先于收盘可观测；凌晨场停售远早于 XI 被剔除）；末笔≥kickoff=
   PIT 违例弃用+计数（E-40 同款）。
5. **守卫误分类率估计（票面验收件）**：E-15 公布窗 −75±30min ⇒ 假设 XI
   公布提前量 s ~ U[45,105]min；守卫合格场末笔提前量 t∈(0,75]，误分类
   P(XI 晚于末笔)=P(s<t)=0 若 t≤45，否则 (t−45)/60（t>45=at-risk：末笔
   早于 XI 最晚可能公布时刻 −45min）。报告合格场均值+at-risk 份额。
   假设依赖如实声明（E-15 前向真值探针积累后可回校，prereg §5）。
6. **轮换邻场域**：corpus 全域（英超/英冠/苏超/欧冠杯/欧罗巴杯等 corpus
   在库联赛∩XI 面）同队相邻场=decade_team_schedule 同队相邻场语义；该表
   研究库实为 0 行（未重建）——邻场索引由 corpus match_features 直接派生
   （decade_team_schedule 重建源同为 corpus，data/decade_context.py rebuild）
   =同源口径。**队名折叠=剥除中立场标记「(中)」后缀**（srct_identity 同站
   折同款；correctness 复查实证：桑德兰(中)/赫尔城(中) 变体行会裂流——
   折后并流，变体行数入覆盖账）；跨季改名（莱切斯特城→莱斯特城类）不折
   （受控别名域），落入 XI 死区零效应如实入账。prev=该队 kickoff 严格早于
   当场的最近一场 XI 在场比赛；国内杯赛（英足总杯/英联赛杯）不在 corpus=
   已声明边界（prereg §5 未搜索项）。
7. **①轮换幅度（判读步）**：z=首发变动数按出场序列加权——对每个被轮出
   球员 p∈XI_prev∖XI_cur，w_p=当场比赛之前该队最近 ≤8 场 XI（含上一场）
   中 p 首发场次占比（分母=min(8, 场数)；场数 0 ⇒ w≡0）；rotation_
   weighted=Σw_p；主−客差进入。替补深度/阵型变更=伴随描述臂（prereg §2①
   点名两臂）；未加权变动数=①自身基础量（「首发变动数」本体的未加权形）
   随账共报，均不进判读族。
8. **②状态转换（判读步，6 特征主−客差）**：线位（写死）——E0 {冠军线=
   第1, 欧战线=第5, 安全线=第17, 降级线=第18}；E1 {冠军线=第1, 欧战线→
   直接升级线=第2（E1 无欧战资格，结构类比线，此处声明）, 安全线=第21,
   降级线=第22}。线分=as-of 联赛积分表第 r 顺位分——as-of 表由
   prematch_standings 各队「kickoff 严格早于当场的最近行」的 pts_total_pre
   重建（同季同联赛；当季首场前=0 分；构造性 PIT）。**已知一轮滞后不对称
   （frozen 口径注记）**：自身分=当行 pts_pre（含上一场战果），他队 as-of
   分=各自上一已赛场前分（各队缺最近一轮战果）——dist_* 自带约一轮的
   线分滞后，量级解释时计入。特征：dist_{title,europe,safety,relegation}=
   自身赛前分−线分（连续量）；lines_crossed=自上一已赛场到本场跨线数
   Σ|above_now−above_prev|（above=自身分≥线分；当季首场=None→置零退回）；
   prog_x_nearest=played_pre/轮数（E0=38/E1=46）×最近线带符号距离（并列
   取线序 title→europe→safety→relegation 先者）。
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
#: XI 公布窗半宽（E-15：−75±30min；误分类估计用）
XI_BAND_MIN = 30
#: ①出场序列权窗口：当场比赛之前该队最近 ≤8 场 XI（含上一场；头注 §7）
REGULARITY_WINDOW = 8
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
#: at-risk 阈值=GUARD_MIN−XI_BAND_MIN=45min（末笔早于 XI 最晚可能公布时刻）
AT_RISK_MIN = GUARD_MIN - XI_BAND_MIN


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
    dist: dict[str, float] | None = None  # ② LINE_ORDER→自身赛前分−线分
    lines_crossed: float | None = None  # ② 当季首场=None
    prog_x_nearest: float | None = None  # ②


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


def xi_misclass_prob(guard_min_value: float) -> float:
    """
    P(XI 公布晚于末笔 | 守卫合格)——s ~ U[45,105]min 假设（头注 §5）。

    误分类 ⇔ XI 提前量 s < 末笔提前量 t ⇒ P=0 若 t≤45，否则 (t−45)/60
    （t≤75 恒 ⇒ P≤0.5）。
    """
    if guard_min_value <= AT_RISK_MIN:
        return 0.0
    return min(0.5, (guard_min_value - AT_RISK_MIN) / 60.0)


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


def state_features(
    own_pts: int,
    line_pts_now: dict[str, int],
    played_pre: int,
    total_rounds: int,
    prev_own_pts: int | None,
    line_pts_prev: dict[str, int] | None,
) -> dict[str, Any]:
    """② 单侧特征值（dist/lines_crossed/prog_x_nearest；头注 §8）。"""
    dist = {k: float(own_pts - line_pts_now[k]) for k in LINE_ORDER}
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
            AdjacentEntry(f["kickoff_ms"], f["sid"], "home")
        )
        idx.setdefault(fold_team_name(f["away"]), []).append(
            AdjacentEntry(f["kickoff_ms"], f["sid"], "away")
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
    """as-of 联赛积分表（头注 §8：各队 kickoff 严格早于 t 的最近行 pts_pre）。"""

    def __init__(self, rows: list[StandRow]) -> None:
        self.by_team: dict[str, tuple[list[int], list[int]]] = {}
        for r in rows:
            ms_list, pts_list = self.by_team.setdefault(r.team, ([], []))
            ms_list.append(r.kickoff_ms)
            pts_list.append(r.pts_pre)
        self.rows_by_sid_team = {(r.sid, r.team): r for r in rows}

    def pts_asof(self, team: str, t_ms: int) -> int:
        ms_list, pts_list = self.by_team.get(team, ([], []))
        i = bisect_left(ms_list, t_ms)
        return pts_list[i - 1] if i > 0 else 0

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
) -> SideFace:
    """一侧①+②装配（面缺字段留 None=置零退回+覆盖账单列）。"""
    # —— ① 轮换（邻场=XI 在场最近一场；头注 §6/§7——流键=折叠队名）
    cur = xi_row.home_pids if side == "home" else xi_row.away_pids
    stream = team_idx.get(fold_team_name(team))
    i = bisect_left(stream.keys, (kickoff_ms, sid)) if stream else 0
    prev: AdjacentEntry | None = None
    recent: list[frozenset[str]] = []  # 近→远（含上一场）
    if stream:
        for e in reversed(stream.entries[:i]):
            px = xi.get(e.sid)
            if px is None:
                continue  # XI 缺的邻场跳过——「XI 在场相邻场」语义（头注 §6）
            pset = px.home_pids if e.side == "home" else px.away_pids
            if prev is None:
                prev = e
            recent.append(pset)
            if len(recent) >= REGULARITY_WINDOW:
                break
    rot = SideFace()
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
        )
    # —— ② 状态转换（standings 缺该场行→dist 全 None；头注 §8）
    if table is None:
        return rot
    own = table.own_row(sid, team)
    if own is None:
        return rot
    ranks_now = table.line_pts_asof(kickoff_ms)
    line_now = {k: ranks_now[r] for k, r in LINE_RANKS[league].items()}
    ms_list, pts_list = table.by_team.get(team, ([], []))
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
        xi_row, "home", f["sid"], f["kickoff_ms"], f["home"], f["league"], team_idx, xi, table
    )
    away = side_face(
        xi_row, "away", f["sid"], f["kickoff_ms"], f["away"], f["league"], team_idx, xi, table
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
    """守卫窗/误分类/出场序列权/线分顺位/状态特征各钉一例。"""
    kick = bj_ms("2025-03-01T22:00:00")

    # 1) 守卫窗与 PIT 违例：−76min 不合格；−75min 合格；开球后弃用；临场合格
    assert guard_ok(guard_minutes(kick, kick - 76 * 60_000)) is False
    assert guard_ok(guard_minutes(kick, kick - 75 * 60_000)) is True
    assert guard_minutes(kick, kick) is None  # 末笔≥kickoff=违例
    assert guard_ok(guard_minutes(kick, kick - 10 * 60_000)) is True

    # 2) 误分类估计（s~U[45,105]）：t=45 ⇒ 0；t=60 ⇒ 15/60=0.25；t=75 ⇒ 0.5
    assert xi_misclass_prob(45.0) == 0.0
    assert abs(xi_misclass_prob(60.0) - 0.25) < 1e-12
    assert abs(xi_misclass_prob(75.0) - 0.5) < 1e-12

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

    # 5) 状态特征：own=20 线{title:30,europe:20,safety:5,relegation:3}，上一场
    #    own_prev=10 同线 ⇒ 跨 europe 线 1 条；played=19/38；nearest=|0|（europe
    #    踩线）⇒ prog×0；并列时（title −10/europe +10）取 title 先 ⇒ prog×(−10)；
    #    当季首场 ⇒ crossed=None
    st = state_features(
        own_pts=20,
        line_pts_now={"title": 30, "europe": 20, "safety": 5, "relegation": 3},
        played_pre=19,
        total_rounds=38,
        prev_own_pts=10,
        line_pts_prev={"title": 30, "europe": 20, "safety": 5, "relegation": 3},
    )
    assert st["dist"]["title"] == -10.0 and st["dist"]["europe"] == 0.0
    assert st["lines_crossed"] == 1.0
    assert st["prog_x_nearest"] == 0.0  # nearest=europe（|0|<|−10| 非并列）
    st_tie = state_features(
        own_pts=20,
        line_pts_now={"title": 30, "europe": 10, "safety": -10, "relegation": -12},
        played_pre=19,
        total_rounds=38,
        prev_own_pts=10,
        line_pts_prev={"title": 30, "europe": 10, "safety": -10, "relegation": -12},
    )
    assert abs(st_tie["prog_x_nearest"] - (19 / 38) * -10) < 1e-12  # 并列取 title
    st0 = state_features(0, {"title": 0, "europe": 0, "safety": 0, "relegation": 0}, 0, 38, None, None)
    assert st0["lines_crossed"] is None

    print("selftest: 5 组断言全过（守卫窗/误分类/出场序列权/线分顺位/状态特征）")


# --------------------------------------------------------------- build


def guarded_anchors(
    gb: list[dict[str, Any]],
    bridge: dict[str, str],
    anchors_by_jc: dict[str, Any],
) -> tuple[dict[str, Any], list[float], dict[str, int]]:
    """
    锚装配共享件（build 与 run 同一逻辑单源）：桥 tier1/2/4→bronze 末笔→
    PIT 滤（末笔≥kickoff 弃用）→守卫（≤75min 剔）——头注 §4。

    返回 (sid→锚, 合格场末笔提前量列, 计数器)。
    """
    anchored: dict[str, Any] = {}
    guard_min_list: list[float] = []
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
        guard_min_list.append(mins)
    return anchored, guard_min_list, {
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
    tables = {key: StandingsTable(rows) for key, rows in standings_by_key.items()}

    # 锚（E-40 仪器复用）+桥+守卫（头注 §4——共享件，与 run 同一逻辑单源）
    anchors = load_jc_bronze(Path(args.bronze_jc))
    anchors_by_jc = {a.match_id: a for a in anchors}
    anchored_map, guard_min_list, drops = guarded_anchors(gb, bridge, anchors_by_jc)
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
    mis = [xi_misclass_prob(t) for t in guard_min_list]
    guard_est = {
        "assumption": "XI 公布提前量 s~U[45,105]min（E-15 公布窗 −75±30min）；"
        "P(XI 晚于末笔|末笔提前量 t)=0 若 t≤45，否则 (t−45)/60",
        "guard_passed_n": len(guard_min_list),
        "mean_misclass_prob": float(sum(mis) / len(mis)) if mis else None,
        "at_risk_share_t_gt_45min": (
            float(sum(1 for t in guard_min_list if t > AT_RISK_MIN) / len(guard_min_list))
            if guard_min_list
            else None
        ),
        "guard_minutes_quartiles": (
            [sorted(guard_min_list)[int(len(guard_min_list) * q)] for q in (0.25, 0.5, 0.75)]
            if guard_min_list
            else None
        ),
        "note": "E-15 前向真值探针积累后可回校（prereg §5；估计值非实测）",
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
