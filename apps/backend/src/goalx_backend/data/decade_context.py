"""
十年积分/轮次/赛程 as-of 物化件（feature-mining 票 07 / ⑥战意族基建）。

从 ``fixture_universe``（49,239 场，12 季×14 联赛，含两杯）重建四件套特征面：

1. **赛前积分榜快照（PIT）**——联赛格逐场赛前态（12h 赛日窗，票 29 §C
   定峰口径，与 ``prematch_standings`` 2023+ 段可比；窗/聚类律/排名规则
   三口径均**继承 v63**——分叉防线=黄金例+真库交叉对账双钉）：积分/主客
   拆分/出场/进失球/排名/并列 + 争冠保级利害派生（title/bottom 差、倒序
   名次；title_race/relegation_fight=冻结阈值常数的结构便利派生，原始列
   齐备，消费方可自定阈值重派生——本面不建假设）。杯赛无榜语义（诚实
   NULL）。**格键**：日历年真实赛季联赛（挪超）按 kickoff 年重键（F1，
   v63 注释挂账方案——corpus Aug 界键把日历年赛季劈两半、春季场折入上年
   秋季）；跨年赛历次季 7 月早开球误键旧 cell 行（苏超 2021-07-31、比甲
   每年 7 月首，F3）scope_flag='season_boundary_keying' 榜 NULL 诚实缺；
   比甲 4-6 月 playoff（积分减半重组）同置 scope_flag 排除。
2. **轮次**——联赛=kickoff 聚类（复用 ``prematch_standings.cluster_matchdays``
   同律：96h 断轮+同轮队重复断轮）；输入=格内全部场次（赛程结构，
   settlement 无关——轮号不随补赛结算漂移）。轮号近似：补赛/拆号碎裂使
   rounds_in_group 可超官方轮数（v63 cluster_overshoot 同源继承口径；行级
   round_index 已与 2023+ 基线全对齐，见交叉对账）。杯赛=库内可判定
   **最小口径**：stage（qualifier/main）+ 月界（main 9-1 月=league_phase、
   2-8 月=knockout）+ 末场=final（**仅当月 ∈ 5-8 月决赛窗**——进行中/
   截断组末场非决赛，回落月界并计 ``cup_final_suspect``，F2）+ 阶段内聚类
   轮号；细粒度淘汰轮次序（R16/QF/SF、回合制）库内不可判定→residue 逐行
   标注（stats ``cup_round_residue``）。
3. **过去密集度**——全赛事时间线 per 队：N 日窗场次（7/14/21 天，物理
   发生口径：开球即算，结果未知不除场——疲劳是物理的）+ 距上场间歇
   days_since_prev（跨赛季=休赛间歇，首战 NULL=无穷）。
4. **未来赛程**——下一场（任何赛事）：间隔/赛事/阶段/主客/对手/对手当期
   强度（Elo 12h 窗 as-of）+ ``next_pairing_pit_safe``（联赛与杯小组赛程
   预排=1；淘汰赛对阵=前序结果条件=0——对手身份含前视，消费方自判）。
   另给 nextlg_* 联赛限定下一场 + 对手当期联赛排名（对手该格 as-of 未出场
   =零表名次幻影→NULL，F5）。**消费约束（F4）**：next_* 赛程=**语料终态**
   （end-state schedule）而非决策时点快照——改期/延期的回溯并入使
   「下一场」带时间维前视，pairing 旗不遮蔽此层；只作赛程语境特征，
   不得当作决策时点已知的可执行信息（stats
   ``next_fixture_semantics='end_state_schedule'`` 随账明示）。

**PIT 纪律（三层防线，主体非断言）**：①信息类输入（积分榜/Elo/排名）只折
``kickoff < 本场开球−12h`` 的已赛场次——**构造性保证**（两指针窗+as-of
bisect），黄金例钉死同日并行泄漏通道；②``pit_max_info_kickoff`` 随行审计；
③构建期断言=**tripwire**（gold ``_assert_no_lookahead`` 先例——构造正确时
永不触发，证据链主体=交叉对账+黄金例，F6）。密集度=开球前已开赛；未来=
开球后既排场次。未结算场的赛前态=构建时点快照（无未来信息，语料扩后
重跑自新——给定语料态幂等）。

**写入研究库**（非运行面）：``db.connect_research`` 指定路径 →
``decade_match_context``（逐场宽表）/``decade_team_schedule``（逐场×主客
长表）+ ``decade_derive_state``（stats 审计：三行数+全行序 sha256
``rows_digest``——prereg 钉 face 版本的指纹，F8）。DELETE+INSERT 一事务
幂等；duck 桥缺席=degraded 零动作不清旧面（materialize 先例）；空语料
零行。

**验收三账**：与主库 ``prematch_standings`` 2023+ 段交叉对账
（``crosscheck_prematch_standings``：偏差账+quarantine 归因）、幂等、
覆盖率账（stats 全量）。Elo 侧=``elo_self`` pre+delta 折后重建
（``modelling.elo`` 同律）+ 链一致性账（silver 写侧 round(x,2) 舍入容差
内 mismatches，era 搬运痕可见）。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TypedDict, cast

import duckdb

from goalx_backend.data import mapping
from goalx_backend.data.prematch_standings import LeagueMatch, cluster_matchdays
from goalx_backend.db import atomic, utc_now_iso
from goalx_backend.modelling import elo as elo_mod

FACE_NAME = "decade_context"
FACE_VERSION = "decade_context_v1"

#: 信息类输入截止窗（小时）——票 29 §C 定峰 12h，与 prematch_standings 同口径
INFO_CUTOFF_HOURS = 12
#: 密集度窗口（天）：过去 N 日场次（物理发生口径）
DENSITY_WINDOWS_DAYS: tuple[int, ...] = (7, 14, 21)
#: 争冠集团阈（冻结常数；title_gap ≤ 此值——结构便利派生，原始列齐备）
TITLE_GAP_MAX_PTS = 6
#: 保级集团阈（冻结常数；rank_from_bottom ≤ 此值）
RELEGATION_BOTTOM_N = 5
#: 积分减半重组的 playoff 段（比甲 4-6 月）：榜语义破坏→scope 排除不入折
#: （苏超 split 5 月积分延续累计、prematch_standings 亦准入——不在排除面）
PLAYOFF_SCOPE_EXCLUDED_MONTHS: Mapping[str, frozenset[str]] = {
    "比甲": frozenset(("04", "05", "06")),
}
#: 杯赛 main 段小组/联赛阶段月（9-12+1 月；2-8 月=淘汰+决赛窗）
CUP_LEAGUE_PHASE_MONTHS = frozenset((9, 10, 11, 12, 1))
#: final 判读护栏（F2）：决赛窗=5 月/7-8 月，6 月仅上旬（≤10 日）。
#: 真决赛实证 ≤6 月 2 日、下季 Q1 预赛幻影行 ≥6 月 25 日（23 天空带的
#: 保守中点）；护栏外末场=组夏窗不完整（进行中/COVID 截断/幻影行）——
#: phase 回落月界规则并计 cup_final_suspect，不冒充 final
CUP_FINAL_JUNE = 6
CUP_FINAL_JUNE_DAY = 10
#: 决赛窗月（5=常例决赛月；7-8=COVID 段延夏决赛窗，语料补采后自洽）
CUP_FINAL_MONTHS = frozenset((5, 7, 8))
#: 日历年真实赛季的联赛（corpus Aug 界 season 键与其错位：Aug→Jul 键把
#: 日历年赛季劈成两半、春季场折入上年秋季——correctness F1；按 kickoff
#: 日历年重键=v63 prematch_standings 模块注释挂账的方案）
CALENDAR_YEAR_LEAGUES = frozenset({"挪超"})
#: 跨年赛历次季早开球落旧键检出（7 月 league 行且距 cell 内上一场 >45 天=
#: 夏窗跨季——correctness F3：苏超 2021-07-31、比甲每年 7 月首（轮））
SEASON_BOUNDARY_MONTH = 7
SEASON_BOUNDARY_GAP_DAYS = 45.0

CUP_PHASE_QUALIFIER = "qualifier"
CUP_PHASE_LEAGUE = "league_phase"
CUP_PHASE_KNOCKOUT = "knockout"
CUP_PHASE_FINAL = "final"
#: 对阵预排可知的杯 phase（league_phase 小组赛程抽签预排；knockout/final=
#: 前序结果条件；qualifier 抽签逐轮——保守不计）
PAIRING_PIT_SAFE_PHASES = frozenset({CUP_PHASE_LEAGUE})

DuckCon = duckdb.DuckDBPyConnection

#: elo_self 链一致性容差——silver 写侧 round(x, 2)（elo_silver 票 78），折后
#: 重建 vs 下一场 pre 的差=双侧舍入痕（≤~0.01），非链断裂
_ELO_CHAIN_TOL = 0.011


@dataclass(frozen=True)
class UniverseMatch:
    """fixture_universe 一行（kickoff=站点墙钟北京 naive）。"""

    sid: str
    league: str
    season: str
    kickoff: dt.datetime
    home: str
    away: str
    home_goals: int | None
    away_goals: int | None
    stage: str

    @property
    def settled(self) -> bool:
        """已结算（比分非空）——信息类折叠输入的资格。"""
        return self.home_goals is not None and self.away_goals is not None


@dataclass(frozen=True)
class EloPoint:
    """一队一赛 Elo 锚点：pre=赛前、post=折后（pre+delta 同律重建）。"""

    kickoff: dt.datetime
    pre: float
    post: float
    sid: str


@dataclass(frozen=True)
class TeamState:
    """联赛格累计态（12h 窗口径；进失球为本面扩展，积分口径同 v63）。"""

    pts_home: int = 0
    pts_away: int = 0
    played: int = 0
    gf: int = 0
    ga: int = 0

    @property
    def pts(self) -> int:
        """总积分（主客拆分之和）。"""
        return self.pts_home + self.pts_away


@dataclass(frozen=True)
class CellBookEntry:
    """联赛格 as-of 查询锚：折后状态序列（fold_kickoffs 升序一一对应）。"""

    teams: tuple[str, ...]
    fold_kickoffs: tuple[dt.datetime, ...]
    states_after: tuple[Mapping[str, TeamState], ...]

    def state_asof(self, cutoff: dt.datetime) -> Mapping[str, TeamState]:
        """截至 cutoff 的累计态（严格 < cutoff；空折=空态）。"""
        idx = bisect_left(self.fold_kickoffs, cutoff) - 1
        return self.states_after[idx] if idx >= 0 else {}

    def rank_asof(self, team: str, cutoff: dt.datetime) -> tuple[int, int] | None:
        """指定队 cutoff 时点的 (rank, tie_flag)；未出场按零态入榜。"""
        ranks = _rank_universe(self.teams, self.state_asof(cutoff))
        return ranks.get(team)


CellBook = dict[tuple[str, str], CellBookEntry]


class ContextRow(TypedDict):
    """decade_match_context 一行（逐场宽表）。"""

    sid: str
    league: str
    season: str
    kickoff: str
    stage: str
    home_team: str
    away_team: str
    cup_phase: str | None
    round_index: int | None
    rounds_in_group: int | None
    n_teams: int | None
    scope_flag: str | None
    home_pts_pre: int | None
    home_pts_home_pre: int | None
    home_pts_away_pre: int | None
    home_played_pre: int | None
    home_gf_pre: int | None
    home_ga_pre: int | None
    home_rank_pre: int | None
    home_tie_flag: int | None
    away_pts_pre: int | None
    away_pts_home_pre: int | None
    away_pts_away_pre: int | None
    away_played_pre: int | None
    away_gf_pre: int | None
    away_ga_pre: int | None
    away_rank_pre: int | None
    away_tie_flag: int | None
    home_title_gap: int | None
    home_bottom_gap: int | None
    home_rank_from_bottom: int | None
    home_title_race: int | None
    home_relegation_fight: int | None
    away_title_gap: int | None
    away_bottom_gap: int | None
    away_rank_from_bottom: int | None
    away_title_race: int | None
    away_relegation_fight: int | None
    pit_max_info_kickoff: str | None
    rebuilt_at: str


class ScheduleRow(TypedDict):
    """decade_team_schedule 一行（逐场×主客长表）。"""

    sid: str
    side: str
    team: str
    kickoff: str
    league: str
    season: str
    stage: str
    matches_prev_7d: int
    matches_prev_14d: int
    matches_prev_21d: int
    days_since_prev: float | None
    next_days_gap: float | None
    next_league: str | None
    next_stage: str | None
    next_cup_phase: str | None
    next_side: str | None
    next_opponent: str | None
    next_opponent_elo_now: float | None
    next_pairing_pit_safe: int | None
    nextlg_days_gap: float | None
    nextlg_opponent: str | None
    nextlg_side: str | None
    nextlg_opponent_rank_now: int | None
    nextlg_opponent_elo_now: float | None
    elo_now: float | None
    pit_max_info_kickoff: str | None
    rebuilt_at: str


@dataclass
class ContextStats:
    """覆盖率账片段（rebuild 汇总消费）。"""

    universe_rows: int = 0
    league_rows: int = 0
    cup_rows: int = 0
    standings_rows: int = 0
    standings_null_cup: int = 0
    standings_scope_excluded: int = 0
    unsettled_rows: int = 0
    cells: int = 0
    cup_round_residue: int = 0
    seasons_rekeyed_rows: int = 0  # F1：日历年联赛重键行数（挪超全量）
    season_boundary_keyed_rows: int = 0  # F3：次季早开球误键旧行数
    cup_final_suspect: int = 0  # F2：末场不在决赛窗的杯组数（进行中/截断）

    def as_dict(self) -> dict[str, int]:
        """覆盖率账（验收三账之一）。"""
        return {
            "universe_rows": self.universe_rows,
            "league_rows": self.league_rows,
            "cup_rows": self.cup_rows,
            "standings_rows": self.standings_rows,
            "standings_null_cup": self.standings_null_cup,
            "standings_scope_excluded": self.standings_scope_excluded,
            "unsettled_rows": self.unsettled_rows,
            "cells": self.cells,
            "cup_round_residue": self.cup_round_residue,
            "seasons_rekeyed_rows": self.seasons_rekeyed_rows,
            "season_boundary_keyed_rows": self.season_boundary_keyed_rows,
            "cup_final_suspect": self.cup_final_suspect,
        }


@dataclass
class ScheduleStats:
    """密集度/未来/Elo 覆盖率账片段。"""

    rows: int = 0
    days_since_prev_covered: int = 0
    next_any_covered: int = 0
    nextlg_covered: int = 0
    elo_now_covered: int = 0
    next_opponent_elo_covered: int = 0
    nextlg_opponent_rank_covered: int = 0
    next_pairing_pit_unsafe: int = 0

    def as_dict(self) -> dict[str, int]:
        """密集度/未来/Elo 覆盖率账。"""
        return {
            "rows": self.rows,
            "days_since_prev_covered": self.days_since_prev_covered,
            "next_any_covered": self.next_any_covered,
            "nextlg_covered": self.nextlg_covered,
            "elo_now_covered": self.elo_now_covered,
            "next_opponent_elo_covered": self.next_opponent_elo_covered,
            "nextlg_opponent_rank_covered": self.nextlg_opponent_rank_covered,
            "next_pairing_pit_unsafe": self.next_pairing_pit_unsafe,
        }


@dataclass
class EloLoad:
    """elo_self 时间线装载结果（链一致性账随行）。"""

    timeline: dict[str, list[EloPoint]] = field(default_factory=dict)
    chain_mismatches: int = 0
    degraded: str | None = None


#: 榜/利害列（scope 排除与杯赛的诚实 NULL 面）
_STANDINGS_COLS: tuple[str, ...] = (
    "pts_pre",
    "pts_home_pre",
    "pts_away_pre",
    "played_pre",
    "gf_pre",
    "ga_pre",
    "rank_pre",
    "tie_flag",
    "title_gap",
    "bottom_gap",
    "rank_from_bottom",
    "title_race",
    "relegation_fight",
)


def _null_standings() -> dict[str, int | None]:
    """榜/利害全 NULL 列束（scope 排除/杯赛行）。"""
    return dict.fromkeys(_STANDINGS_COLS)


def _side_columns(side: str, values: Mapping[str, int | None]) -> dict[str, int | None]:
    """{列名: 值} 加 side 前缀。"""
    return {f"{side}_{col}": values[col] for col in _STANDINGS_COLS}


# —— 装载（duck 桥只读） ——


def _naive_beijing(kickoff: dt.datetime) -> dt.datetime:
    """防御形态漂移：TIMESTAMPTZ 折回站点墙钟北京 naive（ps 先例）。"""
    if kickoff.tzinfo is not None:
        return kickoff.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(
            tzinfo=None
        )
    return kickoff


def load_universe(duck_con: DuckCon | None) -> tuple[list[UniverseMatch], int]:
    """
    fixture_universe 全量（含未结算/杯赛）→ (行, dropped_rows)。

    排序 (league, season, kickoff, sid) 升序；kickoff 非 datetime 行丢弃并
    计数（F7：形态漂移拒行不静默，账入 stats.universe_dropped_rows）。
    duck 桥缺席返回 ([], 0)（degraded 由 rebuild 处置）；视图缺席抛
    duckdb.Error（fail-loud：先跑 srct-silver 建 corpus.duckdb）。
    """
    if duck_con is None:
        return [], 0
    rows = duck_con.execute(
        """
        SELECT sid, league, season, kickoff, home, away,
               home_goals, away_goals, stage
        FROM fixture_universe
        ORDER BY league, season, kickoff, sid
        """
    ).fetchall()
    out: list[UniverseMatch] = []
    dropped = 0
    for sid, league, season, kickoff, home, away, hg, ag, stage in rows:
        if not isinstance(kickoff, dt.datetime):
            dropped += 1
            continue
        out.append(
            UniverseMatch(
                sid=str(sid),
                league=str(league),
                season=str(season),
                kickoff=_naive_beijing(kickoff),
                home=str(home),
                away=str(away),
                home_goals=int(hg) if hg is not None else None,
                away_goals=int(ag) if ag is not None else None,
                stage=str(stage),
            )
        )
    return out, dropped


def load_elo_points(duck_con: DuckCon | None) -> EloLoad:
    """
    elo_self pre+delta 折后时间线（modelling.elo 同律）+ 链一致性账。

    post = pre + k_factor(gd)·(actual − expected)——与 elo_self 折叠态全等
    （同一场 pre/对手 pre/比分即折叠自由度）；链一致性=同队相邻 pre ≠
    上场 post 计 mismatch（era 搬运/warmup 痕，账面可见不作门）。视图缺席=
    增强面缺席（degraded 标注，Elo 列诚实 NULL）。
    """
    if duck_con is None:
        return EloLoad(degraded=mapping.BRIDGE_UNAVAILABLE)
    try:
        rows = duck_con.execute(
            """
            SELECT e.sid, e.kickoff, e.home, e.away,
                   e.elo_home_pre, e.elo_away_pre, f.home_goals, f.away_goals
            FROM elo_self e
            JOIN fixture_universe f ON e.sid = f.sid
            WHERE f.home_goals IS NOT NULL AND f.away_goals IS NOT NULL
            ORDER BY e.kickoff, e.sid
            """
        ).fetchall()
    except duckdb.Error as exc:
        return EloLoad(degraded=f"elo_self unavailable: {exc}")
    timeline: dict[str, list[EloPoint]] = {}
    for sid, kickoff, home, away, pre_h, pre_a, hg, ag in rows:
        if not isinstance(kickoff, dt.datetime) or pre_h is None or pre_a is None:
            continue
        moment = _naive_beijing(kickoff)
        gd = int(hg) - int(ag)
        expected = elo_mod.expected_score(float(pre_h), float(pre_a))
        actual = 1.0 if gd > 0 else (0.5 if gd == 0 else 0.0)
        delta = elo_mod.k_factor(gd) * (actual - expected)
        timeline.setdefault(str(home), []).append(
            EloPoint(
                kickoff=moment,
                pre=float(pre_h),
                post=float(pre_h) + delta,
                sid=str(sid),
            )
        )
        timeline.setdefault(str(away), []).append(
            EloPoint(
                kickoff=moment,
                pre=float(pre_a),
                post=float(pre_a) - delta,
                sid=str(sid),
            )
        )
    mismatches = 0
    for points in timeline.values():
        for prev, cur in pairwise(points):
            if abs(prev.post - cur.pre) > _ELO_CHAIN_TOL:
                mismatches += 1
    return EloLoad(timeline=timeline, chain_mismatches=mismatches)


# —— 纯函数：排名/利害（口径=prematch_standings 定长规则） ——


def _rank_universe(
    teams: Sequence[str], state: Mapping[str, TeamState]
) -> dict[str, tuple[int, int]]:
    """
    定长排名：(积分降序, 场次升序, 队名码点升序)——与 v63 同律。

    口径不分叉由黄金例+真库交叉对账双钉；tie_flag=(积分, 场次) 并列。
    """
    keyed = sorted(
        teams,
        key=lambda team: (
            -(state[team].pts if team in state else 0),
            state[team].played if team in state else 0,
            team,
        ),
    )
    pair_counts: dict[tuple[int, int], int] = {}
    for team in teams:
        entry = state.get(team)
        pair = (entry.pts, entry.played) if entry else (0, 0)
        pair_counts[pair] = pair_counts.get(pair, 0) + 1
    out: dict[str, tuple[int, int]] = {}
    for rank, team in enumerate(keyed, start=1):
        entry = state.get(team)
        pair = (entry.pts, entry.played) if entry else (0, 0)
        out[team] = (rank, 1 if pair_counts[pair] > 1 else 0)
    return out


def _points(home_goals: int, away_goals: int) -> tuple[int, int]:
    if home_goals > away_goals:
        return 3, 0
    if home_goals == away_goals:
        return 1, 1
    return 0, 3


def _stakes(
    ranks: Mapping[str, tuple[int, int]], state: Mapping[str, TeamState], team: str
) -> dict[str, int]:
    """争冠保级利害（leader/bottom 差 + 倒序名次 + 冻结阈值旗）。"""
    all_pts = [state[t].pts if t in state else 0 for t in ranks]  # 榜含未出场队
    leader, bottom = max(all_pts), min(all_pts)
    rank, _tie = ranks[team]
    entry = state.get(team)
    pts = entry.pts if entry else 0
    n_teams = len(ranks)
    return {
        "rank_from_bottom": n_teams - rank + 1,
        "title_gap": leader - pts,
        "bottom_gap": pts - bottom,
        "title_race": 1 if leader - pts <= TITLE_GAP_MAX_PTS else 0,
        "relegation_fight": 1 if n_teams - rank + 1 <= RELEGATION_BOTTOM_N else 0,
    }


def _scope_excluded(match: UniverseMatch) -> bool:
    """积分减半重组 playoff 段排除（比甲 4-6 月；月=北京墙钟）。"""
    months = PLAYOFF_SCOPE_EXCLUDED_MONTHS.get(match.league)
    return months is not None and match.kickoff.strftime("%m") in months


def _cell_season(match: UniverseMatch) -> str:
    """格 season 键——日历年联赛按 kickoff 年重键（F1），余按 corpus 键。"""
    if match.league in CALENDAR_YEAR_LEAGUES:
        return str(match.kickoff.year)
    return match.season


def _season_boundary_sids(ordered: Sequence[UniverseMatch]) -> set[str]:
    """
    跨年赛历次季早开球误键旧 cell 的行（F3）。

    检出=7 月 league 行且距 cell 内上一场 >45 天（夏窗跨季），以及其后
    同月紧随行（次季首轮跨周拆号）；日历年联赛 cell（重键后自洽）豁免——
    其 7 月行是季中（世界杯年夏歇 ~50 天形态不误伤）。被检出行按
    scope_flag='season_boundary_keying' 处置：榜/利害 NULL、不入折
    （真实 cell=次季，corpus 键不可达——诚实缺不冒充零表）。
    """
    if ordered and ordered[0].league in CALENDAR_YEAR_LEAGUES:
        return set()
    flagged: set[str] = set()
    prev_kickoff: dt.datetime | None = None
    prev_flagged = False
    for match in ordered:
        gap_days = (
            (match.kickoff - prev_kickoff).total_seconds() / 86400.0
            if prev_kickoff is not None
            else None
        )
        starts_run = (
            match.kickoff.month == SEASON_BOUNDARY_MONTH
            and gap_days is not None
            and gap_days > SEASON_BOUNDARY_GAP_DAYS
        )
        if starts_run or (
            prev_flagged and match.kickoff.month == SEASON_BOUNDARY_MONTH
        ):
            flagged.add(match.sid)
            prev_flagged = True
        else:
            prev_flagged = False
        prev_kickoff = match.kickoff
    return flagged


def _fold_cell(
    ordered: Sequence[UniverseMatch],
    *,
    skip_sids: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[Mapping[str, TeamState]], list[dt.datetime | None], CellBookEntry]:
    """
    联赛格逐场赛前态（12h 窗两指针）+ 折后序列（as-of 查询锚）。

    输入需按 (kickoff, sid) 升序。折叠输入=已结算、非 scope 排除且非
    skip_sids（赛历边界键行，F3）的行；states[i]/pits[i]=第 i 场赛前态与
    其信息输入最大 kickoff（无= None）。fold_kickoffs/states_after=逐折后
    累计（CellBook 查询面，跨场 rank 用）。
    """
    totals: dict[str, TeamState] = {}
    states: list[Mapping[str, TeamState]] = []
    pits: list[dt.datetime | None] = []
    fold_kickoffs: list[dt.datetime] = []
    states_after: list[Mapping[str, TeamState]] = []
    pointer = 0
    window = dt.timedelta(hours=INFO_CUTOFF_HOURS)
    last_folded: dt.datetime | None = None
    for match in ordered:
        cutoff = match.kickoff - window
        while pointer < len(ordered) and ordered[pointer].kickoff < cutoff:
            played = ordered[pointer]
            pointer += 1
            if not played.settled or _scope_excluded(played) or played.sid in skip_sids:
                continue
            home_pts, away_pts = _points(played.home_goals or 0, played.away_goals or 0)
            home = totals.setdefault(played.home, TeamState())
            away = totals.setdefault(played.away, TeamState())
            totals[played.home] = TeamState(
                pts_home=home.pts_home + home_pts,
                pts_away=home.pts_away,
                played=home.played + 1,
                gf=home.gf + (played.home_goals or 0),
                ga=home.ga + (played.away_goals or 0),
            )
            totals[played.away] = TeamState(
                pts_home=away.pts_home,
                pts_away=away.pts_away + away_pts,
                played=away.played + 1,
                gf=away.gf + (played.away_goals or 0),
                ga=away.ga + (played.home_goals or 0),
            )
            last_folded = played.kickoff
            fold_kickoffs.append(played.kickoff)
            states_after.append(dict(totals))
        states.append(dict(totals))
        pits.append(last_folded)
    teams = tuple(sorted({t for m in ordered for t in (m.home, m.away)}))
    book = CellBookEntry(
        teams=teams,
        fold_kickoffs=tuple(fold_kickoffs),
        states_after=tuple(states_after),
    )
    return states, pits, book


def _cluster_rounds(matches: Sequence[UniverseMatch]) -> list[int]:
    """轮次聚类（ps.LeagueMatch 适配——同律复用，比分位不参与聚类）。"""
    return cluster_matchdays(
        [
            LeagueMatch(
                sid=m.sid,
                league=m.league,
                season=m.season,
                kickoff=m.kickoff,
                home=m.home,
                away=m.away,
                home_goals=0,
                away_goals=0,
            )
            for m in matches
        ]
    )


def _in_final_window(kickoff: dt.datetime) -> bool:
    """决赛窗判据（F2「组夏窗完整」的库内实现，见 CUP_FINAL_JUNE_DAY 注）。"""
    return kickoff.month in CUP_FINAL_MONTHS or (
        kickoff.month == CUP_FINAL_JUNE and kickoff.day <= CUP_FINAL_JUNE_DAY
    )


def _cup_phases(
    group: Sequence[UniverseMatch],
) -> tuple[dict[str, str], int, int]:
    """
    杯赛 (league, season, stage) 组 → ({sid: cup_phase}, residue 行数, suspect 组数)。

    最小口径：qualifier=stage 透传；main 9-1 月=league_phase、2-8 月=
    knockout；main 段末场=final **仅当月 ∈ 5-8 月决赛窗**（F2 月护栏——
    进行中赛季/COVID 截断组的末场非决赛，phase 回落月界规则、组计
    cup_final_suspect 不冒充）。residue=knockout/final 行数（淘汰轮次序/
    回合制库内不可判定，账面标注）。
    """
    if not group:
        return {}, 0, 0
    ordered = sorted(group, key=lambda m: (m.kickoff, m.sid))
    if ordered[0].stage == "qualifier":
        return {m.sid: CUP_PHASE_QUALIFIER for m in ordered}, 0, 0
    last = ordered[-1]
    final_eligible = _in_final_window(last.kickoff)
    phases: dict[str, str] = {}
    residue = 0
    for m in ordered:
        phase = (
            CUP_PHASE_LEAGUE
            if m.kickoff.month in CUP_LEAGUE_PHASE_MONTHS
            else CUP_PHASE_KNOCKOUT
        )
        if m.sid == last.sid and final_eligible:
            phase = CUP_PHASE_FINAL
        phases[m.sid] = phase
        if phase in (CUP_PHASE_KNOCKOUT, CUP_PHASE_FINAL):
            residue += 1
    suspect = 0 if final_eligible else 1
    return phases, residue, suspect


def _league_cell_rows(
    league_cells: Mapping[tuple[str, str], list[UniverseMatch]],
    stats: ContextStats,
    raw_rows: list[dict[str, object]],
    book: CellBook,
    *,
    rebuilt_at: str,
) -> None:
    """联赛格逐行：轮次聚类+边界检出+赛前态折窗+利害派生入宽表行。"""
    stats.cells = len(league_cells)
    for (league, season), cell in sorted(league_cells.items()):
        ordered = sorted(cell, key=lambda m: (m.kickoff, m.sid))
        rounds = _cluster_rounds(ordered)
        boundary = _season_boundary_sids(ordered)
        stats.season_boundary_keyed_rows += len(boundary)
        states, pits, entry = _fold_cell(ordered, skip_sids=boundary)
        book[(league, season)] = entry
        n_teams = len(entry.teams)
        for i, match in enumerate(ordered):
            stats.league_rows += 1
            base: dict[str, object] = {
                "sid": match.sid,
                "league": league,
                "season": season,
                "kickoff": match.kickoff.isoformat(sep=" "),
                "stage": match.stage,
                "home_team": match.home,
                "away_team": match.away,
                "cup_phase": None,
                "round_index": rounds[i],
                "rounds_in_group": rounds[-1] if rounds else 0,
            }
            if _scope_excluded(match):
                stats.standings_scope_excluded += 1
                raw_rows.append(
                    {
                        **base,
                        "n_teams": n_teams,
                        "scope_flag": "playoff_excluded",
                        **_side_columns("home", _null_standings()),
                        **_side_columns("away", _null_standings()),
                        "pit_max_info_kickoff": None,
                        "rebuilt_at": rebuilt_at,
                    }
                )
                continue
            if match.sid in boundary:
                # F3：次季早开球误键旧 cell——真实格=次季（corpus 键不可达）
                raw_rows.append(
                    {
                        **base,
                        "n_teams": n_teams,
                        "scope_flag": "season_boundary_keying",
                        **_side_columns("home", _null_standings()),
                        **_side_columns("away", _null_standings()),
                        "pit_max_info_kickoff": None,
                        "rebuilt_at": rebuilt_at,
                    }
                )
                continue
            stats.standings_rows += 1
            state = states[i]
            ranks = _rank_universe(entry.teams, state)
            home_vals = {
                **_state_columns(state.get(match.home)),
                **_stakes(ranks, state, match.home),
            }
            away_vals = {
                **_state_columns(state.get(match.away)),
                **_stakes(ranks, state, match.away),
            }
            home_vals["rank_pre"], home_vals["tie_flag"] = ranks[match.home]
            away_vals["rank_pre"], away_vals["tie_flag"] = ranks[match.away]
            raw_rows.append(
                {
                    **base,
                    "n_teams": n_teams,
                    "scope_flag": None,
                    **_side_columns("home", home_vals),
                    **_side_columns("away", away_vals),
                    "pit_max_info_kickoff": (
                        pit.isoformat(sep=" ") if (pit := pits[i]) is not None else None
                    ),
                    "rebuilt_at": rebuilt_at,
                }
            )


def build_match_context(
    universe: Sequence[UniverseMatch], *, rebuilt_at: str = ""
) -> tuple[list[ContextRow], dict[str, int], CellBook]:
    """
    四件套之榜/轮：逐场宽表行 + 覆盖率账片段 + 联赛格 as-of 查询锚。

    league 行：赛前态（12h 窗）+利害；杯行：phase/轮组、榜 NULL。
    """
    stats = ContextStats(universe_rows=len(universe))
    book: CellBook = {}
    raw_rows: list[dict[str, object]] = []
    league_cells: dict[tuple[str, str], list[UniverseMatch]] = {}
    cup_groups: dict[tuple[str, str, str], list[UniverseMatch]] = {}
    for match in sorted(universe, key=lambda m: (m.league, m.season, m.kickoff, m.sid)):
        if not match.settled:
            stats.unsettled_rows += 1
        if match.stage == "league":
            cell_season = _cell_season(match)
            if cell_season != match.season:
                stats.seasons_rekeyed_rows += 1
            league_cells.setdefault((match.league, cell_season), []).append(match)
        else:
            cup_groups.setdefault(
                (match.league, _cell_season(match), match.stage), []
            ).append(match)
    _league_cell_rows(league_cells, stats, raw_rows, book, rebuilt_at=rebuilt_at)
    for (league, season, stage), group in sorted(cup_groups.items()):
        ordered = sorted(group, key=lambda m: (m.kickoff, m.sid))
        rounds = _cluster_rounds(ordered)
        phases, residue, suspect = _cup_phases(ordered)
        stats.cup_rows += len(ordered)
        stats.cup_round_residue += residue
        stats.cup_final_suspect += suspect
        stats.standings_null_cup += len(ordered)
        for i, match in enumerate(ordered):
            raw_rows.append(
                {
                    "sid": match.sid,
                    "league": league,
                    "season": season,
                    "kickoff": match.kickoff.isoformat(sep=" "),
                    "stage": stage,
                    "home_team": match.home,
                    "away_team": match.away,
                    "cup_phase": phases[match.sid],
                    "round_index": rounds[i],
                    "rounds_in_group": rounds[-1] if rounds else 0,
                    "n_teams": None,
                    "scope_flag": None,
                    **_side_columns("home", _null_standings()),
                    **_side_columns("away", _null_standings()),
                    "pit_max_info_kickoff": None,
                    "rebuilt_at": rebuilt_at,
                }
            )
    raw_rows.sort(key=lambda r: str(r["sid"]))
    rows = cast("list[ContextRow]", raw_rows)
    return rows, stats.as_dict(), book


def _state_columns(state: TeamState | None) -> dict[str, int]:
    """TeamState → 榜列（无态=零态）。"""
    entry = state or TeamState()
    return {
        "pts_pre": entry.pts,
        "pts_home_pre": entry.pts_home,
        "pts_away_pre": entry.pts_away,
        "played_pre": entry.played,
        "gf_pre": entry.gf,
        "ga_pre": entry.ga,
    }


# —— 纯函数：密集度/未来赛程 ——


def _elo_asof(points: Sequence[EloPoint], cutoff: dt.datetime) -> EloPoint | None:
    """截至 cutoff 的最近一锚（严格 <；无= None 诚实缺）。"""
    kickoffs = [p.kickoff for p in points]
    idx = bisect_left(kickoffs, cutoff) - 1
    return points[idx] if idx >= 0 else None


def _pairing_pit_safe(next_match: UniverseMatch, phase: str | None) -> int:
    """对阵预排可知性：联赛=预排；杯按 phase（league_phase=抽签预排）。"""
    if next_match.stage == "league":
        return 1
    return 1 if phase in PAIRING_PIT_SAFE_PHASES else 0


def _density_fields(
    prior: Sequence[UniverseMatch], moment: dt.datetime
) -> tuple[dict[int, int], float | None]:
    """
    过去密集度：N 日窗场次（物理发生，窗开区间）+ 距上场间歇天数。

    无历史（队首战）间歇=None（休赛间歇=无穷，消费方自判阈值）。
    """
    counts = {
        days: sum(1 for m in prior if m.kickoff > moment - dt.timedelta(days=days))
        for days in DENSITY_WINDOWS_DAYS
    }
    gap = (moment - prior[-1].kickoff).total_seconds() / 86400.0 if prior else None
    return counts, gap


def _next_of(team: str, nxt: UniverseMatch) -> tuple[str, str]:
    """下一场里 team 的 (主客位, 对手)。"""
    side = "home" if nxt.home == team else "away"
    opponent = nxt.away if nxt.home == team else nxt.home
    return side, opponent


def _enrich_next_elo(
    row: dict[str, object],
    *,
    opponents: Sequence[tuple[str, str]],
    timeline: Mapping[str, list[EloPoint]],
    info_cutoff: dt.datetime,
) -> list[dt.datetime]:
    """
    回填对手当期 Elo（12h 窗 as-of）——(目标列, 对手名) 逐个折。

    返回折入的 Elo 锚 kickoff 列表（PIT 审计源）；对手无锚=列保持 None。
    """
    sources: list[dt.datetime] = []
    for target_col, opp_name in opponents:
        anchor = _elo_asof(timeline.get(opp_name, ()), info_cutoff)
        if anchor is not None:
            row[target_col] = anchor.post
            sources.append(anchor.kickoff)
    return sources


@dataclass(frozen=True)
class ScheduleContext:
    """密集度/未来构建的共享索引（build 一次构建、逐行消费）。"""

    by_team: Mapping[str, list[UniverseMatch]]
    team_keys: Mapping[str, list[tuple[dt.datetime, str]]]
    timeline: Mapping[str, list[EloPoint]]
    cup_phase_by_sid: Mapping[str, str]


def _schedule_row_for(
    match: UniverseMatch,
    side: str,
    team: str,
    ctx: ScheduleContext,
    *,
    cell_book: CellBook | None,
    rebuilt_at: str,
    stats: ScheduleStats,
) -> dict[str, object]:
    """一场×一侧的 schedule 行（密集度/未来/Elo as-of + 覆盖率计数）。"""
    cutoff_window = dt.timedelta(hours=INFO_CUTOFF_HOURS)
    played_list = ctx.by_team[team]
    pos = bisect_left(ctx.team_keys[team], (match.kickoff, match.sid))
    prior = played_list[:pos]
    later = played_list[pos + 1 :]
    moment = match.kickoff
    density, days_since_prev = _density_fields(prior, moment)
    next_match = later[0] if later else None
    next_lg = next((m for m in later if m.stage == "league"), None)
    info_cutoff = moment - cutoff_window
    own_anchor = _elo_asof(ctx.timeline.get(team, ()), info_cutoff)
    row: dict[str, object] = {
        "sid": match.sid,
        "side": side,
        "team": team,
        "kickoff": moment.isoformat(sep=" "),
        "league": match.league,
        "season": _cell_season(match),  # F1：日历年联赛重键（与 context 面同语义）
        "stage": match.stage,
        **{f"matches_prev_{d}d": density[d] for d in DENSITY_WINDOWS_DAYS},
        "days_since_prev": days_since_prev,
        "next_days_gap": None,
        "next_league": None,
        "next_stage": None,
        "next_cup_phase": None,
        "next_side": None,
        "next_opponent": None,
        "next_opponent_elo_now": None,
        "next_pairing_pit_safe": None,
        "nextlg_days_gap": None,
        "nextlg_opponent": None,
        "nextlg_side": None,
        "nextlg_opponent_rank_now": None,
        "nextlg_opponent_elo_now": None,
        "elo_now": own_anchor.post if own_anchor is not None else None,
        "pit_max_info_kickoff": None,
        "rebuilt_at": rebuilt_at,
    }
    pit_sources: list[dt.datetime] = (
        [own_anchor.kickoff] if own_anchor is not None else []
    )
    if next_match is not None:
        stats.next_any_covered += 1
        row["next_days_gap"] = (next_match.kickoff - moment).total_seconds() / 86400.0
        row["next_league"] = next_match.league
        row["next_stage"] = next_match.stage
        row["next_cup_phase"] = ctx.cup_phase_by_sid.get(next_match.sid)
        nxt_side, nxt_opp = _next_of(team, next_match)
        row["next_side"] = nxt_side
        row["next_opponent"] = nxt_opp
        row["next_pairing_pit_safe"] = _pairing_pit_safe(
            next_match, ctx.cup_phase_by_sid.get(next_match.sid)
        )
        if row["next_pairing_pit_safe"] == 0:
            stats.next_pairing_pit_unsafe += 1
        elo_hits = _enrich_next_elo(
            row,
            opponents=[("next_opponent_elo_now", nxt_opp)],
            timeline=ctx.timeline,
            info_cutoff=info_cutoff,
        )
        if elo_hits:
            stats.next_opponent_elo_covered += 1
        pit_sources.extend(elo_hits)
    if next_lg is not None:
        stats.nextlg_covered += 1
        row["nextlg_days_gap"] = (next_lg.kickoff - moment).total_seconds() / 86400.0
        lg_side, lg_opp = _next_of(team, next_lg)
        row["nextlg_side"] = lg_side
        row["nextlg_opponent"] = lg_opp
        elo_hits = _enrich_next_elo(
            row,
            opponents=[("nextlg_opponent_elo_now", lg_opp)],
            timeline=ctx.timeline,
            info_cutoff=info_cutoff,
        )
        pit_sources.extend(elo_hits)
        row["nextlg_opponent_rank_now"] = _nextlg_opponent_rank(
            next_lg, lg_opp, info_cutoff, cell_book
        )
        if row["nextlg_opponent_rank_now"] is not None:
            stats.nextlg_opponent_rank_covered += 1
    if days_since_prev is not None:
        stats.days_since_prev_covered += 1
    if own_anchor is not None:
        stats.elo_now_covered += 1
    row["pit_max_info_kickoff"] = (
        max(pit_sources).isoformat(sep=" ") if pit_sources else None
    )
    stats.rows += 1

    return row


def build_team_schedule(
    universe: Sequence[UniverseMatch],
    elo_load: EloLoad | Mapping[str, list[EloPoint]],
    cell_book: CellBook | None = None,
    *,
    rebuilt_at: str = "",
) -> tuple[list[ScheduleRow], dict[str, int]]:
    """
    四件套之密集度/未来：逐场×主客长表行 + 覆盖率账片段。

    密集度=物理发生（(kickoff, sid) 全序下本场之前）；未来=既排（之后）；
    Elo/排名=信息类（< 开球−12h 窗，``_elo_asof``/``CellBookEntry`` 同窗）。
    ``elo_load`` 接受 EloLoad 或裸 timeline（测试接缝）。
    """
    timeline: Mapping[str, list[EloPoint]] = (
        elo_load.timeline if isinstance(elo_load, EloLoad) else elo_load
    )
    stats = ScheduleStats()
    ordered_all = sorted(universe, key=lambda m: (m.kickoff, m.sid))
    by_team: dict[str, list[UniverseMatch]] = {}
    cup_groups: dict[tuple[str, str, str], list[UniverseMatch]] = {}
    for match in ordered_all:
        by_team.setdefault(match.home, []).append(match)
        by_team.setdefault(match.away, []).append(match)
        if match.stage != "league":
            cup_groups.setdefault((match.league, match.season, match.stage), []).append(
                match
            )
    team_keys: dict[str, list[tuple[dt.datetime, str]]] = {
        team: [(m.kickoff, m.sid) for m in matches] for team, matches in by_team.items()
    }
    # 杯 phase 图一次预计算（next_cup_phase/对阵可知性回填用）
    cup_phase_by_sid: dict[str, str] = {}
    for group in cup_groups.values():
        phases, _residue, _suspect = _cup_phases(group)
        cup_phase_by_sid.update(phases)
    ctx = ScheduleContext(
        by_team=by_team,
        team_keys=team_keys,
        timeline=timeline,
        cup_phase_by_sid=cup_phase_by_sid,
    )
    raw_rows: list[dict[str, object]] = []
    for match in ordered_all:
        for side, team in (("home", match.home), ("away", match.away)):
            raw_rows.append(
                _schedule_row_for(
                    match,
                    side,
                    team,
                    ctx,
                    cell_book=cell_book,
                    rebuilt_at=rebuilt_at,
                    stats=stats,
                )
            )
    rows = cast("list[ScheduleRow]", raw_rows)
    return rows, stats.as_dict()


def _nextlg_opponent_rank(
    next_lg: UniverseMatch,
    lg_opp: str,
    info_cutoff: dt.datetime,
    cell_book: CellBook | None,
) -> int | None:
    """
    联赛限定下一场对手的当期联赛排名（格 as-of 查询锚）。

    F5：nextlg 跨季时（次季首轮）对手在**该格** as-of 态未出场
    （played=0/缺态）——零表按码点序产出的「合法小整数」是名次幻影，
    置 None 诚实缺；无格/无队同置 None。
    """
    if cell_book is None:
        return None
    entry = cell_book.get((next_lg.league, _cell_season(next_lg)))
    if entry is None:
        return None
    opp_state = entry.state_asof(info_cutoff).get(lg_opp)
    if opp_state is None or opp_state.played == 0:
        return None
    hit = entry.rank_asof(lg_opp, info_cutoff)
    return hit[0] if hit is not None else None


# —— PIT tripwire（构建期绊线；主体=构造窗+交叉对账+黄金例） ——


def pit_assert_info_rows(rows: Sequence[Mapping[str, object]]) -> None:
    """
    信息类输入 PIT tripwire（F6 定位=绊线非防线主体）。

    审计列非空行须严格早于开球−12h。

    窗折叠/bisect 为构造性保证（正确时本断言永不触发）；证据链主体=
    交叉对账+黄金例。违例即 AssertionError（构建失败不落半面）；窗界等号
    =违规（折叠条件 kickoff < cutoff 严格——比 gold「恰开球放行」更紧一档，
    因本面折叠的是赛果信息而非快照价）。
    """
    bad: list[str] = []
    for row in rows:
        pit = row.get("pit_max_info_kickoff")
        if pit is None:
            continue
        kickoff = dt.datetime.fromisoformat(str(row["kickoff"]))
        pit_dt = dt.datetime.fromisoformat(str(pit))
        if pit_dt >= kickoff - dt.timedelta(hours=INFO_CUTOFF_HOURS):
            bad.append(f"sid={row.get('sid')} pit={pit} kickoff={row['kickoff']}")
    if bad:
        raise AssertionError(
            "decade_context PIT violation（信息输入晚于开球−12h 窗界）: "
            + "; ".join(bad[:5])
        )


# —— 重建闭环（研究库） ——


_CONTEXT_INSERT = """
INSERT INTO decade_match_context (
    sid, league, season, kickoff, stage, home_team, away_team, cup_phase,
    round_index, rounds_in_group, n_teams, scope_flag,
    home_pts_pre, home_pts_home_pre, home_pts_away_pre, home_played_pre,
    home_gf_pre, home_ga_pre, home_rank_pre, home_tie_flag,
    away_pts_pre, away_pts_home_pre, away_pts_away_pre, away_played_pre,
    away_gf_pre, away_ga_pre, away_rank_pre, away_tie_flag,
    home_title_gap, home_bottom_gap, home_rank_from_bottom,
    home_title_race, home_relegation_fight,
    away_title_gap, away_bottom_gap, away_rank_from_bottom,
    away_title_race, away_relegation_fight,
    pit_max_info_kickoff, rebuilt_at)
