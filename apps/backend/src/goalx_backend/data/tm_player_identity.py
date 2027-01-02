"""
身份桥 v1（feature-mining 票 08）：源T pid×中文名锚 → A1 快照 player_id。

锚 = match_detail 全 XI 场（源T pid 稳定 id + 中文名；研究 03 实测全 XI
38,765 场，U 形两翼窗）。确定性链路（禁 LLM 自信合并，定则 1 模式——
确定性键 → 候选 → manual 队列）：

1. **场匹配两遍**（无名字桥：联赛中文→TM comp 常量唯一）：
   pass1 = (comp, 日期±1（北京/欧洲时差）, **定向比分**) 唯一候选场；
   pass2 = pass1 建立的 club votes（(联赛,中文队名)→club_id 全票）
   把 pass1 歧义场补齐（同分干扰场过滤）。
2. **人匹配**（matched 场内单侧）：号码唯一配对（源T num = 球衣号，
   快照 game_lineups.number 实测零缺失）+ DOB 核验（源T侧 DOB 来自
   detail 页事件串内嵌档案卡"姓名/生日/身高/身价/国籍"，全 XI 场 27.6%
   有卡；卡全名与 lineup 短名按**尾段唯一**关联，撞尾不配）。黄金三分支：
   同名不同人（号码/DOB 区分不合并）/ 同人异名（名字不作键照样链）/
   DOB 冲突（配对取消进队列）。
3. **跨场聚合**：pid → player_id 全票一致才链接；一个 player_id 被两
   pid 抢注 → 双双入队（pid_conflict）。

诚实出账：桥接率按联赛 tier（tier1 五大 / tier2 英冠（快照无 GB2，
本体场匹配恒 0——pid 仅能经欧战等跨联赛场拿链接）/ tier3 荷葡土比
苏瑞挪 / cups 欧战）如实分母分子，未链 pid 全部带因入人工队列
（tm_player_bridge_queue），不冒充覆盖。

Wikidata P2446 辅助通道为后续票（本票零外部网络依赖除快照档本身）。
"""

from __future__ import annotations

import gzip
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import duckdb
from loguru import logger

from goalx_backend.data.ingest.tm_snapshot import require_validated_bronze
from goalx_backend.data.leagues import LEAGUE_TO_FD, TM_LEAGUES
from goalx_backend.db import table_exists, utc_now_iso

PARSE_VERSION = "tm_player_bridge_v1"

#: CorpusScope 中文联赛 → TM competition 码（11 项 = LEAGUE_TO_FD×TM_LEAGUES
#: 复合；+4 项手核：挪超 NO1 / 瑞超 C1（注意 TM 的 SC1=苏格兰、C1=瑞士，
#: 与 fdhist SC1=瑞士相反）/ 欧冠杯 CL / 欧罗巴杯 EL，2026-11-15 对
#: competitions 表核实）。英冠 GB2 映射保留——快照无 GB2 场，账面恒 0。
CN_LEAGUE_TO_TM_COMP: dict[str, str] = {
    **{cn: TM_LEAGUES[fd] for cn, fd in LEAGUE_TO_FD.items()},
    "挪超": "NO1",
    "瑞超": "C1",
    "欧冠杯": "CL",
    "欧罗巴杯": "EL",
}

#: 桥接率出账的 tier 分桶（票面：按联赛 tier 如实出账）
CN_LEAGUE_TIERS: dict[str, str] = {
    "英超": "tier1",
    "西甲": "tier1",
    "德甲": "tier1",
    "意甲": "tier1",
    "法甲": "tier1",
    "英冠": "tier2",
    "荷甲": "tier3",
    "葡超": "tier3",
    "土超": "tier3",
    "比甲": "tier3",
    "苏超": "tier3",
    "瑞超": "tier3",
    "挪超": "tier3",
    "欧冠杯": "cups",
    "欧罗巴杯": "cups",
}

_DATE_WINDOW_DAYS = 1  # 北京时间 vs 欧洲比赛日的跨日窗
FULL_XI_SIZE = 11  # 全 XI 场判定：两侧 starters 各 ≥ 11

# --- 档案卡解析（detail 页事件串内嵌"姓名/生日/身高/身价/国籍"五联组） ---

_CARD_RE = re.compile(
    r"姓名：(?P<name>\S+)\s*生日：(?P<dob>\d{4}-\d{2}-\d{2})\s*"
    + r"身高：(?P<height>\d+)(?:\.\d+)?\(CM\)\s*"
    + r"身价：(?P<value>\d+)(?:\.\d+)?\(万欧元\)\s*"
    + r"国籍：(?P<nationality>\S+)"
)


@dataclass(frozen=True)
class PlayerCard:
    """一张源T 球员档案卡（事件串内嵌，DOB 消歧的关键短板补丁）。"""

    name_cn: str
    dob: str
    height_cm: int | None
    value_wan_eur: int | None
    nationality: str | None


def parse_profile_cards(events: Sequence[str]) -> tuple[PlayerCard, ...]:
    """事件串 → 档案卡元组（五字段连续游程才成卡；残组跳过）。"""
    joined = "\n".join(events)
    return tuple(
        PlayerCard(
            name_cn=m.group("name"),
            dob=m.group("dob"),
            height_cm=int(m.group("height")),
            value_wan_eur=int(m.group("value")),
            nationality=m.group("nationality"),
        )
        for m in _CARD_RE.finditer(joined)
    )


