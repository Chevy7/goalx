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
  stats 可查。无快照格（cv_uncovered）仍准入——特征值主从=重建本身。
- 快照 observed_at 随行 snapshot_observed_at 列仅作 audit trail。

**首版准入面**：联赛 stage=league、2023-24 起三完整季+滚动季、票 29 点名
联赛集（英超/西甲/德甲/意甲/法甲/英冠/苏超/土超/荷甲/葡超——设计稿文面
计数「9 联赛」系源报告对点名集合的计数笔误，按点名集执行；挪超按日历年
重键、比甲聚合口径诊断各挂前置小项，首版不入）。杯赛小组面零数据（票 29
§覆盖面）不建面。

**轮次号 matchday_index**：kickoff 聚类——隔 96h 或同轮队重复即断轮
  （补赛晚踢按实际开球落轮，轮号近似；末两轮判读消费面按此口径）。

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
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypedDict, cast

import duckdb

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_tenure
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
SEASON_FROM = "2023-24"
#: 逐格 cross-validation 一致率门（票 29 条 3）
CV_AGREEMENT_MIN = 0.90
#: 赛日窗（票 29 §C 定峰 12h：剔除开球前 12h 内已赛场次）
MATCHDAY_WINDOW_HOURS = 12
#: 轮次聚类断轮阈（小时）：周五晚→周一晚一轮 ~73h；周末→次周末 >120h
ROUND_GAP_HOURS = 96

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


def parse_score_table(rows: Sequence[str]) -> dict[str, int]:
    """
    快照行 → {队名: 积分}（票 29 同款正则；坏行跳过，rank 列不消费）。

    重建侧无净胜球可比，快照 rank 不进比对口径。
    """
    out: dict[str, int] = {}
    for line in rows:
        found = _ROW_RE.match(line.strip())
        if found:
            out[found.group(3)] = int(found.group(4))
    return out


def cluster_matchdays(matches: Sequence[LeagueMatch]) -> list[int]:
    """
    轮次号聚类（1 起，输入需按 kickoff 升序；matchday_index 口径）。

    断轮两守卫：距上一场 > ROUND_GAP_HOURS（跨轮窗）或主/客已在本轮
    出现（每队每轮一场）。补赛按实际开球落入时近的轮——轮号近似，
    消费面（末两轮判读）接受此口径。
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
) -> tuple[int, int, dict[str, str]]:
    """
    一格交叉验证（票 29 条 3）：快照 vs 重建逐队积分比对。

    口径=票 29 agree：快照队不在重建态（未出场）不入分母；主客两拆分
    榜各计一观测。返回 (hit, tot, {sid: 快照抓取时刻})。
    """
    agree_hit = 0
    agree_tot = 0
    snap_observed: dict[str, str] = {}
    for i, match in enumerate(ordered):
        snap = snapshots.get(match.sid)
        if snap is None:
            continue
        snap_observed[match.sid] = snap.observed_at
        state = states[i]
        for table, split in ((snap.home, "home"), (snap.away, "away")):
            for team, pts in table.items():
                entry = state.get(team)
                if entry is None:
                    continue  # 未出场队不入分母（票 29 同口径）
                agree_tot += 1
                actual = entry.pts_home if split == "home" else entry.pts_away
                agree_hit += actual == pts
    return agree_hit, agree_tot, snap_observed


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
    由 rebuild 层记账）。
    """
    ordered = sorted(matches, key=lambda m: (m.kickoff, m.sid))
    teams = sorted({t for m in ordered for t in (m.home, m.away)})
    rounds = cluster_matchdays(ordered)
    states = _accumulate_states(ordered)
    agree_hit, agree_tot, snap_observed = _cross_validate_cell(
        ordered, states, snapshots
    )
    agreement = agree_hit / agree_tot if agree_tot else None
    admitted = agreement is None or agreement >= CV_AGREEMENT_MIN
    cv = CellCV(
        league=league,
        season=season,
        n_obs=agree_tot,
        n_hit=agree_hit,
        agreement=agreement,
        admitted=admitted,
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


def load_standings_snapshots(store: CorpusStore) -> dict[str, Snapshot]:
    """
    Bronze match_analysis 流式遍 → {sid: 最新捕获快照}（票 29 §B 口径）。

    latest_bronze_rows 全物化对 analysis 语料（~10 万行）过重——本装载只
    留每 sid（当前 parser_version、fetched_at 后行胜出）的抓取时刻与
    两 standings 数组；表解析在选中后一次完成。
    """
    version = srct.BRONZE_VERSIONS[srct.ANALYSIS_DATASET]
    latest: dict[str, tuple[str, list[str], list[str]]] = {}
    for line in store.iter_bronze_lines(srct.SRCT_PROVIDER, srct.ANALYSIS_DATASET):
        row = cast("dict[str, object]", json.loads(line))
        if row.get("parser_version") != version:
            continue
        sid = row.get("sid")
        fetched_at = row.get("fetched_at")
        if sid is None or not isinstance(fetched_at, str):
            continue
        current = latest.get(str(sid))
        if current is not None and current[0] > fetched_at:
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
            [str(r) for r in home_rows] if home_rows is not None else [],
            [str(r) for r in away_rows] if away_rows is not None else [],
        )
    return {
        sid: Snapshot(
            observed_at=fetched_at,
            home=parse_score_table(home_rows),
            away=parse_score_table(away_rows),
        )
        for sid, (fetched_at, home_rows, away_rows) in latest.items()
    }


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
    （degraded）零动作不清旧面；逐格一致率 <0.90 的格 quarantine（行不
    入表，stats 可查）。
    """
    if duck_con is None:
        return {
            "standings_version": STANDINGS_VERSION,
            "rows": 0,
            "degraded": "duck_con unavailable",
        }
    rebuilt_at = now or utc_now_iso()
    matches = load_league_matches(duck_con)
    snapshots = load_standings_snapshots(store)
    by_cell: dict[tuple[str, str], list[LeagueMatch]] = {}
    for match in matches:
        by_cell.setdefault((match.league, match.season), []).append(match)
    all_rows: list[StandingRow] = []
    cells_admitted = 0
    cells_cv_uncovered = 0
    quarantined: list[dict[str, object]] = []
    cv_hit = 0
    cv_tot = 0
    for (league, season), cell_matches in sorted(by_cell.items()):
        rows, cell_cv = reconstruct_cell_rows(
            cell_matches,
            league=league,
            season=season,
            snapshots=snapshots,
            rebuilt_at=rebuilt_at,
        )
        cv_hit += cell_cv["n_hit"]
        cv_tot += cell_cv["n_obs"]
        if cell_cv["admitted"]:
            cells_admitted += 1
            if cell_cv["agreement"] is None:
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
        "cv_observations": cv_tot,
        "cv_hits": cv_hit,
        "cv_agreement_global": (cv_hit / cv_tot) if cv_tot else None,
        "team_id_resolved": resolved,
        "team_id_missing": missing,
        "admitted_leagues": list(ADMITTED_LEAGUES),
        "season_from": SEASON_FROM,
        "rebuilt_at": rebuilt_at,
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