VALUES (
    :sid, :league, :season, :kickoff, :stage, :home_team, :away_team,
    :cup_phase, :round_index, :rounds_in_group, :n_teams, :scope_flag,
    :home_pts_pre, :home_pts_home_pre, :home_pts_away_pre, :home_played_pre,
    :home_gf_pre, :home_ga_pre, :home_rank_pre, :home_tie_flag,
    :away_pts_pre, :away_pts_home_pre, :away_pts_away_pre, :away_played_pre,
    :away_gf_pre, :away_ga_pre, :away_rank_pre, :away_tie_flag,
    :home_title_gap, :home_bottom_gap, :home_rank_from_bottom,
    :home_title_race, :home_relegation_fight,
    :away_title_gap, :away_bottom_gap, :away_rank_from_bottom,
    :away_title_race, :away_relegation_fight,
    :pit_max_info_kickoff, :rebuilt_at)
"""

_SCHEDULE_INSERT = """
INSERT INTO decade_team_schedule (
    sid, side, team, kickoff, league, season, stage,
    matches_prev_7d, matches_prev_14d, matches_prev_21d, days_since_prev,
    next_days_gap, next_league, next_stage, next_cup_phase, next_side,
    next_opponent, next_opponent_elo_now, next_pairing_pit_safe,
    nextlg_days_gap, nextlg_opponent, nextlg_side,
    nextlg_opponent_rank_now, nextlg_opponent_elo_now,
    elo_now, pit_max_info_kickoff, rebuilt_at)