# --- 锚/快照数据形状（纯函数输入；IO 装载见模块尾） ---


@dataclass(frozen=True)
class AnchorPlayer:
    """源T XI 行：pid（稳定 id）+ num（球衣号）+ 中文名。"""

    pid: str
    num: str | None
    name_cn: str


@dataclass(frozen=True)
class AnchorSide:
    """一场一侧的 XI。"""

    club_cn: str
    players: tuple[AnchorPlayer, ...]


@dataclass(frozen=True)
class AnchorFixture:
    """锚场：universe 元数据 + 两侧 XI + 事件串（档案卡来源）。"""

    sid: str
    league_cn: str
    day: str
    home_goals: int | None
    away_goals: int | None
    home: AnchorSide
    away: AnchorSide
    events: tuple[str, ...] = ()


@dataclass(frozen=True)
class SnapPlayer:
    """快照首发行（starting_lineup）。"""

    player_id: int
    number: int | None
    name: str
    dob: str | None


@dataclass(frozen=True)
class SnapGame:
    """快照场 + 逐 club 首发名单。"""

    game_id: int
    competition_id: str
    date: str
    home_club_id: int
    away_club_id: int
    home_club_goals: int
    away_club_goals: int
    lineups: Mapping[int, tuple[SnapPlayer, ...]]


_NAME_SPLIT_RE = re.compile(r"[·•．..\s]+")


def _name_tail(name: str) -> str:
    """人名尾段（姓氏音译段）：'B·韦布鲁根'/'巴特·韦布鲁根' → '韦布鲁根'。"""
    parts = [p for p in _NAME_SPLIT_RE.split(name.strip()) if p]
    return parts[-1] if parts else ""


def _vote_fixture_dobs(fixture: AnchorFixture, votes: dict[str, Counter[str]]) -> None:
    """单场档案卡 → pid DOB 票（尾段两侧唯一才关联；撞尾不配）。"""
    cards = parse_profile_cards(fixture.events)
    if not cards:
        return
    players = (*fixture.home.players, *fixture.away.players)
    card_by_tail: dict[str, str] = {}
    for card in cards:
        tail = _name_tail(card.name_cn)
        if tail:
            card_by_tail.setdefault(tail, card.dob)
    # 撞尾卡（同尾多张不同 DOB）不可用
    tail_counts = Counter(_name_tail(c.name_cn) for c in cards)
    players_by_tail: dict[str, list[str]] = defaultdict(list)
    for player in players:
        tail = _name_tail(player.name_cn)
        if tail:
            players_by_tail[tail].append(player.pid)
    for tail, pids in players_by_tail.items():
        dob = card_by_tail.get(tail)
        if dob is None or tail_counts[tail] != 1 or len(set(pids)) != 1:
            continue
        votes[pids[0]][dob] += 1


def resolve_pid_dobs(
    fixtures: Sequence[AnchorFixture],
) -> tuple[dict[str, str], int]:
    """
    跨场聚合 pid → DOB（档案卡尾段唯一关联；撞尾不配）。

    同场内：卡尾段唯一 & pid 尾段唯一才关联；跨场：全部一致才定值，
    冲突 pid 计入返回的 conflict 数（该 pid DOB 置未知——诚实缺）。
    """
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    for fixture in fixtures:
        _vote_fixture_dobs(fixture, votes)
    dobs: dict[str, str] = {}
    conflicts = 0
    for pid, counter in votes.items():
        if len(counter) == 1:
            dobs[pid] = next(iter(counter))
        else:
            conflicts += 1
    return dobs, conflicts


# --- 场匹配（两遍） ---


@dataclass(frozen=True)
class GameMatch:
    """锚场 → 快照场（method 记录确定性来源）。"""

    game_id: int
    method: str  # scoreline_unique | club_votes
    home_club_id: int
    away_club_id: int


def _candidate_dates(day: str) -> tuple[str, str, str]:
    """北京/欧洲跨日窗：±1 天（d-1, d, d+1）。"""
    d0 = date.fromisoformat(day)
    return (
        (d0 - timedelta(days=_DATE_WINDOW_DAYS)).isoformat(),
        d0.isoformat(),
        (d0 + timedelta(days=_DATE_WINDOW_DAYS)).isoformat(),
    )


def _games_index(
    games: Sequence[SnapGame],
) -> dict[tuple[str, str], list[SnapGame]]:
    """(comp, date) → 场列表索引（场匹配两侧共用的 O(1) 候选池）。"""
    index: dict[tuple[str, str], list[SnapGame]] = defaultdict(list)
    for game in games:
        index[(game.competition_id, game.date)].append(game)
    return index


def _scoreline_candidates(
    fixture: AnchorFixture, index: Mapping[tuple[str, str], list[SnapGame]]
) -> list[SnapGame]:
    """定向比分候选场（日期窗三桶合并后按 h/a 双等过滤）。"""
    comp = CN_LEAGUE_TO_TM_COMP.get(fixture.league_cn)
    if comp is None or fixture.home_goals is None or fixture.away_goals is None:
        return []
    pool: list[SnapGame] = []
    for day in _candidate_dates(fixture.day):
        pool.extend(index.get((comp, day), ()))
    return [
        g
        for g in pool
        if g.home_club_goals == fixture.home_goals
        and g.away_club_goals == fixture.away_goals
    ]


