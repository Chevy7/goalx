#!/usr/bin/env python3
"""票 03 教练特征面装配+派生+覆盖账（Seam 3 研究脚本，不进生产测试）。

数据面（全只读，零网络零写库）：
- corpus duckdb（~/goalx-data/duckdb/corpus.duckdb）：gold match_features
  英超+英冠已赛行（universe；票面裁定=主切片英超、次切片英冠）；
- bronze JC SP 史（~/goalx-data/bronze/jc/sp_history.ndjson.gz）：had SP
  末笔 → q 锚（E-40 同源口径；配对+PIT 前置滤复用 build_face 仪器）；
- 运行面快照 sqlite（--face，缺省 /tmp/coach-face-snapshot.db——只读约定
  先 cp 主库，见票面）：tm_coach_tenures（教练面主源）+ srct_coach_tenures
  （带战绩敏感性臂备源）+ srct_club_seasons（身份折叠）。

身份链（六轴/srct_identity 家法复用）：
- fixture（季, 中文名）→ srct team_id：``srct_identity.srct_club_index``
  同站折（(中) 标记剥除+受控别名，同键撞两队弃键）；
- srct team_id ↔ club_tm_id：``srct_tenure_reconcile.lexical_club_bridge``
  词法路（TM 俱乐部英文名→NameIndex 折 srct 英文名；撞名弃双侧）。

口径钉死（脚本头+预注册 prereg-coach.md §2 双写）：
- **日钟面**：教练面一律用 kickoff 的 **UTC 日**（英国当地日≈UTC 日；
  corpus kickoff 为北京墙钟——BJ 00:00-07:59 的跨日边缘场记前一日 UTC，
  与 fd hist match_date 先例同语义）。
- **换帅「公告日」= tenure date_from**（TM staff 页口径）；既有
  coach_change_events 的 B 段首战日是另一口径——本面不依赖该表。
- **指派（①②）**：as-of 开球日，date_from ≤ kickoff 日（含同日公告=
  家规先例 six_axes ``_side_features``/``assign_manager_day``）；同教练
  相邻区间（caretaker→manager 接续）**不合并不拼接**——按 TM 原生区间
  逐段算，现任段 date_to 空=至 kickoff。
- **新帅窗（②）**：新帅标记=该队自现任段 date_from 起在 corpus
  英超+英冠域已赛 **< 3 场**（SAMPLE_WINDOW=3 先例，coach_change_samples
  同源语义）；同日批次互不可见（过去场须 day 严格早于 kickoff 日——
  E-40 构造性 PIT）。上任日距 kickoff 天数连续值由 ① 特征承载（①②
  共享同一连续量，② 只加非线性指示，不重复进入）。注：corpus 域=
  英超+英冠，球队降级至更低级别期间的场次不在计数面（覆盖边界，§4）。
- **履历带（③，TM 面）**：指派教练 coach_tm_id 键全生涯（TM 宇宙=现役
  11 联赛 204 俱乐部，域外履历截断如实入账）；既往段=date_from 严格早于
  kickoff 日的 tenure 段（排除现任段）；既往任期段数/累计任职天数
  （段长=(date_to|kickoff 日)−date_from，截 kickoff）/既往俱乐部数。
- **srct 战绩敏感性臂**：coach_key 键已了结段（date_to 严格早于 kickoff
  日）的 Σ胜/Σ赛场 career 胜率带；覆盖小（GB 109 教练）——规格注册，
  覆盖不足按 E-40 ③b 先例「规格注册不判读」。
- **特征进入形式**=主队−客队差（E-40 同款）；缺失（教练面无覆盖）→
  置零退回上一步+覆盖账单列，不插补。
- **PIT 断言**：装配前置滤 date_from > kickoff 日的段（coach_pit_dropped
  计数）+履历带严格 <；构造性同日批次互不可见（E-40 先例）。

产物：
- reports/03-coach-face.coverage.json（机器账：universe/JC 锚配对/教练
  面审计/逐切片×逐窗{搜索/验证/确认} n/anchored/coach_covered/features
  .{derivable,zero_fallback,blank}/entry_threshold_200 逐窗核锚+教练覆盖
  ——E-40 教训逐窗核）；
- stdout 摘要表（人读报告素材，钉进 reports/03-coach-face.md）。

--stage selftest=小 fixture 断言（PIT 滤/任期天数/新帅窗/履历带/srct 臂
各钉一例，独立手算期望值）；--stage build=全量装配+覆盖账。
"""

from __future__ import annotations

import argparse
import gzip
import html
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

from build_face import (  # noqa: E402
    FixtureLite,
    WINDOW_BY_SEASON,
    bj_ms,
    load_fixtures,
    load_jc_bronze,
    pair_jc_anchors,
)
from goalx_backend.data.coach_changes import Tenure, assign_manager_day  # noqa: E402
from goalx_backend.data.srct_identity import srct_club_index, srct_season_of  # noqa: E402
from goalx_backend.data.srct_tenure_reconcile import lexical_club_bridge  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
CORPUS_DEFAULT = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
BRONZE_JC_DEFAULT = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
FACE_DEFAULT = "/tmp/coach-face-snapshot.db"
REPORTS_DIR = HERE.parents[1] / "reports"

