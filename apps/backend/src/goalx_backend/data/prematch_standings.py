"""
赛前积分榜派生面（edge-deep 票 12 / E-48 D 线：H13 dead rubber 先行）。

票 29 设计稿（``.scratch/autoresearch-20261107/reports/29-dead-rubber-pit.md``
§设计稿六条）的落地：per (sid, team) 长表 ``prematch_standings``（v63，
data 域归属 ADR-0008），字段=sid/league/season/kickoff/team_id/team_name/
pts_home_pre/pts_away_pre/pts_total_pre/played_pre/matchday_index/
rank_total_pre/tie_flag + snapshot_observed_at（audit）。

**内容 PIT 准入（票 29 条 3-4）**：

- 特征值=fixture_universe 已结算赛果的**确定性重建**（构造性 PIT，永不
  前视）——逐场赛前态只累计 kickoff < 本场开球−12h 的已结算赛（赛日窗
  口径，票 29 §C 定峰：全局一致率 0.901）；observed_at **不作准入键**
  （全库零行过线，只证明抓取晚不证明内容晚）。
- match_analysis 快照（bronze homeScoreStr/guestScoreStr）只作**构建期
  cross-validation**：逐格（联赛×赛季）逐队一致率 ≥0.90 断言，fail→
  该格行不入表（quarantine），逐格 agreement/n_obs 落 face_derive_state
  stats 可查（晨检项 28 消费）。无快照格（cv_uncovered）仍准入——特征值
  主从=重建本身。快照解析失败行/队名不匹配行独立计数
  （snapshot_rows_dropped/snapshot_teams_unmatched），全拒或全不匹配致
  n_obs=0 的格标 cv_degraded_parse 仍准入但 stats 单列——CV 分母塌缩不
  与真无快照混淆（correctness F1）。
- 快照 observed_at 随行 snapshot_observed_at 列仅作 audit trail。

**首版准入面**：联赛 stage=league、票 29 点名联赛集（英超/西甲/德甲/意甲/
法甲/英冠/苏超/土超/荷甲/葡超——设计稿文面计数「9 联赛」系源报告对点名
集合的计数笔误，按点名集执行；挪超按日历年重键、比甲聚合口径诊断各挂
前置小项，首版不入）。杯赛小组面零数据（票 29 §覆盖面）不建面。赛季下界
=2016-17（edge-correct 票 11 E-70 扩窗勘正，correctness F2，2026-11-18：
首版拟至 2015-16 的前提「corpus 赛果 2015-16 全量在库」经逐格普查证伪
——10 准入联赛 2015-16 格全部 2016-01 起半季（英超 190/380、英冠
265/552、意甲/西甲 211/380、苏超 108/228 等），系票 07 资产盘点把
「455 场起」误读为全量；半季格 pts_pre=「1 月起零起点累计」非真实季内
累计（~4,030 行无标记语义错误），故收至经逐格验证全量的 2016-17 起，
并加逐格完整性守卫（季始窗 7-9 月 + 已完结季场次下界，见
``cell_completeness_reason``）防 corpus 后续同类缺口。早季无
match_analysis 快照格走 cv_uncovered 仍准入，构造性 PIT 语义不变）。

**轮次号 matchday_index**：kickoff 聚类——隔 96h 或同轮队重复即断轮
  （补赛晚踢按实际开球落轮，轮号近似；末两轮判读主判读面=队相对口径
  （prereg-e48 §1.4），本聚类口径仅作敏感性臂随报，碎裂度（每格
  cluster_count/cluster_overshoot）随 stats 冻结进 prereg——correctness F2）。

**排名 tie-break**：payload 无净胜球——定长规则=(积分降序, 场次升序,
  队名 Unicode 码点升序)；(积分, 场次) 与他队并列 → tie_flag=1（名次
  含并列注记，消费方自判）。

**team_id**：srct 同站折（srct_identity.srct_club_index，srct_club_seasons
队籍面）——覆盖域=GB 双联赛（票 09 语料面），域外诚实 NULL 计数入 stats。

重建纪律：DELETE+INSERT 全量一事务（atomic，幂等；v61 srct_tenure_silver
先例）；duck 桥缺席=degraded 零动作不清旧面（materialize_results 先例）；
空语料零行不炸。bronze 快照装载流式遍（latest_bronze_rows 全物化对
~10 万行 analysis 语料过重），仅留每 sid 最新抓取的三列。
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

import duckdb

from goalx_backend.data import mapping
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_silver, srct_tenure
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES
from goalx_backend.data.silver import dataset_digest
from goalx_backend.data.srct_identity import SrctClubIndex, srct_club_index
from goalx_backend.db import atomic, utc_now_iso

FACE_NAME = "prematch_standings"
STANDINGS_VERSION = "prematch_standings_v1"

#: 首版准入联赛（票 29 设计稿点名集合；挪超/比甲挂前置小项不入）
ADMITTED_LEAGUES: tuple[str, ...] = (
    "英超",
    "西甲",
    "德甲",
    "意甲",
    "法甲",
    "英冠",
    "苏超",
    "土超",
    "荷甲",
    "葡超",
)
#: 赛季下界（票 11 E-70 扩窗勘正 correctness F2：「corpus 2015-16 全量在库」
#: 前提证伪——10 准入联赛 2015-16 格全部 2016-01 起半季，收至逐格验证
#: 全量的 2016-17；见模块 docstring「首版准入面」与逐格完整性守卫）
SEASON_FROM = "2016-17"
#: 逐格 cross-validation 一致率门（票 29 条 3）
CV_AGREEMENT_MIN = 0.90
#: 赛日窗（票 29 §C 定峰 12h：剔除开球前 12h 内已赛场次）
MATCHDAY_WINDOW_HOURS = 12
#: 轮次聚类断轮阈（小时）：周五晚→周一晚一轮 ~73h；周末→次周末 >120h
ROUND_GAP_HOURS = 96
#: 逐格完整性守卫·季始窗月域（correctness F2，票 11 E-70）：欧洲主流联赛
#: 2016-17 起历季首球实测 8-9 月（covid 2020-21 最晚 9 月中）；窗留 7 月
#: 裕量（早开联赛）。格首行 kickoff 月不在窗内=格头缺（corpus 2015-16
#: 半季格实态：10 联赛全部 2016-01 起）⇒ 该格拒入+stats 单列。
SEASON_START_MONTHS = (7, 8, 9)
#: 逐格完整性守卫·完季判定界：季标签头年+1 年的此月 1 日=确定完季（末轮
#: 5-6 月+补赛余量）。此前=在途季，场次判据豁免（尾部进行中非缺口）——
#: 否则每次季中重建都会误拒当季格。
SEASON_ENDED_MONTH = 7
#: 逐格完整性守卫·各联赛历史最大赛制规模（场次数；corpus 2016-17 起历季
#: 实测上限——意甲 2020-21 390=疫情补赛、英冠 2021-22 563=附加赛、
#: 土超 2020-21 420=20 队缩编前末季、苏超 2020-21 231）。作场次下界的
#: 联赛期望帽：纯自身 n×(n−1) 会被队名漂移灌水（corpus 土超/葡超单季
#: 队名可达 22-25 个 → 双循环下界虚高误拒 305/321 场合法格，实测教训），
#: 联赛帽防灌水、自身项护小联赛/测试 fixture（4 队 12 场完整双循环）。
LEAGUE_EXPECTED_MATCHES: dict[str, int] = {
    "英超": 380,
    "西甲": 380,
    "德甲": 306,
    "意甲": 390,
    "法甲": 380,
    "英冠": 563,
    "苏超": 231,
    "土超": 420,
    "荷甲": 306,
    "葡超": 306,
}
#: 逐格完整性守卫·场次下界份额：已完结季格内场次 < share×min(自身双循环
#: 下界, 联赛期望帽) ⇒ 拒入。阈依据（corpus 实测）：半季格占完整季
#: 47-56%（英超 190/380、英冠 265/552、意甲/西甲 211/380）；covid 缩季
#: 合法格 ≥73%（法甲 2019-20 279/380、荷甲 232/306）——2/3 居中分离
#: 两类；苏超 split 赛制 228>132 天然不触；近全格（土超 2023-24 379、
#: 英冠 2018-19 551）不误伤。
CELL_MIN_MATCH_SHARE = 2 / 3

DuckCon = duckdb.DuckDBPyConnection

# 快照行形态（票 29 同款解析）：`[1,25,'利物浦',45`（rank, ?, 队名, 积分）
_ROW_RE = re.compile(r"^\[?(\d+),(\d+),'([^']+)',(\d+)$")


@dataclass(frozen=True)
class LeagueMatch:
    """fixture_universe 一行（联赛面、已结算；kickoff=站点墙钟北京 naive）。"""

    sid: str
    league: str
    season: str
    kickoff: dt.datetime
    home: str
    away: str
    home_goals: int
    away_goals: int


@dataclass(frozen=True)
class Snapshot:
    """match_analysis bronze 最新捕获的 standings 快照（票 29 §B：冻结赛日快照）。"""

    observed_at: str
    home: dict[str, int]  # 主场拆分榜：队名 → 积分
    away: dict[str, int]  # 客场拆分榜
    rows_dropped: int = 0  # 解析失败行数（correctness F1：拒行不静默）


class StandingRow(TypedDict):
    """prematch_standings 一行。"""

    sid: str
    league: str
    season: str
    kickoff: str
    team_id: int | None
    team_name: str
    pts_home_pre: int
    pts_away_pre: int
    pts_total_pre: int
    played_pre: int
    matchday_index: int
    rank_total_pre: int
    tie_flag: int
    snapshot_observed_at: str | None
    rebuilt_at: str


class CellCV(TypedDict):
    """一格交叉验证/准入读数（rebuild 聚合与 quarantine 记账消费）。"""

    league: str
    season: str
    n_obs: int
    n_hit: int
    agreement: float | None
    admitted: bool
    snapshot_rows_dropped: int  # correctness F1：bronze 快照行解析失败计数
    snapshot_teams_unmatched: int  # correctness F1：队名漂移不入分母计数
    cv_degraded_parse: bool  # 有快照但 n_obs=0（全拒/全不匹配）≠真无快照
    cluster_count: int  # correctness F2：本格轮次簇数（碎裂度敏感性臂）
    cluster_overshoot: int  # 簇数 − 每队场数/2 整数近似（期望轮数）


def _parse_score_rows(rows: Sequence[str]) -> tuple[dict[str, int], int]:
    """
    快照行 → ({队名: 积分}, 解析失败行数)（correctness F1：拒行不静默）。

    坏行计数上抛（Snapshot.rows_dropped）——_ROW_RE 全拒形态由 stats 的
    snapshot_rows_dropped 显形，防 CV 分母塌缩与真无快照混淆。重建侧无
    净胜球可比，快照 rank 不进比对口径（票 29 同款正则）。
    """
    out: dict[str, int] = {}
    dropped = 0
    for line in rows:
        found = _ROW_RE.match(line.strip())
        if found:
            out[found.group(3)] = int(found.group(4))
        else:
            dropped += 1
    return out, dropped


def parse_score_table(rows: Sequence[str]) -> dict[str, int]:
    """快照行 → {队名: 积分}（坏行跳过计数走 rows_dropped，rank 列不消费）。"""
    return _parse_score_rows(rows)[0]


def cluster_matchdays(matches: Sequence[LeagueMatch]) -> list[int]:
    """
    轮次号聚类（1 起，输入需按 kickoff 升序；matchday_index 口径）。

    断轮两守卫：距上一场 > ROUND_GAP_HOURS（跨轮窗）或主/客已在本轮
    出现（每队每轮一场）。补赛按实际开球落入时近的轮——轮号近似；
    末两轮判读主判读面=队相对口径（prereg-e48 §1.4），本聚类口径仅作
    敏感性臂随报。
    """
    rounds: list[int] = []
    current_teams: set[str] = set()
    prev_kickoff: dt.datetime | None = None
    index = 0
    for match in matches:
        gap_break = (
            prev_kickoff is not None
            and (match.kickoff - prev_kickoff).total_seconds() > ROUND_GAP_HOURS * 3600
        )
        repeat_break = match.home in current_teams or match.away in current_teams
        if not rounds or gap_break or repeat_break:
            index += 1
            current_teams = {match.home, match.away}
        else:
            current_teams.update((match.home, match.away))
        rounds.append(index)
        prev_kickoff = match.kickoff
    return rounds


def _points(home_goals: int, away_goals: int) -> tuple[int, int]:
    if home_goals > away_goals:
        return 3, 0
    if home_goals == away_goals:
        return 1, 1
    return 0, 3


@dataclass(frozen=True)
class _TeamState:
    """重建累计态：主场/客场拆分积分与出场数。"""

    pts_home: int = 0
    pts_away: int = 0
    played: int = 0


def _rank_universe(
    teams: Sequence[str], state: Mapping[str, _TeamState]
) -> dict[str, tuple[int, int]]:
    """
    全体球队名序定长排名：(积分降序, 场次升序, 队名码点升序)。

    返回 {队名: (rank, tie_flag)}——tie_flag=该队 (积分, 场次) 与他队并列
    （名次按定长规则拆开，消费方自判并列语义）。
    """
    keyed = sorted(
        teams,
        key=lambda team: (
            -(state[team].pts_home + state[team].pts_away) if team in state else 0,
            state[team].played if team in state else 0,
            team,
        ),
    )
    pair_counts: dict[tuple[int, int], int] = {}
    for team in teams:
        entry = state.get(team)
        pair = (entry.pts_home + entry.pts_away, entry.played) if entry else (0, 0)
        pair_counts[pair] = pair_counts.get(pair, 0) + 1
    out: dict[str, tuple[int, int]] = {}
    for rank, team in enumerate(keyed, start=1):
        entry = state.get(team)
        pair = (entry.pts_home + entry.pts_away, entry.played) if entry else (0, 0)
        out[team] = (rank, 1 if pair_counts[pair] > 1 else 0)
    return out


def _accumulate_states(
    ordered: Sequence[LeagueMatch],
) -> list[dict[str, _TeamState]]:
    """
    逐场赛前累计态（12h 赛日窗两指针；输入按 (kickoff, sid) 升序）。

    states[i] = 第 i 场开球前 12h 窗外的全部已结算累计——本场与同日
    早场永不自含（票 29 win12h 口径）。
    """
    totals: dict[str, _TeamState] = {}
    states: list[dict[str, _TeamState]] = []
    pointer = 0
    window = dt.timedelta(hours=MATCHDAY_WINDOW_HOURS)
    for match in ordered:
        cutoff = match.kickoff - window
        while pointer < len(ordered) and ordered[pointer].kickoff < cutoff:
            played = ordered[pointer]
            home_pts, away_pts = _points(played.home_goals, played.away_goals)
            home_state = totals.setdefault(played.home, _TeamState())
            away_state = totals.setdefault(played.away, _TeamState())
            totals[played.home] = _TeamState(
                pts_home=home_state.pts_home + home_pts,
                pts_away=home_state.pts_away,
                played=home_state.played + 1,
            )
            totals[played.away] = _TeamState(
                pts_home=away_state.pts_home,
                pts_away=away_state.pts_away + away_pts,
                played=away_state.played + 1,
            )
            pointer += 1
        states.append(dict(totals))
    return states


def _cross_validate_cell(
    ordered: Sequence[LeagueMatch],
    states: Sequence[dict[str, _TeamState]],
    snapshots: Mapping[str, Snapshot],
) -> tuple[int, int, dict[str, str], int, int]:
    """
    一格交叉验证（票 29 条 3）：快照 vs 重建逐队积分比对。

    口径=票 29 agree：快照队不在重建态（未出场）不入分母；主客两拆分
    榜各计一观测。correctness F1 分母防塌缩：解析失败行随
    Snapshot.rows_dropped 累计；快照队不在本格 fixture 全集且带积分
    （非真未出场——队名漂移形态）单独计 snapshot_teams_unmatched，都
    不再静默从分母消失。返回 (hit, tot, {sid: 抓取时刻}, rows_dropped,
    teams_unmatched)。
    """
    universe = {team for match in ordered for team in (match.home, match.away)}
    agree_hit = 0
    agree_tot = 0
    rows_dropped = 0
    teams_unmatched = 0
    snap_observed: dict[str, str] = {}
    for i, match in enumerate(ordered):
        snap = snapshots.get(match.sid)
        if snap is None:
            continue
        snap_observed[match.sid] = snap.observed_at
        rows_dropped += snap.rows_dropped
        state = states[i]
        for table, split in ((snap.home, "home"), (snap.away, "away")):
            for team, pts in table.items():
                entry = state.get(team)
                if entry is None:
                    if team not in universe and pts > 0:
                        teams_unmatched += 1  # 队名漂移：不在任何 fixture 行
                    continue  # 未出场队不入分母（票 29 同口径）
                agree_tot += 1
                actual = entry.pts_home if split == "home" else entry.pts_away
                agree_hit += actual == pts
    return agree_hit, agree_tot, snap_observed, rows_dropped, teams_unmatched


def reconstruct_cell_rows(
    matches: Sequence[LeagueMatch],
    *,
    league: str,
    season: str,
    snapshots: Mapping[str, Snapshot],
    rebuilt_at: str,
) -> tuple[list[StandingRow], CellCV]:
    """
    一格（联赛×赛季）已结算赛 → (赛前积分行, 交叉验证/准入 stats)。

    输入需按 (kickoff, sid) 升序（load_league_matches 保证）。赛前态只
    累计 kickoff < 本场开球−12h 的场次；admitted=无快照观测
    （cv_uncovered）或逐格一致率 ≥0.90；fail 格返回零行（quarantine
    由 rebuild 层记账）。有快照痕迹但 n_obs 塌缩为 0（全拒/全不匹配）
    标 cv_degraded_parse 仍准入（correctness F1）；碎裂度
    cluster_count/cluster_overshoot 随 CellCV 上抛（correctness F2）。
    """
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.sid))
    teams = sorted({t for m in ordered for t in (m.home, m.away)})
    rounds = cluster_matchdays(ordered)
    # 期望轮数=每队场数/2 的整数近似（纯轮次赛每队每轮一场）——簇数超出
    # 即碎裂度（补赛/拆号形态），prereg 冻结时随 stats 写死（F2）
    expected_rounds = max(1, round(2 * len(ordered) / len(teams))) if teams else 1
    states = _accumulate_states(ordered)
    agree_hit, agree_tot, snap_observed, rows_dropped, teams_unmatched = (
        _cross_validate_cell(ordered, states, snapshots)
    )
    agreement = agree_hit / agree_tot if agree_tot else None
    admitted = agreement is None or agreement >= CV_AGREEMENT_MIN
    cv_degraded_parse = agree_tot == 0 and (rows_dropped > 0 or teams_unmatched > 0)
    cv = CellCV(
        league=league,
        season=season,
        n_obs=agree_tot,
        n_hit=agree_hit,
        agreement=agreement,
        admitted=admitted,
        snapshot_rows_dropped=rows_dropped,
        snapshot_teams_unmatched=teams_unmatched,
        cv_degraded_parse=cv_degraded_parse,
        cluster_count=rounds[-1] if rounds else 0,
        cluster_overshoot=(rounds[-1] if rounds else 0) - expected_rounds,
    )
    rows: list[StandingRow] = []
    if not admitted:
        return rows, cv
    for i, match in enumerate(ordered):
        state = states[i]
        ranks = _rank_universe(teams, state)
        for team in (match.home, match.away):
            entry = state.get(team, _TeamState())
            rank, tie_flag = ranks[team]
            rows.append(
                StandingRow(
                    sid=match.sid,
                    league=league,
                    season=season,
                    kickoff=match.kickoff.isoformat(sep=" "),
                    team_id=None,  # rebuild 层同站折回填
                    team_name=team,
                    pts_home_pre=entry.pts_home,
                    pts_away_pre=entry.pts_away,
                    pts_total_pre=entry.pts_home + entry.pts_away,
                    played_pre=entry.played,
                    matchday_index=rounds[i],
                    rank_total_pre=rank,
                    tie_flag=tie_flag,
                    snapshot_observed_at=snap_observed.get(match.sid),
                    rebuilt_at=rebuilt_at,
                )
            )
    return rows, cv


def load_league_matches(duck_con: DuckCon | None) -> list[LeagueMatch]:
    """
    fixture_universe → 准入面已结算联赛行（(league, season, kickoff, sid) 升序）。

    duck 桥缺席返回 []（degraded 由调用方处置）；视图缺席抛 duckdb.Error
    （fail-loud：先跑 srct-silver 建 corpus.duckdb）。
    """
    if duck_con is None:
        return []
    placeholders = ", ".join("?" for _ in ADMITTED_LEAGUES)
    rows = duck_con.execute(
        f"""
        SELECT sid, league, season, kickoff, home, away, home_goals, away_goals
        FROM fixture_universe
        WHERE stage = 'league'
          AND season >= ?
          AND league IN ({placeholders})
          AND home_goals IS NOT NULL
          AND away_goals IS NOT NULL
        ORDER BY league, season, kickoff, sid
        """,  # noqa: S608
        (SEASON_FROM, *ADMITTED_LEAGUES),
    ).fetchall()
    out: list[LeagueMatch] = []
    for sid, league, season, kickoff, home, away, hg, ag in rows:
        if not isinstance(kickoff, dt.datetime):
            continue
        moment = kickoff
        if moment.tzinfo is not None:
            # 防御形态漂移（TIMESTAMPTZ 视图升级）：折回站点墙钟北京 naive
            moment = moment.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(
                tzinfo=None
            )
        out.append(
            LeagueMatch(
                sid=str(sid),
                league=str(league),
                season=str(season),
                kickoff=moment,
                home=str(home),
                away=str(away),
                home_goals=int(hg),
                away_goals=int(ag),
            )
        )
    return out


def _now_beijing_naive(now: str) -> dt.datetime:
    """rebuilt_at ISO → 北京 naive（与 kickoff 同墙钟口径；坏串 fail-loud）。"""
    parsed = dt.datetime.fromisoformat(now)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)


def _season_ended(season: str, now: dt.datetime) -> bool:
    """季标签 YYYY-YY → 是否确定完季（头年+1 年 SEASON_ENDED_MONTH 月 1 日界）。"""
    head = season.split("-", 1)[0]
    if not head.isdigit():
        return True  # 非常规标签按完季处理（保守入场次守卫）
    return dt.datetime(int(head) + 1, SEASON_ENDED_MONTH, 1) <= now


def cell_completeness_reason(
    matches: Sequence[LeagueMatch], *, now: dt.datetime | None
) -> str | None:
    """
    逐格完整性守卫（correctness F2，票 11 E-70）——命中返回拒入理由，None=过。

    两判据（任一命中该格拒入、行不入表、stats 单列）：①季始窗——格首行
    kickoff 月 ∉ SEASON_START_MONTHS=格头缺（corpus 2015-16 半季格实态：
    10 联赛全部 2016-01 起；半季格 pts_pre=「1 月起零起点累计」非真实
    季内累计）；②场次下界——已完结季（在途季豁免，尾部进行中非缺口）
    格内场次 < CELL_MIN_MATCH_SHARE×min(自身双循环下界, 联赛期望帽)。
    now=None 只判①。
    """
    if not matches:
        return None
    first = min(m.kickoff for m in matches)
    if first.month not in SEASON_START_MONTHS:
        return f"season_head_gap:first_kickoff={first:%Y-%m-%d}"
    if now is not None and _season_ended(matches[0].season, now):
        teams = {team for m in matches for team in (m.home, m.away)}
        own_rr = len(teams) * (len(teams) - 1)
        expected = min(own_rr, LEAGUE_EXPECTED_MATCHES.get(matches[0].league, own_rr))
        lower = CELL_MIN_MATCH_SHARE * expected
        if len(matches) < lower:
            return f"match_count_short:{len(matches)}<{lower:.0f}"
    return None


def _parse_fetched_at(raw: str, lineno: int) -> dt.datetime:
    """
    解析 bronze fetched_at → datetime（correctness F4：选行前先解析再比较）。

    坏串 fail-loud ValueError 带 bronze 行号——时间审计键不容静默串比。
    naive 串按 UTC 折（morning_check._age_hours 同约定，防混排比较崩）。
    """
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"bronze fetched_at 坏串 {raw!r}（第 {lineno} 行）") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed


def load_standings_snapshots(store: CorpusStore) -> dict[str, Snapshot]:
    """
    Bronze match_analysis 流式遍 → {sid: 最新捕获快照}（票 29 §B 口径）。

    latest_bronze_rows 全物化对 analysis 语料（~10 万行）过重——本装载只
    留每 sid（当前 parser_version、fetched_at 后行胜出）的抓取时刻与
    两 standings 数组；表解析在选中后一次完成。fetched_at 胜出判定=
    解析成 datetime 后比较（Z 后缀与 +08:00 偏移混排时原串字典序会选错
    行，correctness F4）；解析失败行计数随 Snapshot.rows_dropped 上抛
    （CV 分母塌缩可见，correctness F1）。
    """
    version = srct.BRONZE_VERSIONS[srct.ANALYSIS_DATASET]
    latest: dict[str, tuple[str, dt.datetime, list[str], list[str]]] = {}
    for lineno, line in enumerate(
        store.iter_bronze_lines(srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET), start=1
    ):
        row = cast("dict[str, object]", json.loads(line))
        if row.get("parser_version") != version:
            continue
        sid = row.get("sid")
        fetched_at = row.get("fetched_at")
        if sid is None or not isinstance(fetched_at, str):
            continue
        fetched_dt = _parse_fetched_at(fetched_at, lineno)
        current = latest.get(str(sid))
        if current is not None and current[1] > fetched_dt:
            continue
        payload = cast("dict[str, object] | None", row.get("payload"))
        arrays = cast(
            "dict[str, object] | None",
            payload.get("arrays") if payload is not None else None,
        )
        if arrays is None:
            continue
        home_rows = cast("list[object] | None", arrays.get("homeScoreStr"))
        away_rows = cast("list[object] | None", arrays.get("guestScoreStr"))
        latest[str(sid)] = (
            fetched_at,
            fetched_dt,
            [str(r) for r in home_rows] if home_rows is not None else [],
            [str(r) for r in away_rows] if away_rows is not None else [],
        )
    out: dict[str, Snapshot] = {}
    for sid, (fetched_at, _fetched_dt, home_rows, away_rows) in latest.items():
        home, home_dropped = _parse_score_rows(home_rows)
        away, away_dropped = _parse_score_rows(away_rows)
        out[sid] = Snapshot(
            observed_at=fetched_at,
            home=home,
            away=away,
            rows_dropped=home_dropped + away_dropped,
        )
    return out


def _resolve_team_ids(
    conn: sqlite3.Connection, rows: list[StandingRow]
) -> tuple[int, int]:
    """
    team_id 同站折回填（GB 队籍面覆盖域内；域外 NULL 诚实缺）。

    返回 (resolved, missing)。门=联赛标签在 GB_LEAGUE_KEYS 覆盖集（票 09
    语料面）——非 GB 联赛名空间不入折，防跨联赛同名假命中。
    """
    covered_leagues = {label for label, _key in srct_tenure.GB_LEAGUE_KEYS}
    index: SrctClubIndex | None = None
    resolved = 0
    missing = 0
    for row in rows:
        if row["league"] not in covered_leagues:
            missing += 1
            continue
        if index is None:
            index = srct_club_index(conn)
        head, tail = row["season"].split("-", 1)
        season_code = f"{head}-{head[:2]}{tail}"
        hit = index.resolve(season_code, row["team_name"])
        if hit is None:
            missing += 1
            continue
        row["team_id"] = hit[0]
        resolved += 1
    return resolved, missing


def rebuild_prematch_standings(
    conn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    *,
    now: str | None = None,
) -> dict[str, object]:
    """
    全量重建 prematch_standings（幂等：DELETE+INSERT 一事务；空语料零行）。

    只读语料与 duck 桥、只写运行面表与 face_derive_state。duck 桥缺席
    （degraded）零动作不清旧面；逐格完整性守卫命中的格拒入+stats 单列
    （correctness F2：季始窗/完结季场次下界）；逐格一致率 <0.90 的格
    quarantine（行不入表，stats 可查）；快照拒行/队名漂移独立计数、
    n_obs 塌缩格单列 cv_degraded_parse（correctness F1）；每格碎裂度入
    cells_cluster（F2）。
    """
    if duck_con is None:
        return {
            "standings_version": STANDINGS_VERSION,
            "rows": 0,
            "degraded": mapping.BRIDGE_UNAVAILABLE,
        }
    rebuilt_at = now or utc_now_iso()
    now_dt = _now_beijing_naive(rebuilt_at)
    matches = load_league_matches(duck_con)
    snapshots = load_standings_snapshots(store)
    # 逐联赛水位要在清旧面之前取「重算前」一侧（票 04）
    expected = load_expected_matches(duck_con)
    previous_state = derive_state(conn)
    before_sids = table_sids(conn)
    by_cell: dict[tuple[str, str], list[LeagueMatch]] = {}
    for match in matches:
        by_cell.setdefault((match.league, match.season), []).append(match)
    all_rows: list[StandingRow] = []
    cells_admitted = 0
    cells_cv_uncovered = 0
    quarantined: list[dict[str, object]] = []
    incomplete_rejected: list[dict[str, object]] = []
    degraded_parse_cells: list[dict[str, object]] = []
    cells_cluster: list[dict[str, object]] = []
    cv_hit = 0
    cv_tot = 0
    snap_rows_dropped = 0
    snap_teams_unmatched = 0
    for (league, season), cell_matches in sorted(by_cell.items()):
        reason = cell_completeness_reason(cell_matches, now=now_dt)
        if reason is not None:
            incomplete_rejected.append(
                {
                    "league": league,
                    "season": season,
                    "matches": len(cell_matches),
                    "reason": reason,
                }
            )
            continue
        rows, cell_cv = reconstruct_cell_rows(
            cell_matches,
            league=league,
            season=season,
            snapshots=snapshots,
            rebuilt_at=rebuilt_at,
        )
        cv_hit += cell_cv["n_hit"]
        cv_tot += cell_cv["n_obs"]
        snap_rows_dropped += cell_cv["snapshot_rows_dropped"]
        snap_teams_unmatched += cell_cv["snapshot_teams_unmatched"]
        cells_cluster.append(
            {
                "league": league,
                "season": season,
                "matches": len(cell_matches),
                "cluster_count": cell_cv["cluster_count"],
                "cluster_overshoot": cell_cv["cluster_overshoot"],
            }
        )
        if cell_cv["admitted"]:
            cells_admitted += 1
            if cell_cv["cv_degraded_parse"]:
                # 有快照但分母塌缩为 0：单列不冒充 cv_uncovered（F1）
                degraded_parse_cells.append(
                    {
                        "league": league,
                        "season": season,
                        "n_obs": cell_cv["n_obs"],
                        "snapshot_rows_dropped": cell_cv["snapshot_rows_dropped"],
                        "snapshot_teams_unmatched": cell_cv["snapshot_teams_unmatched"],
                    }
                )
            elif cell_cv["agreement"] is None:
                cells_cv_uncovered += 1
            all_rows.extend(rows)
        else:
            quarantined.append(
                {
                    "league": league,
                    "season": season,
                    "agreement": cell_cv["agreement"],
                    "n_obs": cell_cv["n_obs"],
                }
            )
    resolved, missing = _resolve_team_ids(conn, all_rows)
    stats: dict[str, object] = {
        "standings_version": STANDINGS_VERSION,
        "rows": len(all_rows),
        "cells": len(by_cell),
        "cells_admitted": cells_admitted,
        "cells_cv_uncovered": cells_cv_uncovered,
        "cells_quarantined": len(quarantined),
        "quarantined": quarantined,
        "cells_incomplete_rejected": len(incomplete_rejected),
        "incomplete_rejected": incomplete_rejected,
        "snapshot_rows_dropped": snap_rows_dropped,
        "snapshot_teams_unmatched": snap_teams_unmatched,
        "cells_cv_degraded_parse": len(degraded_parse_cells),
        "cv_degraded_parse_cells": degraded_parse_cells,
        "cells_cluster": cells_cluster,
        "cv_observations": cv_tot,
        "cv_hits": cv_hit,
        "cv_agreement_global": (cv_hit / cv_tot) if cv_tot else None,
        "team_id_resolved": resolved,
        "team_id_missing": missing,
        "admitted_leagues": list(ADMITTED_LEAGUES),
        "season_from": SEASON_FROM,
        "rebuilt_at": rebuilt_at,
        "universe_digest": universe_digest(store),
    }
    stats["watermark"] = {
        "before": standings_watermark(expected, before_sids, previous_state),
        "after": standings_watermark(
            expected,
            (str(row["sid"]) for row in all_rows),
            {"incomplete_rejected": incomplete_rejected, "quarantined": quarantined},
        ),
    }
    with atomic(conn):
        conn.execute("DELETE FROM prematch_standings")
        conn.executemany(
            """
            INSERT INTO prematch_standings (
                sid, league, season, kickoff, team_id, team_name,
                pts_home_pre, pts_away_pre, pts_total_pre, played_pre,
                matchday_index, rank_total_pre, tie_flag,
                snapshot_observed_at, rebuilt_at)
            VALUES (
                :sid, :league, :season, :kickoff, :team_id, :team_name,
                :pts_home_pre, :pts_away_pre, :pts_total_pre, :played_pre,
                :matchday_index, :rank_total_pre, :tie_flag,
                :snapshot_observed_at, :rebuilt_at)
            """,
            all_rows,
        )
        conn.execute(
            """
            INSERT INTO face_derive_state (face, rebuilt_at, stats)
            VALUES (?, ?, ?)
            ON CONFLICT(face) DO UPDATE SET
                rebuilt_at = excluded.rebuilt_at, stats = excluded.stats
            """,
            (FACE_NAME, rebuilt_at, json.dumps(stats, ensure_ascii=False)),
        )
    return stats


def universe_digest(store: CorpusStore) -> str:
    """积分榜输入（完赛语料）的内容摘要——与 gold._INPUT_DATASETS 同一把尺子。"""
    return dataset_digest(
        store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    )


def standings_stale_reason(store: CorpusStore, conn: sqlite3.Connection) -> str | None:
    """
    赛前积分榜是否落后于它的输入（完赛语料）——落后/缺席须先重建再发布。

    口径同自算 Elo：按构建时记下的完赛语料摘要比对；输入面缺席 → None。
    """
    universe_root = store.silver_path(srct.SRCT_PROVIDER, srct_silver.FIXTURE_DATASET)
    if not any(universe_root.glob("**/data.parquet")):
        return None
    state = derive_state(conn)
    if state is None:
        return "standings_missing"
    recorded = str(state.get("universe_digest") or "")
    if not recorded:
        return "standings_universe_digest_unknown"
    current = universe_digest(store)
    return None if recorded == current else f"standings_stale:{recorded}!={current}"


def derive_state(conn: sqlite3.Connection) -> dict[str, object] | None:
    """最近一次派生现态（face_derive_state 属主读口；从未派生=None）。"""
    row = conn.execute(
        "SELECT stats FROM face_derive_state WHERE face = ?", (FACE_NAME,)
    ).fetchone()
    if row is None:
        return None
    parsed: dict[str, object] = json.loads(str(row["stats"]))
    return parsed


# —— 逐联赛积分榜水位（quant-data-repair 票 04：核对完场与 10 联赛积分榜水位） ——

#: 仍缺的原因（顺序即报告展示序）
REASON_NOT_ADMITTED = "league_not_admitted"  # 联赛不在首版准入面
REASON_BEFORE_FLOOR = "season_before_floor"  # 赛季早于 SEASON_FROM（半季格）
REASON_INCOMPLETE = "cell_incomplete"  # 逐格完整性守卫拒入
REASON_QUARANTINED = "cell_quarantined_cv"  # 与分析页快照一致率不足
REASON_UNEXPLAINED = "unexplained"  # 格已准入却无行：不该出现，单列待查
WATERMARK_REASONS: tuple[str, ...] = (
    REASON_NOT_ADMITTED,
    REASON_BEFORE_FLOOR,
    REASON_INCOMPLETE,
    REASON_QUARANTINED,
    REASON_UNEXPLAINED,
)


def load_expected_matches(duck_con: DuckCon) -> list[tuple[str, str, str]]:
    """应有积分榜的比赛：15 项赛事、联赛阶段、已结算 → (sid, 联赛, 赛季)。"""
    placeholders = ", ".join("?" for _ in CORPUS_SCOPE_LEAGUES)
    rows = duck_con.execute(
        f"""
        SELECT sid, league, season FROM fixture_universe
        WHERE stage = 'league'
          AND home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND league IN ({placeholders})
        ORDER BY league, season, sid
        """,  # noqa: S608
        CORPUS_SCOPE_LEAGUES,
    ).fetchall()
    return [(str(sid), str(league), str(season)) for sid, league, season in rows]


def table_sids(conn: sqlite3.Connection) -> set[str]:
    """此刻 prematch_standings 里有行的 sid 集。"""
    return {
        str(row[0])
        for row in conn.execute("SELECT DISTINCT sid FROM prematch_standings")
    }


def _cell_verdicts(state: Mapping[str, object] | None) -> dict[tuple[str, str], str]:
    """那次派生逐格的拒入原因 → (联赛, 赛季) → 原因码（完整性守卫细分随 detail）。"""
    out: dict[tuple[str, str], str] = {}
    for key, verdict in (
        ("incomplete_rejected", REASON_INCOMPLETE),
        ("quarantined", REASON_QUARANTINED),
    ):
        cells = cast("list[Mapping[str, object]] | None", (state or {}).get(key))
        for cell in cells or []:
            out[(str(cell["league"]), str(cell["season"]))] = verdict
    return out


def missing_reason(
    league: str, season: str, verdicts: Mapping[tuple[str, str], str]
) -> str:
    """一场应有没有的比赛缺积分榜的原因码。"""
    if league not in ADMITTED_LEAGUES:
        return REASON_NOT_ADMITTED
    if season < SEASON_FROM:
        return REASON_BEFORE_FLOOR
    return verdicts.get((league, season), REASON_UNEXPLAINED)


def standings_watermark(
    expected: Sequence[tuple[str, str, str]],
    have: Iterable[str],
    state: Mapping[str, object] | None,
) -> dict[str, object]:
    """
    逐联赛积分榜水位（纯计算）：每联赛 应有 / 现有 / 仍缺 与逐原因计数。

    ``expected``=:func:`load_expected_matches`；``have``=那一刻表里的 sid；
    ``state``=对应那次派生的 stats（逐格拒入原因；None=无从归属，仍缺只计数）。
    同一份函数盘「重算前」「重算后」两侧，差即本轮补齐/新缺。
    """
    have_set = set(have)
    verdicts = _cell_verdicts(state)
    per: dict[str, dict[str, object]] = {}
    for sid, league, season in expected:
        cell = per.setdefault(
            league, {"expected": 0, "have": 0, "missing": 0, "reasons": Counter[str]()}
        )
        cell["expected"] = int(cast("int", cell["expected"])) + 1
        if sid in have_set:
            cell["have"] = int(cast("int", cell["have"])) + 1
            continue
        cell["missing"] = int(cast("int", cell["missing"])) + 1
        cast("Counter[str]", cell["reasons"])[
            missing_reason(league, season, verdicts)
        ] += 1
    by_league: dict[str, dict[str, object]] = {}
    total: Counter[str] = Counter[str]()
    for league in sorted(per):
        cell = per[league]
        reasons = cast("Counter[str]", cell.pop("reasons"))
        by_league[league] = {
            **cell,
            "reasons": {
                name: reasons[name] for name in WATERMARK_REASONS if reasons[name]
            },
        }
        for name in ("expected", "have", "missing"):
            total[name] += int(cast("int", cell[name]))
    return {
        "total": dict(total),
        "by_league": by_league,
        "reason_labels": {
            REASON_NOT_ADMITTED: "联赛不在首版准入面（10 联赛）",
            REASON_BEFORE_FLOOR: "赛季早于准入下界 2016-17（半季格）",
            REASON_INCOMPLETE: "逐格完整性守卫拒入（季始窗/完结季场次下界）",
            REASON_QUARANTINED: "与分析页快照一致率不足 0.90，隔离",
            REASON_UNEXPLAINED: "格已准入却无行（不该出现，待查）",
        },
    }