def match_anchor_games(
    fixtures: Sequence[AnchorFixture],
    games: Sequence[SnapGame],
    manual_club_links: Mapping[tuple[str, str], int] | None = None,
) -> dict[str, GameMatch]:
    """
    pass1：定向比分唯一 → matched；pass2：club votes 全票过滤补齐歧义场。

    club votes = matched 场的 (联赛, 中文队名) → club_id（定向比分保证
    主客向），全票（无冲突票）才可用；manual 种子视为预置全票。
    """
    matches: dict[str, GameMatch] = {}
    index = _games_index(games)
    club_votes: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)
    for (league_cn, club_cn), club_id in (manual_club_links or {}).items():
        # 种子=预置一票；与自动票冲突时全票检查仍否决种子（fail-closed，
        # 权重不参与 _unanimous 判定）
        club_votes[(league_cn, club_cn)][club_id] += 1
    pending: list[tuple[AnchorFixture, list[SnapGame]]] = []
    for fixture in fixtures:
        candidates = _scoreline_candidates(fixture, index)
        if len(candidates) == 1:
            game = candidates[0]
            matches[fixture.sid] = GameMatch(
                game_id=game.game_id,
                method="scoreline_unique",
                home_club_id=game.home_club_id,
                away_club_id=game.away_club_id,
            )
            club_votes[(fixture.league_cn, fixture.home.club_cn)][
                game.home_club_id
            ] += 1
            club_votes[(fixture.league_cn, fixture.away.club_cn)][
                game.away_club_id
            ] += 1
        else:
            pending.append((fixture, candidates))
    for fixture, candidates in pending:
        home_vote = club_votes.get((fixture.league_cn, fixture.home.club_cn))
        away_vote = club_votes.get((fixture.league_cn, fixture.away.club_cn))
        if not home_vote or not away_vote:
            continue
        home_id, away_id = _unanimous(home_vote), _unanimous(away_vote)
        if home_id is None or away_id is None:
            continue
        survivors = [
            g
            for g in candidates
            if g.home_club_id == home_id and g.away_club_id == away_id
        ]
        if len(survivors) == 1:
            game = survivors[0]
            matches[fixture.sid] = GameMatch(
                game_id=game.game_id,
                method="club_votes",
                home_club_id=game.home_club_id,
                away_club_id=game.away_club_id,
            )
            club_votes[(fixture.league_cn, fixture.home.club_cn)][
                game.home_club_id
            ] += 1
            club_votes[(fixture.league_cn, fixture.away.club_cn)][
                game.away_club_id
            ] += 1
    return matches


def _unanimous(vote: Counter[int]) -> int | None:
    """全票（唯一 club_id）才返回；分裂票 None。"""
    if len(vote) == 1:
        return next(iter(vote))
    return None


# --- 人匹配（单侧；黄金三分支所在地） ---


@dataclass(frozen=True)
class DobConflict:
    """DOB 冲突分支：号码配上但生日矛盾 → 队列不自动。"""

    pid: str
    tm_player_id: int
    pid_dob: str
    tm_dob: str


@dataclass(frozen=True)
class PidAmbiguous:
    """歧义分支：无唯一号码键 → 队列带候选（人审用）。"""

    pid: str
    reason: str  # number_ambiguous | number_missing
    candidates: tuple[tuple[int, str], ...]  # (player_id, name) 候选


@dataclass(frozen=True)
class SideResult:
    """一侧匹配结果：自动链接（含 DOB 是否真比对过）/ DOB 冲突 / 歧义。"""

    #: (pid, tm_player_id, dob_compared)——dob_compared 仅在两侧 DOB 皆有
    #: 且一致时 True（F3：dob_verified 只认真比对，DOB 缺席不算验证）
    auto_links: tuple[tuple[str, int, bool], ...]
    dob_conflicts: tuple[DobConflict, ...]
    ambiguous: tuple[PidAmbiguous, ...]