GB_LEAGUES = ("英超", "英冠")  # 票面裁定：主切片英超、次切片英冠（苏超不进面）
SLICES: dict[str, tuple[str, ...]] = {
    "E0英超": ("英超",),
    "E1英冠": ("英冠",),
}
#: 新帅窗场数门（coach_change_samples.SAMPLE_WINDOW=3 先例：新帅段头 1-3 场）
NEWCOACH_MATCH_WINDOW = 3
#: 预注册消融序的特征清单（①任期→②新帅窗→③履历带；差形式主−客）
FEATURES_1 = ("tenure_days_diff",)
FEATURES_2 = ("newcoach_le3m_diff",)
FEATURES_3 = ("prior_segments_diff", "prior_days_diff", "prior_clubs_diff")
FEATURES_SRCT_ARM = ("srct_career_wr_diff",)
ALL_WINDOWS = ("搜索", "验证", "确认", "热身2015-16", "未入窗2026-27")


# —— 数据记录 ——


@dataclass(frozen=True)
class TmSeg:
    """一条 TM 任期段（tm_coach_tenures 行；coach_name 已 HTML 反转义）。"""

    row_id: int
    club_tm_id: int
    club_name: str
    role: str  # manager | caretaker
    coach_tm_id: int
    coach_name: str
    date_from: str
    date_to: str | None  # None = 现任（开区间）


@dataclass(frozen=True)
class SrctSeg:
    """一条 srct 任期段（幽灵教练守卫折叠后；coach_key 键）。"""

    team_id: int
    coach_key: str
    date_from: str
    date_to: str | None
    games: int
    wins: int


@dataclass(frozen=True)
class SideFace:
    """一侧的教练面特征（None=教练面无覆盖→置零退回+覆盖账单列）。"""

    assigned: bool = False
    coach_name: str | None = None
    role: str | None = None
    is_caretaker: bool = False
    tenure_days: int | None = None  # ①
    matches_under_new: int | None = None  # ② 计数面
    newcoach_le3m: int | None = None  # ② 指示
    prior_segments: int | None = None  # ③
    prior_days: int | None = None
    prior_clubs: int | None = None
    srct_covered: bool = False  # 敏感性臂
    srct_career_wr: float | None = None
    srct_career_games: int | None = None


@dataclass(frozen=True)
class CoachRow:
    """一场的教练面行（特征=主−客差；z 缺失→None=贡献置零）。"""

    sid: str
    league: str
    season: str
    kickoff_ms: int
    anchored: bool
    z: dict[str, float | None]
    srct_z: dict[str, float | None]


# —— 纯函数特征派生（selftest 钉口径）——


