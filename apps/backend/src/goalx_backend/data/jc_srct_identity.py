"""
JC SP↔源T sid 历史身份对齐件（feature-mining 票 06；研究库面）。

JC 官方 SP 历史场（bronze jc/sp_history，十年 72K 场）× 源T
fixture_universe（49,239 场）的确定性身份桥——④赔率序列族跨源时序
拼接的最大缺口（research/02-inventory ③；主库 ``source_match_links``
仅前向，票 77/ADR-0012 是运行面「名字桥」先例，本票把同一身份机制
铺到历史全量面）。**只建面不建假设**：对齐件不产任何特征。

四步确定性键（禁自信合并：唯一命中才落链，多候选/零候选挂因队列）：

- ① ``name_day``（tier1）：主客全名 + 最后变价北京日精确——联赛门定向
  （JC 联赛受控词表折 CorpusScope 名）优先，全域唯一兜底（源T 联赛标签
  漂移时不丢唯一命中，``meta.league_free`` 留痕）；
- ② ``name_window``（tier2）：同键窗口 ``[last, last+7]`` 唯一——JC 停售
  ≈开球、变价末日可早于开球日（深夜场/无临场变价），真树实测同日命中
  9.7K、窗内位移再捕 11.1K，窗口方向安全（last>开球日零例）；
- ③ ``derive_*``（tier3）：联赛+窗口+**单侧全名精确唯一锚**推另一侧——
  变体侧双**当季**词典门（JC 名不在源T 候选行当季词典 且 候选源T 名
  不在 JC 当季词典——同季同名撞车=德比/双赛周真危险拦下，跨季名复用=
  改名收获合法场景放行，真树实测联赛级全季词典过度拦 1.8K 场）；
  对侧锚集须空或同场（互相拆台即弃）；
- ④ ``variant_*``（tier4）：JC teamId 锚定的变体组回放——③ 与①②链接
  收获 (JC teamId, JC 名)→源T 名 对（赞助冠名变更/系统性字面变体如
  赫塔费/赫塔菲、巴黎圣日尔曼/巴黎圣日耳曼的跨源异形），回放再走①②键。
  收获快照在回放前冻结（回放链接不反哺），单轮即定、序无关。

比分对账 = report-only 审计（非准入键）：JC ``sectionsNo999`` 终场比分 ×
源T goals 逐链标记 ``score_check``——JC 台账有未结算占位（0:0 簇）与改判
差异（判负改比分），不能作门；账面 per-tier mismatch 率是错链透镜。

挂因队列（miss 行带 cause，不硬凑）：

- ``league_absent``：受控词表内、源T 语料零行（瑞超——结构性缺口）；
- ``league_day_empty``：联赛在、窗内零场（源T 该比赛日洞）；
- ``name_unresolved``：窗内有候选但无确定性键命中（meta 留窗内候选）；
- ``ambiguous``：多候选（meta.candidates）。

口径细节：

- JC 侧无 kickoff（银面 137/71,521 才有）——时间信号=五玩法变价末日
  （max updateDate，北京日）；源T 侧 kickoff=北京 naive 墙钟日；
- JC 赛季轴 = 最后变价日 Jul→Jun 折 ``2016-17`` 形（与源T season 标签
  同形，夏令联赛亦然）；
- 同一源T sid 被 JC 多场认领（重售/改期双挂）合法保留双链（键按 JC 场
  唯一），账面 ``sids_multi_claimed`` 计数可见；
- CorpusScope 外联赛（日职/美职/巴甲等，JC 面 121 联赛的大头）不进桥面，
  物化报告 ``out_of_scope`` 计数——源T 语料本就无这些联赛。

增量纪律：输入指纹（bronze 文件锚、universe 行数+最大开球+廉价内容
摘要）不变 → 零动作零写入（noop）；变了 → 全量确定性重建（DELETE+
INSERT）——本面 ~3.3 万行、秒级重建，整面粒度换取重跑字节级一致
（流序确定，jc_silver 同则）。摘要兜 universe 就地值回填、摘要外深度
改写不在承诺内（``--full`` 兜底，票 05 同款边界）；bronze 缺席+旧面
非空 = degraded 不清面（空 face 重建清零旧面是红线）。写入口径：整跑
一事务（atomic），中途失败回滚旧面完整。

消费红线：链接仅研究库面，不回写主库 ``source_match_links``（那是运行
面前向链，ADR-0012 属主）；④⑦族读侧按 tier 自选信任度，score_check
mismatch 行慎用。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, cast

import duckdb
from loguru import logger

from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.db import atomic, utc_now_iso

DuckCon = duckdb.DuckDBPyConnection

#: 面版本戳（口径变更时递增，account 可查）
FACE_VERSION = "jc_srct_identity_v1"

#: bronze 数据集坐标（属主=data/ingest/jc.py；本模块不 import ingest——
#: importlinter 分层契约，leagues.py 同款注释先例）
JC_PROVIDER = "jc"
JC_SP_DATASET = "sp_history"

#: JC 联赛名（leagueAbbName）→ CorpusScope 源T联赛名受控词表。
#: 真树全量分布实测（72,119 场 121 联赛）：scope 内 15 项目标全部直名，
#: 仅欧冠/欧罗巴两个跨源词形差一字；词表目标域 ⊆ CORPUS_SCOPE_LEAGUES
#: 由单测钉住。JC 不售卖的 scope 联赛（土超）留映射、零行无害。
JC_LEAGUE_TO_SCOPE: dict[str, str] = {
    "英超": "英超",
    "英冠": "英冠",
    "西甲": "西甲",
    "德甲": "德甲",
    "意甲": "意甲",
    "法甲": "法甲",
    "荷甲": "荷甲",
    "葡超": "葡超",
    "土超": "土超",
    "比甲": "比甲",
    "苏超": "苏超",
    "瑞超": "瑞超",
    "挪超": "挪超",
    "欧冠": "欧冠杯",
    "欧罗巴": "欧罗巴杯",
}

#: 窗口键上界（天）：变价末日 → 开球日最大位移（真树实测位移>2 天的
#: 改期场存在、>7 天零例；宽窗由「窗内唯一」门兜底歧义）
WINDOW_MAX_DRIFT_DAYS = 7

#: 最后变价日提取的玩法清单（bronze oddsHistory 五玩法全量；银面只物化
#: 前三——日期信号取全量面）
_PLAYTYPE_LISTS = ("hadList", "hhadList", "ttgList", "crsList", "hafuList")

STATUS_LINKED = "linked"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_MISS = "miss"

CAUSE_AMBIGUOUS = "ambiguous_candidates"
CAUSE_LEAGUE_ABSENT = "league_absent"
CAUSE_LEAGUE_DAY_EMPTY = "league_day_empty"
CAUSE_NAME_UNRESOLVED = "name_unresolved"

METHOD_NAME_DAY = "name_day"
METHOD_NAME_WINDOW = "name_window"
METHOD_DERIVE_HOME = "derive_home_exact"
METHOD_DERIVE_AWAY = "derive_away_exact"
METHOD_VARIANT_DAY = "variant_day"
METHOD_VARIANT_WINDOW = "variant_window"

_TIER_BY_METHOD: dict[str, str] = {
    METHOD_NAME_DAY: "tier1",
    METHOD_NAME_WINDOW: "tier2",
    METHOD_DERIVE_HOME: "tier3",
    METHOD_DERIVE_AWAY: "tier3",
    METHOD_VARIANT_DAY: "tier4",
    METHOD_VARIANT_WINDOW: "tier4",
}

_TIER_ORDER = ("tier1", "tier2", "tier3", "tier4")

#: 跨年赛季分界月（Jul→Jun；欧洲轴口径，夏令联赛源T 同用跨年标签）
_SEASON_START_MONTH = 7


def season_of(day: str) -> str:
    """北京日 → 跨年赛季码（Jul→Jun；与源T season 标签同形）。"""
    year, month = int(day[:4]), int(day[5:7])
    start = year if month >= _SEASON_START_MONTH else year - 1
    return f"{start}-{(start + 1) % 100:02d}"


@dataclass(frozen=True)
class UniverseMatch:
    """fixture_universe 映射投影行（桥的地基行）。"""

    sid: str
    league: str
    home: str
    away: str
    season: str
    kickoff_day: str | None  # 北京 naive 墙钟日（ISO）；缺行不参与桥
    home_goals: int | None
    away_goals: int | None


@dataclass(frozen=True)
class JcMatch:
    """bronze jc/sp_history latest-per-matchId 身份投影行。"""

    match_id: str
    league_jc: str
    league_srct: str  # JC_LEAGUE_TO_SCOPE 折后
    home: str
    away: str
    home_team_id: int
    away_team_id: int
    last_change: str  # 五玩法变价末日（北京日 ISO）
    season: str
    score: str | None  # sectionsNo999（report-only 审计）
    is_cancel: int


class UniverseIndex:
    """fixture_universe 全量内存索引（五万行级；确定性键解析）。"""

    def __init__(self) -> None:
        self.by_sid: dict[str, UniverseMatch] = {}
        self.by_pair_day: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day_home: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day_away: dict[tuple[str, str, str], list[str]] = {}
        self.by_lg_day: dict[tuple[str, str], set[str]] = {}
        self.leagues_present: set[str] = set()
        # (联赛, 赛季) 名词典——derive 门用**当季**口径：同季同名撞车是
        # 德比/双赛周的真危险；跨季名复用是改名收获的合法场景（源T 改名
        # 后 JC 旧名在别季存在不该拦），联赛级全季词典会过度拦截
        self.league_season_names: dict[tuple[str, str], set[str]] = {}

    @classmethod
    def build(cls, rows: Iterator[UniverseMatch]) -> UniverseIndex:
        """Build the index; duplicate sids keep the first row（silver 唯一键）。"""
        index = cls()
        for row in rows:
            index.by_sid.setdefault(row.sid, row)
            index.leagues_present.add(row.league)
            if row.kickoff_day is None:
                continue  # 开球缺行不参与键（历史浅层场）
            index.by_pair_day.setdefault(
                (row.home, row.away, row.kickoff_day), []
            ).append(row.sid)
            index.by_lg_day_home.setdefault(
                (row.league, row.kickoff_day, row.home), []
            ).append(row.sid)
            index.by_lg_day_away.setdefault(
                (row.league, row.kickoff_day, row.away), []
            ).append(row.sid)
            index.by_lg_day.setdefault((row.league, row.kickoff_day), set()).add(
                row.sid
            )
            names = index.league_season_names.setdefault(
                (row.league, row.season), set()
            )
            names.add(row.home)
            names.add(row.away)
        return index

    def pair_hits(self, home: str, away: str, days: tuple[str, ...]) -> list[str]:
        """(主,客) 对在给定日集内的全部 sid（跨日聚合，调用方裁唯一性）。"""
        return [
            sid for day in days for sid in self.by_pair_day.get((home, away, day), [])
        ]

    def anchor_hits(
        self, league: str, days: tuple[str, ...], *, home: str, away: str
    ) -> tuple[list[str], list[str]]:
        """单侧全名精确锚：联赛×日集×主名 / ×客名 的 sid 清单。"""
        home_hits = [
            sid
            for day in days
            for sid in self.by_lg_day_home.get((league, day, home), [])
        ]
        away_hits = [
            sid
            for day in days
            for sid in self.by_lg_day_away.get((league, day, away), [])
        ]
        return home_hits, away_hits

    def league_window_sids(self, league: str, days: tuple[str, ...]) -> list[str]:
        """联赛×日集内全部 sid（name_unresolved 挂因的窗内候选上下文）。"""
        out: set[str] = set()
        for day in days:
            out.update(self.by_lg_day.get((league, day), ()))
        return sorted(out)


def load_universe(duck_con: DuckCon) -> Iterator[UniverseMatch]:
    """fixture_universe → 桥投影行（kickoff=北京 naive 墙钟）。"""
    rows = duck_con.execute(
        """
        SELECT sid, league, kickoff, home, away, season, home_goals, away_goals
        FROM fixture_universe
        """
    ).fetchall()
    for sid, league, kickoff, home, away, season, hg, ag in rows:
        yield UniverseMatch(
            sid=str(sid),
            league=str(league),
            home=str(home),
            away=str(away),
            season=str(season),
            kickoff_day=kickoff.date().isoformat() if kickoff is not None else None,
            home_goals=None if hg is None else int(hg),
            away_goals=None if ag is None else int(ag),
        )


def _window_days(last_change: str) -> tuple[str, ...]:
    """[last, last+N] 北京日集（窗口方向：停售≤开球，真树零反向例）。"""
    start = date.fromisoformat(last_change)
    return tuple(
        (start + timedelta(days=offset)).isoformat()
        for offset in range(WINDOW_MAX_DRIFT_DAYS + 1)
    )


def _as_dict(value: object) -> dict[str, object]:
    """Bronze 嵌套值窄化（非 dict 视为空——防御坏行，jc ingest 同则）。"""
    if isinstance(value, dict):
        return cast("dict[str, object]", value)
    return {}


def _get_str(holder: dict[str, object], key: str) -> str:
    """嵌套字段 → str（None/缺省 → 空串）。"""
    value = holder.get(key)
    return value if isinstance(value, str) else ""


def _last_change_date(odds_history: dict[str, object]) -> str | None:
    """五玩法变价末日（updateDate）；全空（无竞彩数据面）返回 None。"""
    dates: list[str] = []
    for playtype in _PLAYTYPE_LISTS:
        rows = odds_history.get(playtype)
        if not isinstance(rows, list):
            continue
        for item in cast("list[object]", rows):
            row = _as_dict(item)
            day = row.get("updateDate")
            if isinstance(day, str) and day:
                dates.append(day)
    return max(dates) if dates else None


@dataclass(frozen=True)
class JcFaceLoad:
    """一次 bronze jc 身份面装载的结果（jc_rows 报告口径）。"""

    face: list[JcMatch]
    bronze_sids: int  # latest-per-matchId 去重后的场数
    out_of_scope: int  # CorpusScope 外联赛（不进桥面）
    skipped: int  # 无 oddsHistory/无变价日/缺队 id 的跳过行


def load_jc_face(store: CorpusStore) -> JcFaceLoad:
    """
    Bronze jc/sp_history → scope 内身份投影行（latest-per-matchId）。

    latest 规则=文件后行胜出（append-only，jc_silver 同则）。走
    ``iter_bronze_lines`` 流式而非 ``read_bronze``——bronze 追加是逐行
    member（append_bronze 每批起 gzip member，真树实测 74K member），
    ``gzip.decompress`` 全缓冲多 member 路径在 py3.13 下近平方慢
    （真树实测 >6 分钟 vs 流式 3 秒），流式且内存有界。
    """
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(JC_PROVIDER, JC_SP_DATASET):
        parsed: object = json.loads(line)
        if isinstance(parsed, dict):
            row = cast("dict[str, object]", parsed)
            sid = _get_str(row, "sid")
            if sid:
                latest[sid] = row  # 后行胜出
    face: list[JcMatch] = []
    out_of_scope = 0
    skipped = 0
    for match_id in sorted(latest):
        payload = _as_dict(latest[match_id].get("payload"))
        odds = _as_dict(payload.get("oddsHistory"))
        if not odds:
            skipped += 1
            continue
        league_jc = _get_str(odds, "leagueAbbName")
        scope = JC_LEAGUE_TO_SCOPE.get(league_jc)
        if scope is None:
            out_of_scope += 1
            continue
        last = _last_change_date(odds)
        if last is None:
            skipped += 1
            continue
        home_id = odds.get("homeTeamId")
        away_id = odds.get("awayTeamId")
        if not isinstance(home_id, int) or not isinstance(away_id, int):
            skipped += 1
            continue
        cancel = payload.get("isCancel")
        face.append(
            JcMatch(
                match_id=match_id,
                league_jc=league_jc,
                league_srct=scope,
                home=_get_str(odds, "homeTeamAllName"),
                away=_get_str(odds, "awayTeamAllName"),
                home_team_id=home_id,
                away_team_id=away_id,
                last_change=last,
                season=season_of(last),
                score=(_get_str(payload, "sectionsNo999").strip() or None),
                is_cancel=cancel if isinstance(cancel, int) else 0,
            )
        )
    return JcFaceLoad(
        face=face, bronze_sids=len(latest), out_of_scope=out_of_scope, skipped=skipped
    )


@dataclass
class LinkOutcome:
    """单场解析结果（linked 带方法；ambiguous 带候选；miss 带挂因）。"""

    status: str
    sid: str | None = None
    method: str | None = None
    candidates: tuple[str, ...] = ()
    cause: str | None = None
    context: tuple[str, ...] = ()
    meta_extra: dict[str, Any] = field(default_factory=dict)


class _Resolver:
    """四步键解析器（序无关：pass1 → derive → 收获快照 → variant 回放）。"""

    def __init__(
        self, index: UniverseIndex, jc_lexicon: dict[tuple[str, str], set[str]]
    ) -> None:
        self._index = index
        self._jc_lexicon = jc_lexicon  # (源T 联赛, 赛季) → JC 当季名词典（derive 门）
        self._harvest: dict[int, dict[str, set[str]]] = {}
        self._harvest_via: dict[tuple[int, str, str], set[str]] = {}

    # -- harvest -----------------------------------------------------------

    def note_link(self, match: JcMatch, sid: str, method: str) -> None:
        """链接收获变体对（JC teamId 锚定；供回放与词典件）。"""
        target = self._index.by_sid.get(sid)
        if target is None:
            return
        for team_id, jc_name, srct_name in (
            (match.home_team_id, match.home, target.home),
            (match.away_team_id, match.away, target.away),
        ):
            bucket = self._harvest.setdefault(team_id, {}).setdefault(jc_name, set())
            bucket.add(srct_name)
            self._harvest_via.setdefault((team_id, jc_name, srct_name), set()).add(
                method
            )

    def variants_snapshot(self) -> dict[int, dict[str, set[str]]]:
        """回放用收获快照（derive 后冻结——回放链接不反哺，序无关）。"""
        return {
            team_id: {name: set(names) for name, names in by_name.items()}
            for team_id, by_name in self._harvest.items()
        }

    def variants_rows(self) -> list[tuple[int, str, str, str]]:
        """词典件行（jc 名≠源T 名才入档；确定性排序）。"""
        return sorted(
            (team_id, jc_name, srct_name, ",".join(sorted(methods)))
            for (team_id, jc_name, srct_name), methods in self._harvest_via.items()
            if jc_name != srct_name
        )

    # -- 四步键 ------------------------------------------------------------

    def resolve(self, match: JcMatch) -> LinkOutcome:
        """①② 名字键（日优先、窗内位移；联赛门定向、全域唯一兜底）。"""
        index = self._index
        day = (match.last_change,)
        for days, method in (
            (day, METHOD_NAME_DAY),
            (_window_days(match.last_change), METHOD_NAME_WINDOW),
        ):
            hits = index.pair_hits(match.home, match.away, days)
            if not hits:
                continue
            scoped = [
                sid for sid in hits if index.by_sid[sid].league == match.league_srct
            ]
            if len(scoped) == 1:
                return LinkOutcome(STATUS_LINKED, sid=scoped[0], method=method)
            if len(hits) == 1:
                return LinkOutcome(
                    STATUS_LINKED,
                    sid=hits[0],
                    method=method,
                    meta_extra={"league_free": True},
                )
            return LinkOutcome(
                STATUS_AMBIGUOUS,
                candidates=tuple(sorted(set(hits))),
                cause=CAUSE_AMBIGUOUS,
            )
        return LinkOutcome(STATUS_MISS)

    def derive(self, match: JcMatch) -> LinkOutcome:
        """
        ③ 单侧锚推导：联赛+窗口+单侧全名精确唯一，变体侧双**当季**词典门。

        源T 词典取候选行自身赛季、JC 词典取 JC 场赛季——同季同名撞车
        （德比/双赛周）拦下，跨季名复用（改名收获的合法场景）放行；
        对侧锚集须空或同场（互相拆台即弃）。
        """
        index = self._index
        days = _window_days(match.last_change)
        home_hits, away_hits = index.anchor_hits(
            match.league_srct, days, home=match.home, away=match.away
        )
        jc_lex = self._jc_lexicon.get((match.league_srct, match.season), set())
        if len(set(home_hits)) == 1:
            cand = home_hits[0]
            target = index.by_sid[cand]
            srct_lex = index.league_season_names.get(
                (match.league_srct, target.season), set()
            )
            if (
                target.away != match.away
                and match.away not in srct_lex
                and target.away not in jc_lex
                and set(away_hits) <= {cand}
            ):
                return self._derived(match, cand, METHOD_DERIVE_HOME, "away")
        if len(set(away_hits)) == 1:
            cand = away_hits[0]
            target = index.by_sid[cand]
            srct_lex = index.league_season_names.get(
                (match.league_srct, target.season), set()
            )
            if (
                target.home != match.home
                and match.home not in srct_lex
                and target.home not in jc_lex
                and set(home_hits) <= {cand}
            ):
                return self._derived(match, cand, METHOD_DERIVE_AWAY, "home")
        return LinkOutcome(STATUS_MISS)

    def _derived(
        self, match: JcMatch, cand: str, method: str, variant_side: str
    ) -> LinkOutcome:
        target = self._index.by_sid[cand]
        extra: dict[str, Any] = {
            "anchored": "home" if method == METHOD_DERIVE_HOME else "away"
        }
        if variant_side == "away":
            extra["away_variant"] = [match.away, target.away]
        else:
            extra["home_variant"] = [match.home, target.home]
        return LinkOutcome(STATUS_LINKED, sid=cand, method=method, meta_extra=extra)

    def replay(
        self, match: JcMatch, harvest: dict[int, dict[str, set[str]]]
    ) -> LinkOutcome:
        """④ 变体组回放：JC teamId 变体对 × ①② 同款名字键。"""
        home_names = {
            match.home,
            *harvest.get(match.home_team_id, {}).get(match.home, set()),
        }
        away_names = {
            match.away,
            *harvest.get(match.away_team_id, {}).get(match.away, set()),
        }
        day = (match.last_change,)
        for days, method in (
            (day, METHOD_VARIANT_DAY),
            (_window_days(match.last_change), METHOD_VARIANT_WINDOW),
        ):
            hits = {
                sid
                for home in sorted(home_names)
                for away in sorted(away_names)
                for sid in self._index.pair_hits(home, away, days)
            }
            if len(hits) == 1:
                return LinkOutcome(STATUS_LINKED, sid=next(iter(hits)), method=method)
            if len(hits) > 1:
                return LinkOutcome(
                    STATUS_AMBIGUOUS,
                    candidates=tuple(sorted(hits)),
                    cause=CAUSE_AMBIGUOUS,
                )
        return LinkOutcome(STATUS_MISS)


def _score_check(match: JcMatch, target: UniverseMatch) -> str:
    """比分对账（report-only）：JC sectionsNo999 × 源T goals。"""
    if not match.score or ":" not in match.score:
        return "unavailable"
    if target.home_goals is None or target.away_goals is None:
        return "unavailable"
    try:
        jc_home, jc_away = (int(part) for part in match.score.split(":")[:2])
    except ValueError:
        return "unavailable"
    return (
        "ok"
        if (jc_home, jc_away) == (target.home_goals, target.away_goals)
        else "mismatch"
    )


def _face_row(
    match: JcMatch,
    index: UniverseIndex,
    outcome: LinkOutcome,
    built_at: str,
) -> tuple[Any, ...]:
    """解析结果 → 表行（含挂因裁定的收尾分支）。"""
    target = index.by_sid.get(outcome.sid or "") if outcome.sid else None
    meta: dict[str, Any] = {"method": outcome.method} if outcome.method else {}
    meta.update(outcome.meta_extra)
    status = outcome.status
    cause = outcome.cause
    if status == STATUS_LINKED and target is not None and outcome.method is not None:
        meta.pop("method", None)  # method 已有专列，meta 不重复
        if match.is_cancel:
            meta["is_cancel"] = match.is_cancel
        score_check: str | None = _score_check(match, target)
    else:
        score_check = None
        if status == STATUS_MISS:
            days = _window_days(match.last_change)
            if match.league_srct not in index.leagues_present:
                cause = CAUSE_LEAGUE_ABSENT
            else:
                context = index.league_window_sids(match.league_srct, days)
                cause = CAUSE_LEAGUE_DAY_EMPTY if not context else CAUSE_NAME_UNRESOLVED
                if context:
                    meta["context_candidates"] = context
        elif status == STATUS_AMBIGUOUS:
            meta["candidates"] = list(outcome.candidates)
    return (
        match.match_id,
        outcome.sid,
        match.league_jc,
        target.league if target is not None else match.league_srct,
        match.season,
        match.home,
        match.away,
        target.home if target else None,
        target.away if target else None,
        match.last_change,
        target.kickoff_day if target else None,
        outcome.method,
        _TIER_BY_METHOD.get(outcome.method or ""),
        status,
        cause,
        score_check,
        json.dumps(meta, ensure_ascii=False),
        built_at,
    )


def _universe_digest(rows: list[UniverseMatch]) -> dict[str, int]:
    """
    Universe 廉价内容摘要（F1）：goals 和 + 队名长度和 + 开球日数值和。

    行数+最大开球不动的**就地值回填**（赛果补齐/队名改写/开球日校正）
    由此兜住——score_check 不再陈旧。摘要外的深度改写仍不在增量承诺内
    （哈希碰撞性摘要非全量校验），``--full`` 全量重建兜底（票 05 同款
    增量边界声明）。
    """
    goals = 0
    name_chars = 0
    kickoff_sum = 0
    for row in rows:
        for goals_value in (row.home_goals, row.away_goals):
            if goals_value is not None:
                goals += goals_value
        name_chars += len(row.home) + len(row.away)
        if row.kickoff_day is not None:
            kickoff_sum += int(row.kickoff_day.replace("-", ""))
    return {
        "goals": goals,
        "name_chars": name_chars,
        "kickoff_sum": kickoff_sum,
    }


def _input_fingerprint(
    store: CorpusStore, universe: list[UniverseMatch], max_kickoff: str | None
) -> str:
    """
    增量水位输入指纹（bronze 文件锚+universe 行数/最大开球/内容摘要）。

    bronze 锚=size:mtime（append 任何批次必变，票 04 信封缓存同锚）；
    不数行——数行须全量解析（流式也要 3 秒），锚已足证「输入未变」。
    """
    return json.dumps(
        {
            "face_version": FACE_VERSION,
            "bronze_anchor": store.bronze_anchor(JC_PROVIDER, JC_SP_DATASET),
            "universe_rows": len(universe),
            "universe_max_kickoff": max_kickoff,
            "universe_digest": _universe_digest(universe),
        },
        sort_keys=True,
    )


def _max_kickoff(duck_con: DuckCon) -> str | None:
    row = duck_con.execute("SELECT max(kickoff) FROM fixture_universe").fetchone()
    value = row[0] if row else None
    return value.date().isoformat() if value is not None else None


def _noop_report(
    rconn: sqlite3.Connection, fingerprint: str, built_at: str
) -> dict[str, Any] | None:
    """输入指纹未变 → 复读上次 stats（mode=noop）并只翻新 last_run_at。"""
    state = rconn.execute(
        "SELECT input_fingerprint FROM jc_srct_identity_state WHERE id = 1"
    ).fetchone()
    if state is None or str(state["input_fingerprint"]) != fingerprint:
        return None
    stats = json.loads(
        str(
            rconn.execute(
                "SELECT stats FROM jc_srct_identity_state WHERE id = 1"
            ).fetchone()["stats"]
        )
    )
    stats["mode"] = "noop"
    rconn.execute(
        """
        UPDATE jc_srct_identity_state SET last_run_at = ?
        WHERE id = 1
        """,
        (built_at,),
    )
    rconn.commit()
    return stats


def _resolve_all(resolver: _Resolver, face: list[JcMatch]) -> dict[str, LinkOutcome]:
    """
    四步键全量解析（序无关）：①②名字键 → ③单侧锚 → 收获快照 → ④回放。

    ③的收获在④前冻结——回放链接不反哺变体组，单轮即定。
    """
    outcomes: dict[str, LinkOutcome] = {}
    for match in face:  # face 已按 match_id 排序（确定性）
        outcome = resolver.resolve(match)
        if outcome.status == STATUS_LINKED:
            resolver.note_link(match, outcome.sid or "", outcome.method or "")
        outcomes[match.match_id] = outcome
    for match in face:
        outcome = outcomes[match.match_id]
        if outcome.status != STATUS_MISS:
            continue
        derived = resolver.derive(match)
        if derived.status == STATUS_LINKED:
            resolver.note_link(match, derived.sid or "", derived.method or "")
        outcomes[match.match_id] = derived if derived.status != STATUS_MISS else outcome
    snapshot = resolver.variants_snapshot()
    for match in face:
        outcome = outcomes[match.match_id]
        if outcome.status != STATUS_MISS:
            continue
        replayed = resolver.replay(match, snapshot)
        if replayed.status == STATUS_LINKED:
            # 回放链接不反哺变体组（快照已冻结=序无关），但其所证实的
            # 变体对入词典件（replay 命中对的对侧可能是未收获新对）
            resolver.note_link(match, replayed.sid or "", replayed.method or "")
        outcomes[match.match_id] = replayed
    return outcomes


def materialize_jc_srct_identity(
    rconn: sqlite3.Connection,
    store: CorpusStore,
    duck_con: DuckCon | None,
    *,
    now: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """
    物化 JC↔源T 历史身份对齐件（研究库 ``jc_srct_identity`` 三表）。

    输入指纹不变 → noop 零写入；变化（或 ``force``）→ 全量确定性重建
    （整跑一事务）。duck 桥缺席 = degraded 零动作不清旧面（票 05 同则）。
    返回报告 dict（CLI/测试消费）。

    增量边界声明（F1/F2，票 05 同款）：

    - universe 就地值回填（行数+最大开球不动）由指纹内的**廉价内容摘要**
      （goals 和/队名长度和/开球日数值和）兜住；摘要外的深度改写不在
      增量承诺内（摘要可碰撞、非全量校验），``force``/``--full`` 全量
      重建兜底；
    - bronze 文件缺席/stat 瞬时失败 → 锚空串：旧面非空时 degraded 零动作
      **不清旧面**（空 face 全量重建会把 3.3 万行真面清零——F2 红线）；
      首跑（旧面空）照常建空面（诚实零行）。
    """
    built_at = now or utc_now_iso()
    if duck_con is None:
        return {
            "face_version": FACE_VERSION,
            "mode": "degraded",
            "degraded": "duck_con unavailable",
            "built_at": built_at,
        }
    universe = list(load_universe(duck_con))
    index = UniverseIndex.build(iter(universe))
    anchor = store.bronze_anchor(JC_PROVIDER, JC_SP_DATASET)
    if (
        not anchor
        and rconn.execute(
            "SELECT EXISTS (SELECT 1 FROM jc_srct_identity) AS has_rows"
        ).fetchone()["has_rows"]
    ):
        return {
            "face_version": FACE_VERSION,
            "mode": "degraded",
            "degraded": "bronze missing (anchor empty) with existing face",
            "built_at": built_at,
        }
    fingerprint = _input_fingerprint(store, universe, _max_kickoff(duck_con))
    if not force:
        noop = _noop_report(rconn, fingerprint, built_at)
        if noop is not None:
            return noop

    load = load_jc_face(store)
    face = load.face
    jc_lexicon: dict[tuple[str, str], set[str]] = {}
    for match in face:
        names = jc_lexicon.setdefault((match.league_srct, match.season), set())
        names.add(match.home)
        names.add(match.away)

    resolver = _Resolver(index, jc_lexicon)
    outcomes = _resolve_all(resolver, face)

    payload = [
        _face_row(match, index, outcomes[match.match_id], built_at) for match in face
    ]
    variants = resolver.variants_rows()
    with atomic(rconn):
        rconn.execute("DELETE FROM jc_srct_identity")
        rconn.execute("DELETE FROM jc_srct_name_variants")
        rconn.executemany(
            """
            INSERT INTO jc_srct_identity (
                jc_match_id, sid, league_jc, league_srct, season,
                home_jc, away_jc, home_srct, away_srct,
                last_change_date, kickoff_date, method, tier, status, cause,
                score_check, meta, built_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        rconn.executemany(
            """
            INSERT INTO jc_srct_name_variants (
                jc_team_id, jc_name, srct_name, via_methods, built_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (team_id, jc_name, srct_name, via, built_at)
                for team_id, jc_name, srct_name, via in variants
            ],
        )
        report = alignment_account(rconn)
        report.update(
            {
                "face_version": FACE_VERSION,
                "mode": "build",
                "jc_rows": {
                    "bronze_matches": load.bronze_sids,
                    "in_scope": len(face),
                    "out_of_scope": load.out_of_scope,
                    "skipped": load.skipped,
                },
                "variants": len(variants),
                "built_at": built_at,
            }
        )
        stats_json = json.dumps(report, ensure_ascii=False)
        rconn.execute(
            """
            INSERT INTO jc_srct_identity_state (
                id, input_fingerprint, last_run_at, last_build_at, stats)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                input_fingerprint = excluded.input_fingerprint,
                last_run_at = excluded.last_run_at,
                last_build_at = excluded.last_build_at,
                stats = excluded.stats
            """,
            (fingerprint, built_at, built_at, stats_json),
        )
    logger.info(
        "jc-srct-identity 重建：{} 场（链 {} / 歧义 {} / 挂 {}），tier1 占比 {}",
        len(face),
        report["linked"],
        report["ambiguous"],
        report["miss"],
        report.get("tier1_share"),
    )
    return report


def _empty_bucket() -> dict[str, Any]:
    """季/联赛聚合桶的零值形态（tiers 全 tier 归零）。"""
    return {
        "total": 0,
        "linked": 0,
        "ambiguous": 0,
        "miss": 0,
        "tiers": dict.fromkeys(_TIER_ORDER, 0),
        "tier1_share": None,
        "aligned_rate": 0.0,
    }


def _bump_row(
    buckets: list[dict[str, Any]],
    lbucket: dict[str, int],
    row: sqlite3.Row,
    sid_claims: dict[str, int],
    score_audit: dict[str, int],
) -> None:
    """单行入账：主账+季桶同加，联赛桶四计数，linked 另记 tier/比分/认领。"""
    status = str(row["status"])
    for bucket in buckets:
        bucket["total"] += 1
    lbucket["total"] += 1
    if status == STATUS_LINKED:
        for bucket in buckets:
            bucket["linked"] += 1
            if row["tier"] in bucket["tiers"]:
                bucket["tiers"][row["tier"]] += 1
        lbucket["linked"] += 1
        if row["score_check"] in score_audit:
            score_audit[row["score_check"]] += 1
        sid = row["sid"]
        if sid:
            sid_claims[sid] = sid_claims.get(sid, 0) + 1
    elif status == STATUS_AMBIGUOUS:
        for bucket in buckets:
            bucket["ambiguous"] += 1
        lbucket["ambiguous"] += 1
    else:
        for bucket in buckets:
            bucket["miss"] += 1
        lbucket["miss"] += 1


def _finalize_bucket(bucket: dict[str, Any]) -> None:
    """桶收尾：对齐率 + tier1 占比（零链桶保持 None）。"""
    if bucket["total"]:
        bucket["aligned_rate"] = round(bucket["linked"] / bucket["total"], 4)
    if bucket["linked"]:
        bucket["tier1_share"] = round(bucket["tiers"]["tier1"] / bucket["linked"], 4)


def alignment_account(rconn: sqlite3.Connection) -> dict[str, Any]:
    """
    对齐率账（验收面）：按季覆盖率 + tier1 占比 + 挂因/比分/多认领审计。

    只读研究库面；面空 = 从未跑过（``sync_pending`` 诚实计数，不伪装
    通过）。只报数不裁决——缺口单列不藏。
    """
    rows = rconn.execute(
        """
        SELECT season, league_jc, status, cause, tier, score_check, sid
        FROM jc_srct_identity
        """
    ).fetchall()
    total = len(rows)
    account: dict[str, Any] = {
        "face_version": FACE_VERSION,
        **_empty_bucket(),
        "causes": {},
        "per_season": {},
        "per_league": {},
        "score_audit": {"ok": 0, "mismatch": 0, "unavailable": 0},
        "sids_multi_claimed": 0,
        "sync_pending": total == 0,
    }
    if total == 0:
        return account
    season_agg: dict[str, dict[str, Any]] = {}
    league_agg: dict[str, dict[str, int]] = {}
    sid_claims: dict[str, int] = {}
    for row in rows:
        bucket = season_agg.setdefault(row["season"], _empty_bucket())
        lbucket = league_agg.setdefault(
            row["league_jc"], {"total": 0, "linked": 0, "ambiguous": 0, "miss": 0}
        )
        _bump_row([account, bucket], lbucket, row, sid_claims, account["score_audit"])
        cause = row["cause"]
        if cause:
            account["causes"][cause] = account["causes"].get(cause, 0) + 1
    _finalize_bucket(account)
    for season, bucket in season_agg.items():
        _finalize_bucket(bucket)
        account["per_season"][season] = bucket
    account["per_league"] = {
        league: dict(sorted(bucket.items()))
        for league, bucket in sorted(league_agg.items())
    }
    account["sids_multi_claimed"] = sum(1 for n in sid_claims.values() if n > 1)
    return account


__all__ = [
    "FACE_VERSION",
    "JC_LEAGUE_TO_SCOPE",
    "WINDOW_MAX_DRIFT_DAYS",
    "JcMatch",
    "LinkOutcome",
    "UniverseIndex",
    "UniverseMatch",
    "alignment_account",
    "load_jc_face",
    "load_universe",
    "materialize_jc_srct_identity",
    "season_of",
]