def match_side(
    side: AnchorSide,
    snap_players: Sequence[SnapPlayer],
    pid_dobs: Mapping[str, str],
) -> SideResult:
    """
    号码唯一配对 + DOB 核验（确定性键的"人"半边）。

    - 同侧重复号码（源T 脏数据）→ 该号码下 pid 全部 number_ambiguous；
    - 快照侧缺号 / 无此号 → number_missing（候选=未链接快照首发供人审）；
    - DOB 双有且矛盾 → DobConflict（绝不自动）；DOB 单侧有/缺席 → 自动
      （号码在 (场, 侧) 内唯一本身即确定性；evidence 记 dob_verified）。
    """
    snap_number_counts = Counter(p.number for p in snap_players if p.number is not None)
    by_number = {
        p.number: p
        for p in snap_players
        if p.number is not None and snap_number_counts[p.number] == 1
    }
    anchor_by_number: dict[int, list[AnchorPlayer]] = defaultdict(list)
    numberless: list[AnchorPlayer] = []
    for player in side.players:
        if player.num and player.num.isdigit():
            anchor_by_number[int(player.num)].append(player)
        else:
            numberless.append(player)
    auto: list[tuple[str, int, bool]] = []
    conflicts: list[DobConflict] = []
    ambiguous: list[PidAmbiguous] = []
    linked_snapshot_ids: set[int] = set()
    for number, anchors in sorted(anchor_by_number.items()):
        snap = by_number.get(number)
        if len(anchors) > 1:
            for anchor in anchors:
                ambiguous.append(
                    PidAmbiguous(
                        pid=anchor.pid, reason="number_ambiguous", candidates=()
                    )
                )
            continue
        anchor = anchors[0]
        if snap is None:
            ambiguous.append(
                PidAmbiguous(pid=anchor.pid, reason="number_missing", candidates=())
            )
            continue
        pid_dob = pid_dobs.get(anchor.pid)
        if pid_dob and snap.dob and pid_dob != snap.dob:
            conflicts.append(
                DobConflict(
                    pid=anchor.pid,
                    tm_player_id=snap.player_id,
                    pid_dob=pid_dob,
                    tm_dob=snap.dob,
                )
            )
            continue
        compared = bool(pid_dob and snap.dob)
        auto.append((anchor.pid, snap.player_id, compared))
        linked_snapshot_ids.add(snap.player_id)
    # 无号 pid（源T num 缺失/非数字）→ number_missing
    for anchor in numberless:
        ambiguous.append(
            PidAmbiguous(pid=anchor.pid, reason="number_missing", candidates=())
        )
    # 候选名单（未链接快照首发）回填给歧义 pid（人审上下文）
    leftovers = tuple(
        (p.player_id, p.name)
        for p in snap_players
        if p.player_id not in linked_snapshot_ids
    )
    ambiguous = [
        PidAmbiguous(pid=a.pid, reason=a.reason, candidates=leftovers)
        if a.reason == "number_missing"
        else a
        for a in ambiguous
    ]
    return SideResult(
        auto_links=tuple(auto),
        dob_conflicts=tuple(conflicts),
        ambiguous=tuple(ambiguous),
    )


# --- 聚合 + 出账 ---


@dataclass(frozen=True)
class PlayerLink:
    """pid → player_id 终态链接（跨场全票一致）。"""

    pid: str
    tm_player_id: int
    games: int
    dob_verified: bool
    first_seen: str
    last_seen: str
    evidence: str  # JSON：{samples, dob_conflicts}——冲突场留档（F2①）
    first_league_cn: str = ""  # tier 归属落库（F8，不再依赖迭代序重推）


@dataclass(frozen=True)
class QueueItem:
    """人工队列行（pid 级，带原因与上下文）。"""

    pid: str
    reason: str
    detail: str  # JSON


@dataclass(frozen=True)
class ClubLink:
    """派生 club 链接（(联赛,中文队名) → club_id，全票）。"""

    league_cn: str
    club_cn: str
    club_tm_id: int
    club_tm_name: str
    votes: int
    method: str


@dataclass(frozen=True)
class ClubQueueItem:
    """club 级人工队列行（分裂票/无法命名）。"""

    league_cn: str
    club_cn: str
    reason: str
    detail: str


@dataclass(frozen=True)
class TierStat:
    """一档（或一联赛）的桥接率账。"""

    fixtures: int = 0
    fixtures_game_matched: int = 0
    distinct_pids: int = 0
    pids_linked: int = 0
    pids_queued: int = 0
    pids_dob_known: int = 0
    links_weak: int = 0  # 弱段：games==1 且未 DOB 验证（F2②，单场孤证）


@dataclass(frozen=True)
class BridgeAccount:
    """按 tier / 联赛的如实账（不冒充覆盖：分母分子全量给出）。"""

    tiers: dict[str, TierStat] = field(default_factory=dict)
    leagues: dict[str, TierStat] = field(default_factory=dict)

    def as_json(self) -> str:
        """账 → JSON（run 台账列）。"""
        return json.dumps(
            {"tiers": self.tiers, "leagues": self.leagues},
            ensure_ascii=False,
            default=lambda o: o.__dict__ if hasattr(o, "__dict__") else dict(o),
        )


@dataclass(frozen=True)
class BridgeResult:
    """一次桥构建的全部产物。"""

    player_links: tuple[PlayerLink, ...]
    player_queue: tuple[QueueItem, ...]
    club_links: tuple[ClubLink, ...]
    club_queue: tuple[ClubQueueItem, ...]
    account: BridgeAccount
    anchor_fixtures: int
    pid_dob_conflicts: int