VALUES (
    :sid, :side, :team, :kickoff, :league, :season, :stage,
    :matches_prev_7d, :matches_prev_14d, :matches_prev_21d, :days_since_prev,
    :next_days_gap, :next_league, :next_stage, :next_cup_phase, :next_side,
    :next_opponent, :next_opponent_elo_now, :next_pairing_pit_safe,
    :nextlg_days_gap, :nextlg_opponent, :nextlg_side,
    :nextlg_opponent_rank_now, :nextlg_opponent_elo_now,
    :elo_now, :pit_max_info_kickoff, :rebuilt_at)
"""


def rebuild_decade_context(
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    now: str | None = None,
) -> dict[str, object]:
    """
    全量重建四件套两表（幂等：DELETE+INSERT 一事务；空语料零行）。

    只读 duck 桥、只写研究库三表；构建期 PIT 断言违例即炸（不落半面）；
    duck 桥缺席=degraded 零动作不清旧面。stats=覆盖率账（验收三账之一）。
    """
    if duck_con is None:
        return {
            "face_version": FACE_VERSION,
            "rows": 0,
            "degraded": mapping.BRIDGE_UNAVAILABLE,
        }
    rebuilt_at = now or utc_now_iso()
    universe, dropped_rows = load_universe(duck_con)
    elo = load_elo_points(duck_con)
    context_rows, ctx_stats, book = build_match_context(universe, rebuilt_at=rebuilt_at)
    schedule_rows, sched_stats = build_team_schedule(
        universe, elo, book, rebuilt_at=rebuilt_at
    )
    pit_assert_info_rows(context_rows)
    pit_assert_info_rows(schedule_rows)
    # F8：三行数+全行序 digest 入持久化 stats（prereg 钉 face 版本用的指纹——
    # 重跑同 now 同语料须逐字节复现；digest=两表全行按落库序 repr 的 sha256）
    digest = hashlib.sha256()
    for row in context_rows:
        digest.update(repr(tuple(row.values())).encode())
    for row in schedule_rows:
        digest.update(repr(tuple(row.values())).encode())
    stats: dict[str, object] = {
        "face_version": FACE_VERSION,
        **ctx_stats,
        "context_rows": len(context_rows),
        "schedule_rows": len(schedule_rows),
        "rows": len(context_rows) + len(schedule_rows),
        "rows_digest": digest.hexdigest(),
        "universe_dropped_rows": dropped_rows,
        "schedule": sched_stats,
        "next_fixture_semantics": "end_state_schedule",
        "elo_rows": sum(len(v) for v in elo.timeline.values()),
        "elo_teams": len(elo.timeline),
        "elo_chain_mismatches": elo.chain_mismatches,
        "elo_degraded": elo.degraded,
        "rebuilt_at": rebuilt_at,
    }
    with atomic(conn):
        conn.execute("DELETE FROM decade_match_context")
        conn.executemany(_CONTEXT_INSERT, context_rows)
        conn.execute("DELETE FROM decade_team_schedule")
        conn.executemany(_SCHEDULE_INSERT, schedule_rows)
        conn.execute(
            """
            INSERT INTO decade_derive_state (face, rebuilt_at, stats)
            VALUES (?, ?, ?)
            ON CONFLICT(face) DO UPDATE SET
                rebuilt_at = excluded.rebuilt_at, stats = excluded.stats
            """,
            (FACE_NAME, rebuilt_at, json.dumps(stats, ensure_ascii=False)),
        )
    return stats


def derive_state(conn: sqlite3.Connection) -> dict[str, object] | None:
    """最近一次派生现态（从未派生=None）。"""
    row = conn.execute(
        "SELECT stats FROM decade_derive_state WHERE face = ?", (FACE_NAME,)
    ).fetchone()
    if row is None:
        return None
    parsed: dict[str, object] = json.loads(str(row["stats"]))
    return parsed


# —— 与 prematch_standings 2023+ 段交叉对账（验收=偏差账） ——


#: 偏差样本上限（账面可读性；全量偏差数在上限外仍计数）
_CROSSCHECK_SAMPLE_MAX = 20

_COMPARE_FIELDS: tuple[tuple[str, str, str], ...] = (
    # (报告字段, 我方列, 基线列)
    ("pts_total", "pts_pre", "pts_total_pre"),
    ("pts_home", "pts_home_pre", "pts_home_pre"),
    ("pts_away", "pts_away_pre", "pts_away_pre"),
    ("played", "played_pre", "played_pre"),
    ("matchday_index", "round_index", "matchday_index"),
    ("rank_total", "rank_pre", "rank_total_pre"),
    ("tie_flag", "tie_flag", "tie_flag"),
)


def crosscheck_prematch_standings(
    conn: sqlite3.Connection, main_conn: sqlite3.Connection
) -> dict[str, object]:
    """
    我方联赛榜 × 主库 prematch_standings（v63，2023+ 准入面）偏差账。

    键=(sid, team_name)；只比对我方有榜行（stage=league 且 scope 未排除）。
    偏差源预期=①基线 quarantined 格（其行缺、我方在→mine_only 归因）②基线
    聚类输入=仅已结算（我方=全赛程，进行中格轮号可差）③基线 stale（语料
    扩后未重建）。全部单列不藏；基线 face_derive_state 回执随账。
    """
    mine: dict[tuple[str, str], dict[str, object]] = {}
    for row in conn.execute(
        """
        SELECT sid, league, season, home_team, away_team,
               home_pts_pre, home_pts_home_pre, home_pts_away_pre,
               home_played_pre, home_rank_pre, home_tie_flag, round_index,
               away_pts_pre, away_pts_home_pre, away_pts_away_pre,
               away_played_pre, away_rank_pre, away_tie_flag
        FROM decade_match_context
        WHERE stage = 'league' AND scope_flag IS NULL AND home_pts_pre IS NOT NULL
        """
    ):
        for side, team in (("home", row["home_team"]), ("away", row["away_team"])):
            mine[(row["sid"], team)] = {
                "league": row["league"],
                "season": row["season"],
                "pts_pre": row[f"{side}_pts_pre"],
                "pts_home_pre": row[f"{side}_pts_home_pre"],
                "pts_away_pre": row[f"{side}_pts_away_pre"],
                "played_pre": row[f"{side}_played_pre"],
                "rank_pre": row[f"{side}_rank_pre"],
                "tie_flag": row[f"{side}_tie_flag"],
                "round_index": row["round_index"],
            }
    baseline: dict[tuple[str, str], sqlite3.Row] = {
        (row["sid"], row["team_name"]): row
        for row in main_conn.execute(
            """
            SELECT sid, league, season, team_name, pts_home_pre, pts_away_pre,
                   pts_total_pre, played_pre, matchday_index, rank_total_pre,
                   tie_flag
            FROM prematch_standings
            """
        )
    }
    deviations = {key: 0 for key, _mine_col, _base_col in _COMPARE_FIELDS}
    samples: list[dict[str, object]] = []
    by_cell: dict[tuple[str, str], int] = {}
    compared = 0
    for key, mine_row in sorted(mine.items()):
        base = baseline.get(key)
        if base is None:
            continue
        compared += 1
        for report_key, mine_col, base_col in _COMPARE_FIELDS:
            if mine_row[mine_col] != base[base_col]:
                deviations[report_key] += 1
                cell = (str(mine_row["league"]), str(mine_row["season"]))
                by_cell[cell] = by_cell.get(cell, 0) + 1
                if len(samples) < _CROSSCHECK_SAMPLE_MAX:
                    samples.append(
                        {
                            "sid": key[0],
                            "team": key[1],
                            "field": report_key,
                            "mine": mine_row[mine_col],
                            "baseline": base[base_col],
                            "league": mine_row["league"],
                            "season": mine_row["season"],
                        }
                    )
    baseline_state = main_conn.execute(
        "SELECT stats FROM face_derive_state WHERE face = 'prematch_standings'"
    ).fetchone()
    quarantined_cells: set[tuple[str, str]] = set()
    baseline_rebuilt_at: str | None = None
    if baseline_state is not None:
        parsed = json.loads(str(baseline_state["stats"]))
        baseline_rebuilt_at = cast("str | None", parsed.get("rebuilt_at"))
        for cell in parsed.get("quarantined", []):
            quarantined_cells.add((str(cell["league"]), str(cell["season"])))
    mine_only_keys = sorted(set(mine) - set(baseline))
    baseline_only_keys = sorted(set(baseline) - set(mine))
    mine_only_in_quarantine = sum(
        1
        for key in mine_only_keys
        if (str(mine[key]["league"]), str(mine[key]["season"])) in quarantined_cells
    )
    # F3 归因：baseline_only 中被我方 boundary-keying 检出者（基线继承同款
    # 误键——其行值=旧季终榜，我方置 NULL 后自然落在对照外）
    boundary_sids = {
        str(row["sid"])
        for row in conn.execute(
            """
            SELECT sid FROM decade_match_context
            WHERE scope_flag = 'season_boundary_keying'
            """
        )
    }
    baseline_only_boundary = sum(
        1 for key in baseline_only_keys if key[0] in boundary_sids
    )
    return {
        "n_mine_eligible": len(mine),
        "n_baseline": len(baseline),
        "n_compared": compared,
        "mine_only": len(mine_only_keys),
        "mine_only_in_baseline_quarantine": mine_only_in_quarantine,
        "baseline_only": len(baseline_only_keys),
        "baseline_only_boundary_keyed": baseline_only_boundary,
        "deviations": deviations,
        "deviation_samples": samples,
        "deviations_by_cell": [
            {"league": league, "season": season, "n": n}
            for (league, season), n in sorted(by_cell.items(), key=lambda kv: -kv[1])[
                :20
            ]
        ],
        "baseline_rebuilt_at": baseline_rebuilt_at,
        "baseline_quarantined_cells": sorted(quarantined_cells),
    }