def utc_day(kickoff_ms: int) -> str:
    """kickoff epoch ms → UTC 日（教练面日钟面；口径见模块头）。"""
    return datetime.fromtimestamp(kickoff_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def days_between(later: str, earlier: str) -> int:
    """日差（later−earlier，ISO 日期串）。"""
    from datetime import date

    return (date.fromisoformat(later) - date.fromisoformat(earlier)).days


def incumbent_segment(
    segs: list[TmSeg], day: str
) -> tuple[TmSeg | None, int]:
    """
    as-of 开球日指派（PIT 前置滤内嵌）：date_from > day 的段先弃并计数。

    返回 (现任段|None, 前置滤弃段数)。现任段=覆盖当日（date_from ≤ day
    ≤ date_to|开）的段里 date_from 最晚者（assign_manager_day 语义；
    并列取 (date_from, coach_name) 序后者——同函数族先例）。
    """
    visible = [s for s in segs if s.date_from <= day]
    dropped = len(segs) - len(visible)
    best: TmSeg | None = None
    for s in visible:
        if s.date_to is not None and s.date_to < day:
            continue  # 已了结（当日不覆盖）
        # 并列取 (date_from, coach_name) 序后者——assign_manager_day 反向
        # 首见（升序列的末行）同语义
        if best is None or (s.date_from, s.coach_name) >= (best.date_from, best.coach_name):
            best = s
    return best, dropped


def matches_under_incumbent(
    stream_days: list[str], seg_from: str, kickoff_day: str
) -> int:
    """
    现任段下已赛场数（corpus 域计数面）。

    计 [seg_from, kickoff_day) 内该队已赛日数——同日批次互不可见
    （kickoff 当日场不入）；seg_from 当日场=新帅场（as-of 日指派含同日）。
    """
    lo = bisect_left(stream_days, seg_from)
    hi = bisect_left(stream_days, kickoff_day)
    return hi - lo


def career_band(
    coach_segs: list[TmSeg], day: str, current: TmSeg
) -> tuple[int, int, int]:
    """
    履历带（③，TM 面）：既往段数/累计天数/既往俱乐部数。

    既往段=date_from 严格早于 day 的段（排除现任段自身）；段长=
    (date_to|day)−date_from，上截 day（跨日开区间段的域内截断）。
    """
    prior = [s for s in coach_segs if s.date_from < day and s.row_id != current.row_id]
    days_total = 0
    for s in prior:
        end = s.date_to if s.date_to is not None else day
        days_total += max(0, days_between(min(end, day), s.date_from))
    return len(prior), days_total, len({s.club_tm_id for s in prior})


def srct_incumbent(tenures: list[Tenure], day: str) -> tuple[str | None, str | None]:
    """srct 臂指派（assign_manager_day 原函数复用）：(coach_key, role)；
    无覆盖（空窗）→ (None, None)。"""
    assigned = assign_manager_day(tenures, day)
    return assigned if assigned is not None else (None, None)


def srct_career_wr(
    coach_segs: list[SrctSeg], day: str, current_from: str | None
) -> tuple[float | None, int]:
    """
    srct 战绩臂：已了结既往段的 Σ胜/Σ场（入参=现任 coach_key 的段列）。

    已了结=date_to 非空且严格早于 day（终局计数在世可知）；排除现任段
    （date_from 同日匹配置换）。Σ场=0 → (None, 0)（无履历=置零退回，
    覆盖账单列）。
    """
    games = 0
    wins = 0
    for s in coach_segs:
        if s.date_from == current_from:
            continue  # 现任段（同教练同日起点；跨队同日双段为病数据不计）
        if s.date_to is None or s.date_to >= day:
            continue  # 未了结段（在世不可知）或当日才了结（同日不可见）
        games += s.games
        wins += s.wins
    if games <= 0:
        return None, 0
    return wins / games, games


def _diff(home: float | None, away: float | None) -> float | None:
    """主−客差；任一侧缺失→None（置零退回上一步，由消费方标准化器承担）。"""
    if home is None or away is None:
        return None
    return home - away


def side_face(
    team_id: int | None,
    day: str,
    tm_segs_by_club: dict[int, list[TmSeg]],
    tm_segs_by_coach: dict[int, list[TmSeg]],
    club_of_team: dict[int, int],
    srct_tenures_by_team: dict[int, list[Tenure]],
    srct_segs_by_coach: dict[str, list[SrctSeg]],
    stream_days_of_team: dict[int, list[str]],
) -> tuple[SideFace, int]:
    """一侧教练面装配（PIT 前置滤计数随行返回）。"""
    dropped = 0
    club = club_of_team.get(team_id) if team_id is not None else None
    current: TmSeg | None = None
    if club is not None:
        current, drop_n = incumbent_segment(tm_segs_by_club.get(club, []), day)
        dropped += drop_n
    # srct 敏感性臂（独立覆盖；TM 缺不影响）
    srct_wr: float | None = None
    srct_games = 0
    srct_on = False
    if team_id is not None:
        tenures = srct_tenures_by_team.get(team_id, [])
        if tenures:
            key, _role = srct_incumbent(tenures, day)
            if key is not None:
                covering = [
                    t.date_from
                    for t in tenures
                    if t.coach_name == key
                    and t.date_from <= day
                    and (t.date_to is None or day <= t.date_to)
                ]
                current_from = max(covering) if covering else None
                srct_wr, srct_games = srct_career_wr(
                    srct_segs_by_coach.get(key, []), day, current_from
                )
                srct_on = True
    if current is None and not srct_on:
        return SideFace(), dropped
    face = SideFace(
        assigned=current is not None,
        coach_name=current.coach_name if current else None,
        role=current.role if current else None,
        is_caretaker=bool(current and current.role == "caretaker"),
        tenure_days=days_between(day, current.date_from) if current else None,
        matches_under_new=(
            matches_under_incumbent(
                stream_days_of_team.get(team_id, []), current.date_from, day
            )
            if current
            else None
        ),
        newcoach_le3m=(
            int(
                matches_under_incumbent(
                    stream_days_of_team.get(team_id, []), current.date_from, day
                )
                < NEWCOACH_MATCH_WINDOW
            )
            if current
            else None
        ),
        prior_segments=None,
        prior_days=None,
        prior_clubs=None,
        srct_covered=srct_on,
        srct_career_wr=srct_wr,
        srct_career_games=srct_games if srct_on else None,
    )
    if current is not None:
        prior_n, prior_days, prior_clubs = career_band(
            tm_segs_by_coach.get(current.coach_tm_id, []), day, current
        )
        face = SideFace(
            **{
                **face.__dict__,
                "prior_segments": prior_n,
                "prior_days": prior_days,
                "prior_clubs": prior_clubs,
            }
        )
    return face, dropped


def coach_row(
    fx: FixtureLite,
    team_of: dict[tuple[str, str], int],
    tm_segs_by_club: dict[int, list[TmSeg]],
    tm_segs_by_coach: dict[int, list[TmSeg]],
    club_of_team: dict[int, int],
    srct_tenures_by_team: dict[int, list[Tenure]],
    srct_segs_by_coach: dict[str, list[SrctSeg]],
    stream_days_of_team: dict[int, list[str]],
    anchored_sids: set[str],
) -> tuple[CoachRow, int]:
    """一场 → 教练面行（含 PIT 前置滤计数）。"""
    day = utc_day(fx.kickoff_ms)
    season = srct_season_of(fx.season)
    home_id = team_of.get((season, fx.home))
    away_id = team_of.get((season, fx.away))
    home, d1 = side_face(
        home_id, day, tm_segs_by_club, tm_segs_by_coach, club_of_team,
        srct_tenures_by_team, srct_segs_by_coach, stream_days_of_team,
    )
    away, d2 = side_face(
        away_id, day, tm_segs_by_club, tm_segs_by_coach, club_of_team,
        srct_tenures_by_team, srct_segs_by_coach, stream_days_of_team,
    )
    both = home.assigned and away.assigned
    z: dict[str, float | None] = {}
    for name in FEATURES_1:
        z[name] = _diff(
            float(home.tenure_days) if home.assigned else None,
            float(away.tenure_days) if away.assigned else None,
        )
    for name in FEATURES_2:
        z[name] = _diff(
            float(home.newcoach_le3m) if home.assigned else None,
            float(away.newcoach_le3m) if away.assigned else None,
        )
    for name in FEATURES_3:
        vals = {
            "prior_segments_diff": "prior_segments",
            "prior_days_diff": "prior_days",
            "prior_clubs_diff": "prior_clubs",
        }
        attr = vals[name]
        z[name] = _diff(
            float(getattr(home, attr)) if home.assigned else None,
            float(getattr(away, attr)) if away.assigned else None,
        )
    srct_z: dict[str, float | None] = {}
    for name in FEATURES_SRCT_ARM:
        srct_z[name] = _diff(home.srct_career_wr, away.srct_career_wr)
    row = CoachRow(
        sid=fx.sid,
        league=fx.league,
        season=fx.season,
        kickoff_ms=fx.kickoff_ms,
        anchored=fx.sid in anchored_sids,
        z=z,
        srct_z=srct_z,
    )
    assert not both or all(z[name] is not None for name in z), "双侧覆盖而特征 None=装配 bug"
    return row, d1 + d2


# —— 数据装载（全只读）——


def load_tm_segments(face: sqlite3.Connection) -> tuple[dict[int, list[TmSeg]], dict[int, list[TmSeg]]]:
    """tm_coach_tenures → (club_tm_id→段列, coach_tm_id→段列)（date_from 升序）。"""
    by_club: dict[int, list[TmSeg]] = {}
    by_coach: dict[int, list[TmSeg]] = {}
    rows = face.execute(
        """
        SELECT id, club_tm_id, club_name, role, coach_tm_id, coach_name, date_from, date_to
        FROM tm_coach_tenures
        ORDER BY club_tm_id, date_from, coach_name
        """
    ).fetchall()
    for row_id, club, club_name, role, coach_tm_id, coach_name, date_from, date_to in rows:
        seg = TmSeg(
            row_id=int(row_id),
            club_tm_id=int(club),
            club_name=str(club_name),
            role=str(role),
            coach_tm_id=int(coach_tm_id),
            coach_name=html.unescape(str(coach_name)),
            date_from=str(date_from),
            date_to=str(date_to) if date_to is not None else None,
        )
        by_club.setdefault(seg.club_tm_id, []).append(seg)
        by_coach.setdefault(seg.coach_tm_id, []).append(seg)
    return by_club, by_coach


def load_srct_segments(
    face: sqlite3.Connection,
) -> tuple[dict[int, list[Tenure]], dict[str, list[SrctSeg]]]:
    """
    srct_coach_tenures → (team_id→Tenure 列〔assign_manager_day 契约〕,
    coach_key→SrctSeg 列)。幽灵教练守卫=同 (team,coach_key,date_from,date_to)
    签名折叠为一（fold_tenures_by_team 同谓词，此处携战绩列）。
    """
    seen: set[tuple[int, str, str, str | None]] = set()
    by_team: dict[int, list[Tenure]] = {}
    by_coach: dict[str, list[SrctSeg]] = {}
    rows = face.execute(
        """
        SELECT team_id, coach_key, date_from, date_to, games, wins
        FROM srct_coach_tenures
        ORDER BY team_id, date_from, coach_key
        """
    ).fetchall()
    for team_id, coach_key, date_from, date_to, games, wins in rows:
        signature = (int(team_id), str(coach_key), str(date_from), date_to)
        if signature in seen:
            continue
        seen.add(signature)
        by_team.setdefault(int(team_id), []).append(
            Tenure(
                role="manager",
                coach_name=str(coach_key),
                date_from=str(date_from),
                date_to=str(date_to) if date_to is not None else None,
            )
        )
        by_coach.setdefault(str(coach_key), []).append(
            SrctSeg(
                team_id=int(team_id),
                coach_key=str(coach_key),
                date_from=str(date_from),
                date_to=str(date_to) if date_to is not None else None,
                games=int(games or 0),
                wins=int(wins or 0),
            )
        )
    return by_team, by_coach


def build_identity(
    face: sqlite3.Connection, fixtures: list[FixtureLite]
) -> tuple[dict[tuple[str, str], int], dict[int, int], dict[str, Any]]:
    """
    身份链装载：(季,中文名)→team_id、team_id→club_tm_id、审计面。

    - 同站折：srct_club_index（(中) 剥除+受控别名+撞键弃；公共 resolve
      面）——season 键=源T 季码（2016-2017）；
    - 词法桥：tm_coach_tenures 俱乐部名全集 → srct_club_seasons 英文名
      全集（NameIndex 三级；撞名弃双侧）。
    """
    idx = srct_club_index(face)
    team_of: dict[tuple[str, str], int] = {}
    unresolved_keys: set[tuple[str, str]] = set()
    for fx in fixtures:
        season = srct_season_of(fx.season)
        for name in (fx.home, fx.away):
            key = (season, name)
            if key in team_of or key in unresolved_keys:
                continue
            resolved = idx.resolve(season, name)
            if resolved is None:
                unresolved_keys.add(key)
            else:
                team_of[key] = resolved[0]
    srct_teams: dict[int, tuple[str, str, str]] = {}
    for r in face.execute(
        "SELECT DISTINCT team_id, team_name_cn, team_name_tw, team_name_en FROM srct_club_seasons"
    ).fetchall():
        srct_teams[int(r[0])] = (str(r[1]), str(r[2]), str(r[3]))
    tm_clubs = {
        int(r[0]): str(r[1])
        for r in face.execute(
            "SELECT DISTINCT club_tm_id, club_name FROM tm_coach_tenures"
        ).fetchall()
    }
    bridge, unmatched = lexical_club_bridge(tm_clubs, srct_teams)
    gb_team_ids = {
        int(r[0])
        for r in face.execute(
            "SELECT DISTINCT team_id FROM srct_club_seasons WHERE league_id IN (36, 37, 87)"
        ).fetchall()
    }
    audit = {
        "club_index_conflicts": idx.conflicts,
        "fixture_side_lookups": 2 * len(fixtures),
        "fixture_unresolved_keys": len(unresolved_keys),
        "tm_universe_clubs": len(tm_clubs),
        "srct_gb_teams": len(gb_team_ids),
        "bridge_bridged": len(bridge),
        "bridge_gb_covered": sum(1 for t in bridge.values() if t in gb_team_ids),
        "bridge_unmatched_total": len(unmatched),
        "gb_teams_without_tm_club": len(gb_team_ids - set(bridge.values())),
    }
    club_of_team = {team: club for club, team in bridge.items()}
    return team_of, club_of_team, audit


def team_streams(fixtures: list[FixtureLite], team_of: dict[tuple[str, str], int]) -> dict[int, list[str]]:
    """team_id → 已赛 UTC 日升序列（英超+英冠域计数面）。"""
    streams: dict[int, list[str]] = {}
    for fx in fixtures:
        season = srct_season_of(fx.season)
        day = utc_day(fx.kickoff_ms)
        for name in (fx.home, fx.away):
            team_id = team_of.get((season, name))
            if team_id is not None:
                streams.setdefault(team_id, []).append(day)
    return {t: sorted(days) for t, days in streams.items()}


# —— 覆盖账 ——


def coverage_account(
    fixtures: list[FixtureLite],
    rows: dict[str, CoachRow],
) -> dict[str, Any]:
    """逐窗 n/anchored/coach_covered/联合供给/特征三态计数（判读前置件）。

    anchored_coach=锚在场∧教练双侧覆盖（=读数样本上界的联合面——E-40
    教训「逐窗核锚供给」对联合供给核）。
    """
    by_window: dict[str, dict[str, Any]] = {
        w: {
            "n": 0,
            "anchored": 0,
            "coach_covered": 0,
            "anchored_coach": 0,
            "features": {},
            "srct_arm": {},
        }
        for w in ALL_WINDOWS
    }
    for fx in fixtures:
        row = rows.get(fx.sid)
        if row is None:
            continue
        window = WINDOW_BY_SEASON.get(
            fx.season,
            "热身2015-16" if fx.season == "2015-16" else "未入窗2026-27",
        )
        bucket = by_window[window]
        bucket["n"] += 1
        if row.anchored:
            bucket["anchored"] += 1
        covered = all(row.z[name] is not None for name in FEATURES_1)
        if covered:
            bucket["coach_covered"] += 1
        if row.anchored and covered:
            bucket["anchored_coach"] += 1
        for name in (*FEATURES_1, *FEATURES_2, *FEATURES_3):
            entry = bucket["features"].setdefault(
                name, {"derivable": 0, "zero_fallback": 0}
            )
            entry["derivable" if row.z[name] is not None else "zero_fallback"] += 1
        for name in FEATURES_SRCT_ARM:
            value = row.srct_z[name]
            entry = bucket["srct_arm"].setdefault(
                name, {"derivable": 0, "zero_fallback": 0, "blank": 0}
            )
            if value is not None:
                entry["derivable"] += 1
            elif row.z[FEATURES_1[0]] is not None:
                entry["zero_fallback"] += 1  # TM 覆盖而 srct 臂缺=置零
            else:
                entry["blank"] += 1
    return by_window


# —— selftest（小 fixture 断言；期望值全部手算）——


def _seg(
    row_id: int, club: int, coach_tm_id: int, name: str, frm: str, to: str | None,
    role: str = "manager",
) -> TmSeg:
    return TmSeg(
        row_id=row_id, club_tm_id=club, club_name=f"C{club}", role=role,
        coach_tm_id=coach_tm_id, coach_name=name, date_from=frm, date_to=to,
    )


def selftest() -> None:
    """PIT 滤/任期天数/新帅窗/履历带/srct 臂各钉一例（独立手算期望）。"""
    # 俱乐部 101 Test United 任期史：
    #   A(1) 2019-07-01→2020-11-09；B(2) 2020-11-10→2021-06-30；
    #   C(3) 2021-07-01→2022-09-11；空窗 2022-09-12..12-24；
    #   D(4) caretaker 2022-12-25→2023-01-31；D(4) manager 2023-02-01→open（转正）
    club101 = [
        _seg(1, 101, 1, "Coach A", "2019-07-01", "2020-11-09"),
        _seg(2, 101, 2, "Coach B", "2020-11-10", "2021-06-30"),
        _seg(3, 101, 3, "Coach C", "2021-07-01", "2022-09-11"),
        _seg(4, 101, 4, "Coach D", "2022-12-25", "2023-01-31", role="caretaker"),
        _seg(5, 101, 4, "Coach D", "2023-02-01", None),
    ]
    # A 的既往履历（他队）：2016-08-01→2017-05-31（303 日）、2017-06-01→2018-05-31（364 日）
    coach1_segs = [
        _seg(6, 201, 1, "Coach A", "2016-08-01", "2017-05-31"),
        _seg(7, 202, 1, "Coach A", "2017-06-01", "2018-05-31"),
        _seg(8, 203, 1, "Coach A", "2020-01-01", None),  # 同日开局段（kickoff 当日）不入履历带
        club101[0],
    ]
    tm_by_club = {101: club101, 999: []}
    tm_by_coach = {1: coach1_segs, 2: [_seg(2, 101, 2, "Coach B", "2020-11-10", "2021-06-30")]}

    # 1) 指派+任期天数：caretaker→manager 转正不合并——2023-03-01 现任段=2023-02-01 → 28 日
    seg, dropped = incumbent_segment(club101, "2023-03-01")
    assert seg is not None and seg.row_id == 5, "现任段=最晚覆盖段（manager 转正段）"
    assert days_between("2023-03-01", seg.date_from) == 28
    assert dropped == 0

    # 2) 空窗：2022-10-15 无覆盖段 → None（置零退回+覆盖账单列）
    seg, _ = incumbent_segment(club101, "2022-10-15")
    assert seg is None, "空窗日无现任"

    # 3) PIT 前置滤：2021-01-15 时 2021-07-01 起的 3 段（C/D/D）为未来知识弃用
    seg, dropped = incumbent_segment(club101, "2021-01-15")
    assert seg is not None and seg.row_id == 2 and dropped == 3, "date_from>day 的段弃用计数"

    # 4) 新帅窗：B 上任 2020-11-10；队流已赛日 11-08(前任)/11-14/11-21/11-28
    stream = ["2020-11-08", "2020-11-14", "2020-11-21", "2020-11-28"]
    #    kickoff 2020-12-05：段内已赛 3 场（11-14/21/28）→ 满 3 场=非新帅窗
    assert matches_under_incumbent(stream, "2020-11-10", "2020-12-05") == 3
    #    kickoff 2020-11-28：段内已赛 2 场 → 新帅窗
    assert matches_under_incumbent(stream, "2020-11-10", "2020-11-28") == 2
    #    kickoff 2020-11-21：同日场（11-21）互不可见 → 段内已赛 1 场（11-14）
    assert matches_under_incumbent(stream, "2020-11-10", "2020-11-21") == 1
    #    上任当日场计入段内（as-of 日指派含同日）但 kickoff=上任日 → 0 场
    assert matches_under_incumbent(stream, "2020-11-10", "2020-11-10") == 0

    # 5) 履历带：A 于 2020-01-01 在 101 现任——既往 2 段/667 日/2 俱乐部；
    #    现任段（2019-07-01）与同日开局段（2020-01-01@203）都不入
    n, days, clubs = career_band(coach1_segs, "2020-01-01", club101[0])
    assert (n, days, clubs) == (2, 667, 2), f"履历带手算 (2,667,2)，实得 {(n, days, clubs)}"

    # 6) srct 战绩臂：X 已了结段 2016-08-01→2017-05-20（34 场 10 胜）+
    #    2018-07-01→2019-06-30（38 场 20 胜）；现任段 2019-08-01→open
    #    （100 场 40 胜——在世不可知，不入）；kickoff 2020-01-01 → wr=30/72
    srct_by_coach = {
        "X": [
            SrctSeg(50, "X", "2016-08-01", "2017-05-20", 34, 10),
            SrctSeg(51, "X", "2018-07-01", "2019-06-30", 38, 20),
            SrctSeg(52, "X", "2019-08-01", None, 100, 40),
        ]
    }
    wr, games = srct_career_wr(srct_by_coach["X"], "2020-01-01", "2019-08-01")
    assert (games, round(wr or 0, 6)) == (72, round(30 / 72, 6)), "srct 履历胜率=已了结段 ΣW/ΣG"
    wr0, games0 = srct_career_wr(
        [SrctSeg(52, "X", "2019-08-01", None, 100, 40)], "2020-01-01", "2019-08-01"
    )
    assert wr0 is None and games0 == 0, "无已了结段 → (None,0)=置零退回"

    # 7) UTC 日钟面：北京 2024-03-10 04:30（=UTC 前日 20:30）→ UTC 日=03-09
    assert utc_day(bj_ms("2024-03-10T04:30:00")) == "2024-03-09"

    # 8) 行装配差形式+置零退回：主=TU(team11→club101 现任段 2023-02-01)，
    #    客=OU(team12→club999 无任期面)→ z 全 None（置零退回+覆盖账单列）；
    #    双侧覆盖时 z 齐——D 的 caretaker 前段按原生区间计入其履历带
    #    (1 段/37 日/1 俱乐部)，差=0
    tm_by_coach[4] = [club101[3], club101[4]]  # D 两段（caretaker+manager）
    fx1 = FixtureLite(
        sid="s1", league="英超", kickoff_ms=bj_ms("2023-03-01T23:00:00"),
        day="2023-03-01", season="2022-23", home="TU", away="OU",
        home_goals=1, away_goals=0,
    )
    team_of = {("2022-2023", "TU"): 11, ("2022-2023", "OU"): 12, ("2022-2023", "TU2"): 13}
    club_of_team = {11: 101, 12: 999, 13: 101}
    streams = {11: ["2023-02-04", "2023-02-11", "2023-02-25", "2023-03-01"]}
    row1, dropped1 = coach_row(
        fx1, team_of, tm_by_club, tm_by_coach, club_of_team, {}, {}, streams, set()
    )
    assert row1.z["tenure_days_diff"] is None and dropped1 == 0, "客侧无覆盖→差 None（置零退回）"
    assert all(row1.srct_z[n] is None for n in FEATURES_SRCT_ARM), "srct 臂缺→None"
    fx2 = FixtureLite(
        sid="s2", league="英超", kickoff_ms=bj_ms("2023-03-01T23:00:00"),
        day="2023-03-01", season="2022-23", home="TU", away="TU2",
        home_goals=0, away_goals=0,
    )
    streams[13] = []
    row2, _ = coach_row(
        fx2, team_of, tm_by_club, tm_by_coach, club_of_team, {}, {}, streams, {"s2"}
    )
    assert row2.anchored and all(v is not None for v in row2.z.values()), "双侧覆盖→特征齐"
    # 主队流 3 场（满窗=0）、客队流 0 场（新帅窗=1）→ 差=-1（计数面=各队自己场次流）
    assert row2.z["tenure_days_diff"] == 0.0 and row2.z["newcoach_le3m_diff"] == -1.0
    assert row2.z["prior_segments_diff"] == 0.0 and row2.z["prior_days_diff"] == 0.0
    # 主侧 D 履历带=caretaker 前段（2022-12-25→2023-01-31=37 日，原生区间）
    face_home, _ = side_face(
        11, "2023-03-01", tm_by_club, tm_by_coach, club_of_team, {}, {}, streams
    )
    assert (face_home.prior_segments, face_home.prior_days, face_home.prior_clubs) == (1, 37, 1)
    assert face_home.tenure_days == 28 and face_home.newcoach_le3m == 0

    print("selftest: 8 组断言全过（PIT 滤/任期天数/空窗/新帅窗/履历带/srct 臂/日钟面/差装配）")


# —— build ——


def build(args: argparse.Namespace) -> None:
    corpus = Path(args.corpus)
    all_fixtures = load_fixtures(corpus)
    fixtures = [f for f in all_fixtures if f.league in GB_LEAGUES]

    face = sqlite3.connect(f"file:{args.face}?mode=ro", uri=True)
    face.row_factory = sqlite3.Row
    tm_by_club, tm_by_coach = load_tm_segments(face)
    srct_by_team, srct_by_coach = load_srct_segments(face)
    team_of, club_of_team, identity_audit = build_identity(face, fixtures)
    face.close()
    streams = team_streams(fixtures, team_of)

    anchors = load_jc_bronze(Path(args.bronze))
    anchors_by_sid, pair_rounds = pair_jc_anchors(fixtures, anchors)
    # JC 锚 PIT 前置滤（E-40 同款：末笔 ≥ kickoff 的锚弃用+计数）
    anchor_pit_dropped = 0
    for fx in fixtures:
        a = anchors_by_sid.get(fx.sid)
        if a is not None and a.published_ms >= fx.kickoff_ms:
            anchors_by_sid.pop(fx.sid)
            anchor_pit_dropped += 1
    anchored_sids = set(anchors_by_sid)

    rows: dict[str, CoachRow] = {}
    coach_pit_dropped = 0
    for fx in sorted(fixtures, key=lambda f: (f.kickoff_ms, f.sid)):
        row, dropped = coach_row(
            fx, team_of, tm_by_club, tm_by_coach, club_of_team,
            srct_by_team, srct_by_coach, streams, anchored_sids,
        )
        rows[fx.sid] = row
        coach_pit_dropped += dropped

    account: dict[str, Any] = {
        "built_at": datetime.now(tz=BEIJING).isoformat(timespec="seconds"),
        "universe": {
            "rows": len(fixtures),
            "by_league": dict(Counter(f.league for f in fixtures)),
        },
        "jc_anchor_pairing": {
            "bronze_anchors_gb2": sum(1 for a in anchors if a.league in GB_LEAGUES),
            "paired_sids": len(anchors_by_sid),
            "rounds": dict(pair_rounds),
            "anchor_pit_dropped": anchor_pit_dropped,
        },
        "coach_face": {
            "identity": identity_audit,
            "tm_tenure_rows": sum(len(v) for v in tm_by_club.values()),
            "tm_coaches": len(tm_by_coach),
            "srct_tenure_rows": sum(len(v) for v in srct_by_team.values()),
            "srct_coaches": len(srct_by_coach),
            "coach_pit_dropped": coach_pit_dropped,
            "newcoach_window_matches": NEWCOACH_MATCH_WINDOW,
            "day_clock": "UTC 日（kickoff epoch ms → UTC date；英国当地日≈UTC 日）",
            "announcement_date": "tm_coach_tenures.date_from（TM staff 页公告日；非 coach_change_events B 段首战日）",
        },
        "slices": {},
    }
    for name, leagues in SLICES.items():
        slice_fixtures = [f for f in fixtures if f.league in leagues]
        slice_rows = {sid: rows[sid] for f in slice_fixtures for sid in [f.sid]}
        windows = coverage_account(slice_fixtures, slice_rows)
        account["slices"][name] = {
            "windows": windows,
            # 切片进入判读门槛：逐窗（E-40 教训）联合供给（锚∧教练双侧覆盖）≥200
            "entry_threshold_200": {
                w: {
                    "anchored": windows[w]["anchored"],
                    "coach_covered": windows[w]["coach_covered"],
                    "anchored_coach": windows[w]["anchored_coach"],
                    "met": windows[w]["anchored_coach"] >= 200,
                }
                for w in ("搜索", "验证", "确认")
            },
        }

    REPORTS_DIR.mkdir(exist_ok=True)
    out = REPORTS_DIR / "03-coach-face.coverage.json"
    out.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"coverage JSON → {out}")
    print(json.dumps(account["coach_face"], ensure_ascii=False))
    print(json.dumps(account["jc_anchor_pairing"], ensure_ascii=False))
    for name, entry in account["slices"].items():
        print(f"--- {name} ---")
        for window, bucket in entry["windows"].items():
            if bucket["n"] == 0:
                continue
            feats = {k.replace("_diff", ""): v for k, v in bucket["features"].items()}
            print(
                f"{window}: n={bucket['n']} anchored={bucket['anchored']} "
                f"coach_covered={bucket['coach_covered']} feats={json.dumps(feats, ensure_ascii=False)}"
            )
        print(f"entry_threshold_200: {json.dumps(entry['entry_threshold_200'], ensure_ascii=False)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "build"), required=True)
    parser.add_argument("--face", default=FACE_DEFAULT, help="运行面快照 sqlite（只读）")
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(CORPUS_DEFAULT)))
    parser.add_argument("--bronze", default=str(BRONZE_JC_DEFAULT))
    args = parser.parse_args()
    if args.stage == "selftest":
        selftest()
    else:
        build(args)


if __name__ == "__main__":
    main()