class _VoteCollector:
    """逐场收集 pid 票/样例/队列原因（build_bridge 的可变中间态）。"""

    #: 队列原因优先级（小者优先；pid 终态取最高优先级原因）
    PRIORITY: tuple[str, ...] = (
        "pid_conflict",
        "dob_conflict",
        "number_ambiguous",
        "number_missing",
        "game_unmatched",
        "no_lineup",
    )

    def __init__(self) -> None:
        self.votes: dict[str, Counter[int]] = defaultdict(Counter)
        self.reasons: dict[str, tuple[str, dict[str, Any]]] = {}
        self.samples: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.first_league: dict[str, str] = {}
        self.dob_compared: set[str] = set()

    def note(self, pid: str, reason: str, detail: dict[str, Any]) -> None:
        """记 pid 队列原因（高优先级覆盖低优先级）。"""
        current = self.reasons.get(pid)
        if current is None or self.PRIORITY.index(reason) < self.PRIORITY.index(
            current[0]
        ):
            self.reasons[pid] = (reason, detail)

    def collect_fixture(
        self,
        fixture: AnchorFixture,
        match: GameMatch | None,
        game: SnapGame | None,
        candidates_hint: bool,
        pid_dobs: Mapping[str, str],
    ) -> None:
        """一场锚场 → pid 票/原因（场不匹配/无名单/侧匹配三分支全在内）。"""
        for pid in (
            *(p.pid for p in fixture.home.players),
            *(p.pid for p in fixture.away.players),
        ):
            self.first_league.setdefault(pid, fixture.league_cn)
        if match is None or game is None:
            why = "ambiguous" if candidates_hint else "missing"
            for side in (fixture.home, fixture.away):
                for player in side.players:
                    self.note(
                        player.pid,
                        "game_unmatched",
                        {
                            "sid": fixture.sid,
                            "why": why,
                            "league": fixture.league_cn,
                            "clubs": [fixture.home.club_cn, fixture.away.club_cn],
                        },
                    )
            return
        for side, club_id in (
            (fixture.home, match.home_club_id),
            (fixture.away, match.away_club_id),
        ):
            snap_players = game.lineups.get(club_id, ())
            if not snap_players:
                for player in side.players:
                    self.note(
                        player.pid,
                        "no_lineup",
                        {"sid": fixture.sid, "game_id": game.game_id},
                    )
                continue
            self._collect_side(fixture, side, game, snap_players, pid_dobs)

    def _collect_side(
        self,
        fixture: AnchorFixture,
        side: AnchorSide,
        game: SnapGame,
        snap_players: Sequence[SnapPlayer],
        pid_dobs: Mapping[str, str],
    ) -> None:
        result = match_side(side, snap_players, pid_dobs)
        for pid, tm_id, dob_compared in result.auto_links:
            self.votes[pid][tm_id] += 1
            if dob_compared:
                self.dob_compared.add(pid)
            self.samples[pid].append(
                {"game_id": game.game_id, "day": fixture.day, "tm_player_id": tm_id}
            )
        for conflict in result.dob_conflicts:
            self.note(
                conflict.pid,
                "dob_conflict",
                {
                    "sid": fixture.sid,
                    "tm_player_id": conflict.tm_player_id,
                    "pid_dob": conflict.pid_dob,
                    "tm_dob": conflict.tm_dob,
                },
            )
        for amb in result.ambiguous:
            self.note(
                amb.pid,
                amb.reason,
                {"sid": fixture.sid, "candidates": amb.candidates[:12]},
            )


def _finalize_player_links(
    collector: _VoteCollector, pid_dobs: Mapping[str, str]
) -> tuple[list[PlayerLink], tuple[QueueItem, ...]]:
    """跨场票 → 终态：全票且无人抢注 → 链接；否则 pid_conflict/保留原因入队。"""
    claims: dict[int, list[str]] = defaultdict(list)
    for pid, votes in collector.votes.items():
        if len(votes) == 1:
            claims[next(iter(votes))].append(pid)
    links: list[PlayerLink] = []
    for pid in sorted(collector.votes):
        votes = collector.votes[pid]
        if len(votes) > 1:
            collector.note(
                pid, "pid_conflict", {"votes": {str(k): v for k, v in votes.items()}}
            )
            continue
        tm_id = next(iter(votes))
        if len(claims[tm_id]) > 1:
            collector.note(
                pid,
                "pid_conflict",
                {"tm_player_id": tm_id, "contested_by": sorted(claims[tm_id])},
            )
            continue
        samples = collector.samples[pid]
        current_reason = collector.reasons.get(pid)
        dob_conflicts: list[dict[str, Any]] = []
        if current_reason is not None and current_reason[0] == "dob_conflict":
            # F2①：链接终态丢弃的冲突场记录入 evidence（历史证据不再蒸发）
            dob_conflicts = [current_reason[1]]
        links.append(
            PlayerLink(
                pid=pid,
                tm_player_id=tm_id,
                games=votes[tm_id],
                dob_verified=pid in collector.dob_compared,
                first_seen=min(s["day"] for s in samples),
                last_seen=max(s["day"] for s in samples),
                evidence=json.dumps(
                    {
                        "samples": samples[:5],
                        "dob_conflicts": dob_conflicts[:5],
                    },
                    ensure_ascii=False,
                ),
                first_league_cn=collector.first_league.get(pid, ""),
            )
        )
    linked = {link.pid for link in links}
    queue = tuple(
        QueueItem(
            pid=pid,
            reason=reason,
            detail=json.dumps(detail, ensure_ascii=False),
        )
        for pid, (reason, detail) in sorted(collector.reasons.items())
        if pid not in linked
    )
    return links, queue


def _derive_club_links(
    fixtures: Sequence[AnchorFixture],
    matches: Mapping[str, GameMatch],
    club_names: Mapping[int, str],
) -> tuple[list[ClubLink], list[ClubQueueItem]]:
    """已匹配场的 club votes → 全票 club 链接 + 分裂票 club 队列。"""
    club_votes: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)
    method_by_key: dict[tuple[str, str], str] = {}
    for fixture in fixtures:
        match = matches.get(fixture.sid)
        if match is None:
            continue
        method = "club_votes" if match.method == "club_votes" else "scoreline_unique"
        for side, club_id in (
            (fixture.home, match.home_club_id),
            (fixture.away, match.away_club_id),
        ):
            key = (fixture.league_cn, side.club_cn)
            club_votes[key][club_id] += 1
            method_by_key.setdefault(key, method)
    club_links: list[ClubLink] = []
    club_queue: list[ClubQueueItem] = []
    for (league_cn, club_cn), votes in sorted(club_votes.items()):
        club_id = _unanimous(votes)
        if club_id is None:
            club_queue.append(
                ClubQueueItem(
                    league_cn=league_cn,
                    club_cn=club_cn,
                    reason="club_conflict",
                    detail=json.dumps(
                        {str(k): v for k, v in votes.items()}, ensure_ascii=False
                    ),
                )
            )
            continue
        club_links.append(
            ClubLink(
                league_cn=league_cn,
                club_cn=club_cn,
                club_tm_id=club_id,
                club_tm_name=club_names.get(club_id, ""),
                votes=sum(votes.values()),
                method=method_by_key[(league_cn, club_cn)],
            )
        )
    return club_links, club_queue


def build_bridge(
    fixtures: Sequence[AnchorFixture],
    games: Sequence[SnapGame],
    pid_dobs: Mapping[str, str] | None = None,
    manual_club_links: Mapping[tuple[str, str], int] | None = None,
    club_names: Mapping[int, str] | None = None,
) -> BridgeResult:
    """
    全链聚合：场匹配 → 侧匹配 → 跨场投票 → 终态（链接/队列）+ 账。

    终态规则：pid 得到的 player_id 票全一致且无人抢注 → 链接；多票分歧
    或被抢注 → pid_conflict 队列；未到人匹配的 pid 按（dob_conflict >
    number_ambiguous > number_missing > game_unmatched）取因入队。
    pid 的 tier 归属 = 首见联赛（跨联赛转会 pid 不重复计数）。
    """
    if pid_dobs is None:
        resolved_dobs, dob_conflict_pids = resolve_pid_dobs(fixtures)
    else:
        resolved_dobs, dob_conflict_pids = dict(pid_dobs), 0
    games_by_id = {g.game_id: g for g in games}
    matches = match_anchor_games(fixtures, games, manual_club_links)
    index = _games_index(games)

    collector = _VoteCollector()
    for fixture in fixtures:
        match = matches.get(fixture.sid)
        # hint 只在未匹配场需要（为何 missing/ambiguous）——惰性求值省全量扫
        hint = match is None and bool(_scoreline_candidates(fixture, index))
        collector.collect_fixture(
            fixture,
            match,
            games_by_id.get(match.game_id) if match is not None else None,
            hint,
            resolved_dobs,
        )
    links, queue = _finalize_player_links(collector, resolved_dobs)
    club_links, club_queue = _derive_club_links(
        fixtures, matches, dict(club_names or {})
    )
    account = _build_account(
        fixtures, matches, links, queue, resolved_dobs, collector.first_league
    )
    return BridgeResult(
        player_links=tuple(links),
        player_queue=queue,
        club_links=tuple(club_links),
        club_queue=tuple(club_queue),
        account=account,
        anchor_fixtures=len(fixtures),
        pid_dob_conflicts=dob_conflict_pids,
    )


def _build_account(
    fixtures: Sequence[AnchorFixture],
    matches: Mapping[str, GameMatch],
    links: Sequence[PlayerLink],
    queue: Sequence[QueueItem],
    pid_dobs: Mapping[str, str],
    pid_first_league: Mapping[str, str],
) -> BridgeAccount:
    """逐联赛/tier 账：fixtures / matched / distinct pids / linked / queued。"""
    per_league: dict[str, TierStat] = {}
    for fixture in fixtures:
        stat = per_league.setdefault(fixture.league_cn, TierStat())
        per_league[fixture.league_cn] = TierStat(
            fixtures=stat.fixtures + 1,
            fixtures_game_matched=stat.fixtures_game_matched
            + (1 if fixture.sid in matches else 0),
        )
    linked_pids = {link.pid for link in links}
    queued_pids = {item.pid for item in queue}
    weak_pids = {
        link.pid for link in links if link.games == 1 and not link.dob_verified
    }
    for league_cn, stat in per_league.items():
        pids = [p for p, lg in pid_first_league.items() if lg == league_cn]
        per_league[league_cn] = TierStat(
            fixtures=stat.fixtures,
            fixtures_game_matched=stat.fixtures_game_matched,
            distinct_pids=len(pids),
            pids_linked=sum(1 for p in pids if p in linked_pids),
            pids_queued=sum(1 for p in pids if p in queued_pids),
            pids_dob_known=sum(1 for p in pids if p in pid_dobs),
            links_weak=sum(1 for p in pids if p in weak_pids),
        )
    tiers: dict[str, TierStat] = {}
    for league_cn, stat in per_league.items():
        tier = CN_LEAGUE_TIERS.get(league_cn, "other")
        base = tiers.setdefault(tier, TierStat())
        tiers[tier] = TierStat(
            fixtures=base.fixtures + stat.fixtures,
            fixtures_game_matched=base.fixtures_game_matched
            + stat.fixtures_game_matched,
            distinct_pids=base.distinct_pids + stat.distinct_pids,
            pids_linked=base.pids_linked + stat.pids_linked,
            pids_queued=base.pids_queued + stat.pids_queued,
            pids_dob_known=base.pids_dob_known + stat.pids_dob_known,
            links_weak=base.links_weak + stat.links_weak,
        )
    return BridgeAccount(tiers=tiers, leagues=per_league)


# --- 落库（研究库 v5；链接/队列 derive 全量替换，runs append-only） ---


def persist_bridge(
    conn: sqlite3.Connection, result: BridgeResult, *, parse_version: str
) -> int:
    """桥产物 → 研究库；返回 run id。"""
    now = utc_now_iso()
    conn.execute("DELETE FROM tm_player_links")
    conn.execute("DELETE FROM tm_player_bridge_queue")
    conn.execute("DELETE FROM tm_club_links")
    conn.execute("DELETE FROM tm_club_bridge_queue")
    conn.executemany(
        """
        INSERT INTO tm_player_links
            (srct_pid, tm_player_id, games, dob_verified, evidence,
             first_seen, last_seen, first_league_cn, parse_version, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                link.pid,
                link.tm_player_id,
                link.games,
                int(link.dob_verified),
                link.evidence,
                link.first_seen,
                link.last_seen,
                link.first_league_cn,
                parse_version,
                now,
            )
            for link in result.player_links
        ],
    )
    conn.executemany(
        """
        INSERT INTO tm_player_bridge_queue
            (srct_pid, reason, detail, parse_version, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (item.pid, item.reason, item.detail, parse_version, now)
            for item in result.player_queue
        ],
    )
    conn.executemany(
        """
        INSERT INTO tm_club_links
            (league_cn, club_cn, club_tm_id, club_tm_name, votes, method)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (
                link.league_cn,
                link.club_cn,
                link.club_tm_id,
                link.club_tm_name,
                link.votes,
                link.method,
            )
            for link in result.club_links
        ],
    )
    conn.executemany(
        """
        INSERT INTO tm_club_bridge_queue (league_cn, club_cn, reason, detail)
        VALUES (?, ?, ?, ?)
        """,
        [
            (item.league_cn, item.club_cn, item.reason, item.detail)
            for item in result.club_queue
        ],
    )
    cur = conn.execute(
        """
        INSERT INTO tm_player_bridge_runs
            (observed_at, parse_version, anchor_fixtures, account, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            now,
            parse_version,
            result.anchor_fixtures,
            result.account.as_json(),
            now,
        ),
    )
    if not cur.lastrowid:
        raise RuntimeError("tm_player_bridge_runs INSERT 未产生 rowid")
    conn.commit()
    return int(cur.lastrowid)


def sample_links(conn: sqlite3.Connection, *, limit: int = 10) -> list[dict[str, Any]]:
    """链接样例（锚核对用）：pid ↔ TM 名/DOB 并排（读走属主包）。"""
    rows = conn.execute(
        """
        SELECT l.srct_pid, l.tm_player_id, l.games, l.dob_verified,
               p.name AS tm_name, p.date_of_birth
        FROM tm_player_links l
        LEFT JOIN tm_snap_players p ON p.player_id = l.tm_player_id
        ORDER BY l.games DESC, l.srct_pid LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def latest_bridge_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """最近一次桥构建台账。"""
    return conn.execute(
        "SELECT * FROM tm_player_bridge_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()


# --- IO 装载（语料只读 / 研究库只读） ---


def _anchor_players(entries: Sequence[Mapping[str, Any]]) -> tuple[AnchorPlayer, ...]:
    """把 lineup JSON 数组转成 AnchorPlayer 元组（num 空/缺 → None）。"""
    return tuple(
        AnchorPlayer(
            pid=str(p.get("pid")),
            num=(str(p["num"]) if p.get("num") not in (None, "") else None),
            name_cn=str(p.get("name") or ""),
        )
        for p in entries
    )


def load_anchor_fixtures(corpus_root: Path) -> list[AnchorFixture]:
    """
    语料 → 锚场清单（只读）。

    fixture_universe（duckdb 视图）× match_detail 最新观测（bronze ndjson
    流式），全 XI 过滤（两侧 starters ≥ FULL_XI_SIZE）。研究 03 的
    38,765 场锚即此口径（sid 去重取最新观测后、universe 交集）。
    """
    detail_path = Path(corpus_root) / "bronze" / "srct" / "match_detail.ndjson.gz"
    con = duckdb.connect(
        str(Path(corpus_root) / "duckdb" / "corpus.duckdb"), read_only=True
    )
    try:
        universe = {
            str(row[0]): (str(row[1]), str(row[2])[:10], row[3], row[4])
            for row in con.execute(
                "SELECT sid, league, day, home_goals, away_goals FROM fixture_universe"
            ).fetchall()
        }
    finally:
        con.close()
    latest: dict[str, dict[str, Any]] = {}
    with gzip.open(detail_path, "rt", encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            sid = str(row.get("sid"))
            fetched = str(row.get("fetched_at") or "")
            if sid in latest and latest[sid]["fetched"] >= fetched:
                continue
            latest[sid] = {"fetched": fetched, "payload": row.get("payload") or {}}
    fixtures: list[AnchorFixture] = []
    for sid, meta in universe.items():
        entry = latest.get(sid)
        if entry is None:
            continue
        payload: dict[str, Any] = dict(entry["payload"])
        league_cn, day, home_goals, away_goals = meta
        lineup: dict[str, Any] = dict(payload.get("lineup") or {})
        meta_block: dict[str, Any] = dict(payload.get("meta") or {})
        home = _anchor_players(lineup.get("home_starters") or [])
        away = _anchor_players(lineup.get("away_starters") or [])
        if len(home) < FULL_XI_SIZE or len(away) < FULL_XI_SIZE:
            continue
        fixtures.append(
            AnchorFixture(
                sid=sid,
                league_cn=league_cn,
                day=day,
                home_goals=home_goals,
                away_goals=away_goals,
                home=AnchorSide(
                    club_cn=str(meta_block.get("home") or ""), players=home
                ),
                away=AnchorSide(
                    club_cn=str(meta_block.get("away") or ""), players=away
                ),
                events=tuple(payload.get("events") or []),
            )
        )
    return fixtures


def _to_int(value: object) -> int | None:
    """SQLite 亲和值 → int（'-' 占位/空/非数字 → None，诚实缺号）。"""
    if value in (None, "", "-"):
        return None
    try:
        return int(str(value))
    except ValueError:
        return None


def load_snap_games(conn: sqlite3.Connection) -> list[SnapGame]:
    """研究库 bronze → SnapGame 清单（含 starting_lineup 名单与 DOB 补全）。"""
    games = conn.execute(
        """
        SELECT game_id, competition_id, date, home_club_id, away_club_id,
               home_club_goals, away_club_goals
        FROM tm_snap_games
        """
    ).fetchall()
    dob_by_id = {
        int(r["player_id"]): r["date_of_birth"]
        for r in conn.execute(
            "SELECT player_id, date_of_birth FROM tm_snap_players"
        ).fetchall()
    }
    lineups: dict[int, dict[int, list[SnapPlayer]]] = defaultdict(
        lambda: defaultdict(list)
    )
    rows = conn.execute(
        """
        SELECT game_id, club_id, player_id, player_name, number
        FROM tm_snap_game_lineups
        WHERE type = 'starting_lineup' AND game_id IS NOT NULL
        """
    ).fetchall()
    for row in rows:
        number = _to_int(row["number"])
        lineups[int(row["game_id"])][int(row["club_id"])].append(
            SnapPlayer(
                player_id=int(row["player_id"]),
                number=number,
                name=str(row["player_name"] or ""),
                dob=dob_by_id.get(int(row["player_id"])),
            )
        )
    return [
        SnapGame(
            game_id=int(g["game_id"]),
            competition_id=str(g["competition_id"]),
            date=str(g["date"] or ""),
            home_club_id=int(g["home_club_id"] or 0),
            away_club_id=int(g["away_club_id"] or 0),
            home_club_goals=int(g["home_club_goals"] or 0),
            away_club_goals=int(g["away_club_goals"] or 0),
            lineups={
                club: tuple(players_)
                for club, players_ in lineups[int(g["game_id"])].items()
            },
        )
        for g in games
    ]


def load_club_names(conn: sqlite3.Connection) -> dict[int, str]:
    """快照 clubs 表 → club_id → 名（ClubLink 产物命名用）。"""
    return {
        int(row["club_id"]): str(row["name"] or "")
        for row in conn.execute("SELECT club_id, name FROM tm_snap_clubs")
    }


def run_bridge(
    conn: sqlite3.Connection, *, corpus_root: Path, parse_version: str = PARSE_VERSION
) -> tuple[BridgeResult, int]:
    """
    实跑编排：bronze 一致性闸（F1）→ 装载（语料只读）→ 桥 → 落库。

    闸拒绝混合面/未过台账的 bronze（逐表 commit 的中断残留），杜绝
    脏面建桥。
    """
    require_validated_bronze(conn)
    fixtures = load_anchor_fixtures(corpus_root)
    logger.info("anchor fixtures: {}", len(fixtures))
    games = load_snap_games(conn)
    logger.info("snap games: {}", len(games))
    result = build_bridge(fixtures, games, club_names=load_club_names(conn))
    run_id = persist_bridge(conn, result, parse_version=parse_version)
    return result, run_id


def verified_starters(
    conn: sqlite3.Connection, pids: list[str], at: str
) -> dict[str, str]:
    """Use only unambiguous date-of-birth links already known at roster capture."""
    if not pids or not table_exists(conn, "tm_player_links"):
        return {}
    rows = conn.execute(
        """
       SELECT srct_pid,tm_player_id FROM tm_player_links
       WHERE dob_verified=1 AND julianday(created_at)<=julianday(?)
        AND srct_pid IN (SELECT value FROM json_each(?))
    """,
        (at, json.dumps(pids)),
    ).fetchall()
    counts = Counter(str(row[1]) for row in rows)
    return {str(pid): f"tm:{tm}" for pid, tm in rows if counts[str(tm)] == 1}
