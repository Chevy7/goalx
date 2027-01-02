"""
跨源实体映射层（票 77）：运行面 fixture ↔ 源侧场次 id 的物化 join。

定则 1（映射确定性键）由雏形转正——场次匹配两步确定性键（票 75 收敛）：

- ① 主客中文队名 + 北京日期 精确；
- ② 兜底 kickoff 时刻（北京 naive）精确 + 主队名精确（解命名变体）；
- 变体组形态（``resolve_variants``）：canonical 名 + team_aliases 的
  srct/manual 别名逐一参与上述两步（真树点测发现竞彩/源T 系统性命名
  变体如「赫塔费/赫塔菲」，单名形态对其结构性卡死）——仍是确定性
  精确串匹配，命中路径记 meta provenance；
- 唯一命中才落链；多候选记 ``ambiguous``（候选进 meta，人工裁决后
  ``manual`` 覆写）；零命中不落行——禁自信合并。

比票 75 查询期兜底更严：兜底 SQL 对多命中静默取 ORDER BY sid 首行
（对账场景可接受），物化层多候选一律不硬配（错配污染对账/结算全链）。

- ``source_match_links``（v23）：fixture_id ↔ source_match_id 物化，
  一源一行；``method`` 记录命中路径（provenance）；manual 行永不被
  自动同步覆写；同步不再解析的历史链撤除（镜像真值）。
- 当期在售面（odds-read-switch 票 01）：universe 未锚定的在售场由
  当期班 ``srct_shift_matches``（live 行）兜底解析——universe 优先、
  live 只救零命中；live 命中另加开球硬门（±10min，越界不入链），
  ``meta.origin="live_shift"`` 区分；universe 次日锚定后同链重解析，
  origin 随之洗掉（链已获历史面独立复核，非 bug）。
- kickoff canonical=源T：已链场次 ``fixtures.kickoff_utc`` 向
  fixture_universe 对齐——≤12h 漂移自动校准（meta 留前值档案），
  超限只标记不硬改（改期/错链进人工队列）。
- team_aliases 补源行归 modelling（ADR-0008 属主红线）：本模块只产出
  ``(team_id, 源T队名)`` 对（``MappingSyncStats.srct_alias_pairs``），
  由编排层（tasks）交给 ``team_align.record_srct_aliases`` 落库。
- audit：源×联赛分桶的未映射/歧义率报告（起步门：tier1 未映射 <2%）。

身份读取边界（srct-identity-followup 批 1，v73）：

- **确认四态**（``srct_identity``）：``confirmed`` / ``candidate`` /
  ``rejected`` / ``ambiguous``（另有 ``unlinked``=无链行）。确认只认**双方
  球队身份**：双侧名直链（字面名或人工裁决别名）+ 同日 = ``primary_key``
  立即确认；``manual`` 恒确认；单侧 ``kickoff_exact`` 只是**候选**——只供
  取证，只能由后到的双侧证据（真实对阵行出现、人工别名）或人工链确认。
- **比分不确认身份**：独立来源的赛果（体彩官方完场按官方 ID 对齐、非源T
  的正式赛果）只用来**定位冲突**——候选核对不符 = ``rejected``，相符仍
  是候选。单侧、同刻、比分相同都只产生候选（复审反例：同主队同开球的
  错场会因官方比分恰好相等被误确认）。
- 候选**不自证**：不产出别名对、不校准开球、不供给正式赛果与价格；用
  同一 sid 派生的源T 赛果不能佐证其自身身份。
- **时点资格**：``confirmed_at``=确认生效时刻（重复同步保留，指向/确认
  变化才起版本）；``source_match_link_events`` append-only 留痕，as-of
  读口复原决策时刻有效的身份——晚到的双侧证据可作历史配对，前向资格取
  当时证据。

赛事门（quant-data-repair 票 02，ADR-0012 2026-11-30 修订）：确认另看两侧
赛事标签（:func:`competition_verdict`）——都归一得出、却是两个不同赛事的
同名同日对不确认（原因 ``competition_conflict``）；归一到同一赛事=佐证；任一
侧标签未知/不可比=赛事不否决（标签缺席不得把按名字能确认的场打回）。两侧
标签入确认事实（``confirmed_facts``），变了即重核。

消费端只读本模块入口（``srct_identity`` / ``srct_sid_for_fixture_strict``），
不自行重写匹配。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from collections.abc import Mapping as MappingABC
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal, TypedDict, cast

import duckdb
from loguru import logger

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data.leagues import (
    JC_LEAGUE_ALIASES,
    JC_LEAGUE_TO_CATALOG,
    TIER1_COMPETITIONS,
    scope_label_of,
)
from goalx_backend.db import atomic, table_exists, utc_now_iso
from goalx_backend.models import Tier


def identity_link_watermark(conn: sqlite3.Connection) -> str:
    """Return a compact watermark across `source_match_links` & its event ledger."""
    parts: list[str] = []
    if table_exists(conn, "source_match_links"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(confirmed_at), ''), "
            "COALESCE(MAX(mapped_at), ''), COALESCE(MAX(source_match_id), '') "
            "FROM source_match_links"
        ).fetchone()
        parts.append(f"sml:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}")
    if table_exists(conn, "source_match_link_events"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(recorded_at), '') "
            "FROM source_match_link_events"
        ).fetchone()
        parts.append(f"smle:{r[0]}:{r[1]}:{r[2]}")
    return "|".join(parts)


SRCT_SOURCE = "srct"
METHOD_PRIMARY_KEY = "primary_key"
METHOD_KICKOFF_EXACT = "kickoff_exact"
METHOD_MANUAL = "manual"
STATUS_LINKED = "linked"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_UNLINKED = "unlinked"  # 仅事件表用（当前面无行）
ORIGIN_LIVE_SHIFT = "live_shift"
#: 语料桥缺席的降级原因（同步与赛果核验同一措辞：调用方据此与「全集读空」区分）
BRIDGE_UNAVAILABLE = "duck_con unavailable"
#: 全集读空而库里只有人工链 / live 链的降级原因——只有 ``empty_universe_degraded``
#: 的 ``dependents="any_link"`` 口径会给出（同步口径把这种形态当合法，见该函数）
UNIVERSE_EMPTY_MANUAL_LIVE_ONLY = "fixture_universe empty with only manual/live links"

# 身份四态（story 5：被拒绝、待核、歧义返回清楚原因）
STATE_CONFIRMED = "confirmed"
STATE_CANDIDATE = "candidate"
STATE_REJECTED = "rejected"
STATE_AMBIGUOUS = "ambiguous"
STATE_UNLINKED = "unlinked"

#: 「已确认链」的 SQL 谓词——读侧单一出处（续修规格：只有确认链能写下游
#: 事实或支撑价格）。无别名版用于直接查本表；带 ``l.`` 别名版用于 JOIN。
#: 新读口一律拼这两个常量，不要各处手写 status/confirmed_at 条件。
CONFIRMED_LINK_SQL = "status = 'linked' AND confirmed_at IS NOT NULL"
CONFIRMED_LINK_SQL_ALIASED = "l.status = 'linked' AND l.confirmed_at IS NOT NULL"

# kickoff canonical=源T 的自动校准上限：超过视为改期/错链，只标记不硬改
KICKOFF_ALIGN_MAX_DRIFT_SECONDS = 12 * 3600

#: 链 meta 里的开球冲突标记（校准超限 / 撞自然键唯一约束）——带其一=不可确认
_KICKOFF_CONFLICT_KEYS = ("kickoff_conflict_seconds", "kickoff_conflict_unique")

#: 链 meta 里的赛事冲突标记（值=两侧原标签）——带着它=不可确认
META_COMPETITION_CONFLICT = "competition_conflict"


def has_kickoff_conflict(meta: MappingABC[str, Any]) -> bool:
    """链 meta 是否带开球冲突标记（校准超限 / 撞自然键唯一约束之一）。"""
    return any(key in meta for key in _KICKOFF_CONFLICT_KEYS)


# live（当期班）命中硬门：① 名+日不含开球，须另行开球校验；越界=改期/错档
# 不入链（odds-read-switch 票 01 不变量；universe 链不受此门，两步法② 本就
# 开球精确，① 历史面同名同日按票 77 口径信任）
LIVE_KICKOFF_MAX_DRIFT_SECONDS = 600

_BEIJING = timezone(timedelta(hours=8))

DuckCon = duckdb.DuckDBPyConnection


def _iso(value: str) -> str:
    """ISO 串 → UTC 秒精度规范形（as-of 比较与事件表 ``recorded_at`` 同形）。"""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _resolve_now(now: str | None) -> str:
    """写入口的时钟：注入的固定时刻（测试/回放）或当前时刻，均为规范形。"""
    return _iso(now) if now else utc_now_iso()


def normalize_instant(value: str) -> str:
    """ISO 时刻 → UTC 秒精度规范形（时点查询入口统一走这里：带时区偏移的串按字典序比会读错时点资格）。"""  # noqa: E501
    return _iso(value)


def load_meta(raw: object) -> dict[str, Any]:
    """链 meta JSON → dict（NULL/坏形/非 dict 一律空 dict，不炸读口）。"""
    if not raw:
        return {}
    try:
        loaded: object = json.loads(str(raw))
    except ValueError:
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


@dataclass(frozen=True)
class SrctIdentity:
    """共享身份读取边界的返回：``sid`` 仅 ``confirmed`` 时非 None。"""

    state: str
    sid: str | None = None
    reason: str | None = None
    confirmed_at: str | None = None


def identity_of(row: sqlite3.Row | None, as_of: str | None) -> SrctIdentity:
    """链行（或版本事件行）→ 身份四态（``as_of`` 给定时按确认生效时刻判时点资格）。"""
    if row is None:
        return SrctIdentity(STATE_UNLINKED, reason="no_link")
    if str(row["status"]) == STATUS_UNLINKED:
        # 版本留痕里的撤除版本：as-of 复原到撤除窗口内=当时无链（不是候选）
        return SrctIdentity(STATE_UNLINKED, reason="withdrawn")
    if str(row["status"]) == STATUS_AMBIGUOUS:
        return SrctIdentity(STATE_AMBIGUOUS, reason="ambiguous_candidates")
    meta = load_meta(row["meta"])
    if meta.get("score_check") == "mismatch" and row["method"] != METHOD_MANUAL:
        return SrctIdentity(STATE_REJECTED, reason="score_mismatch")
    reason = "unverified_alias"
    if has_kickoff_conflict(meta):
        reason = "kickoff_conflict"
    elif META_COMPETITION_CONFLICT in meta:
        reason = META_COMPETITION_CONFLICT
    elif str(row["method"]) == METHOD_KICKOFF_EXACT and not row["evidence"]:
        reason = "single_side"
    elif (
        row["confirmed_at"]
        and row["source_match_id"]
        and str(row["status"]) == STATUS_LINKED
    ):
        confirmed_at = str(row["confirmed_at"])
        if as_of is None or _iso(confirmed_at) <= _iso(as_of):
            return SrctIdentity(
                STATE_CONFIRMED,
                sid=str(row["source_match_id"]),
                confirmed_at=confirmed_at,
            )
    return SrctIdentity(STATE_CANDIDATE, reason=reason)


def _beijing_naive(kickoff_utc: str) -> datetime:
    """ISO 串 → 北京墙钟 naive（fixtures 属主口径，票 77 映射侧薄封装）。"""
    return fx_store.beijing_naive(kickoff_utc)


@dataclass(frozen=True)
class UniverseRow:
    """fixture_universe 单场（join 地基行的映射投影）。"""

    sid: str
    home: str
    away: str
    kickoff_bj: datetime  # 北京墙钟 naive（与 silver 口径一致）
    #: 源侧赛事标签（fixture_universe 为归一后的 scope 名；当期班为日页原标签）。
    #: 空串=标签未知（视图无联赛列 / 行未登记）——赛事门不否决
    league: str = ""


@dataclass(frozen=True)
class Resolution:
    """
    两步法解析结果：sid+method=命中；candidates 非空=歧义；否则无。

    variant 字段记录非 canonical 名命中路径（provenance，进 meta）。
    """

    sid: str | None = None
    method: str | None = None
    candidates: tuple[str, ...] = ()
    home_variant: str | None = None
    away_variant: str | None = None

    def with_variants(self, home: str | None, away: str | None) -> Resolution:
        """附变体命中路径（canonical 名命中时为 None）。"""
        return Resolution(
            sid=self.sid,
            method=self.method,
            candidates=self.candidates,
            home_variant=home,
            away_variant=away,
        )


class SidIndex:
    """fixture_universe 全量内存索引（十万行级；两步确定性键解析）。"""

    def __init__(self) -> None:
        self._by_names: dict[tuple[str, str, str], list[str]] = {}
        self._by_kickoff_home: dict[tuple[datetime, str], list[str]] = {}
        self._by_sid: dict[str, UniverseRow] = {}
        # 本次同步的完整性判据：行与最新版本事件不一致的场次（确认不可沿用）
        self.unversioned: frozenset[int] = frozenset()

    @classmethod
    def build(cls, rows: Iterable[UniverseRow]) -> SidIndex:
        """Build an index; duplicate sids keep the first row（silver 唯一键）。"""
        index = cls()
        for row in rows:
            index._by_sid.setdefault(row.sid, row)
            index._by_names.setdefault(
                (row.home, row.away, row.kickoff_bj.date().isoformat()), []
            ).append(row.sid)
            index._by_kickoff_home.setdefault((row.kickoff_bj, row.home), []).append(
                row.sid
            )
        return index

    def resolve(self, home: str, away: str, kickoff_utc: str) -> Resolution:
        """
        两步确定性键解析（禁自信合并；单名形态，变体组见 ``resolve_variants``）。

        ① (home, away, 北京日期) 唯一命中 → primary_key；
        ② (北京 kickoff 精确, home 精确) 唯一命中 → kickoff_exact；
        任一步多候选（含两步合并后仍多）→ ambiguous；零候选 → 无。
        """
        return self.resolve_variants((home,), (away,), kickoff_utc)

    def resolve_variants(
        self,
        home_names: Iterable[str],
        away_names: Iterable[str],
        kickoff_utc: str,
    ) -> Resolution:
        """
        变体组两步法（票 77）：canonical 名 + 已知别名逐一精确匹配。

        竞彩与源T 中文命名存在系统性变体（如「赫塔费/赫塔菲」）——单名
        两步法对这类场结构性卡死。别名组（canonical + team_aliases 的
        srct/manual 行）参与后仍是**确定性精确串匹配**：任一 (主,客) 变体
        对合计唯一命中 → primary_key；任一主队名变体在 kickoff 精确下
        唯一命中 → kickoff_exact；跨变体候选并集多解 → ambiguous。
        变体命中路径记入 meta（provenance：home_variant/away_variant）。
        """
        beijing = _beijing_naive(kickoff_utc)
        day = beijing.date().isoformat()
        primary: list[tuple[str, str, str]] = []  # (sid, home_variant, away_variant)
        for home in home_names:
            for away in away_names:
                for sid in self._by_names.get((home, away, day), []):
                    primary.append((sid, home, away))
        sids = {sid for sid, _, _ in primary}
        if len(sids) == 1:
            sid, home_used, away_used = primary[0]
            return Resolution(sid=sid, method=METHOD_PRIMARY_KEY).with_variants(
                home_used, away_used
            )
        fallback: list[tuple[str, str]] = []  # (sid, home_variant)
        for home in home_names:
            for sid in self._by_kickoff_home.get((beijing, home), []):
                fallback.append((sid, home))
        fallback_sids = {sid for sid, _ in fallback}
        # ① 歧义时 ② 仍可消歧：同名同日多行 + fixture 开球精确等其中一行
        # = 强区分键（kickoff_exact），不算 ambiguous
        if len(fallback_sids) == 1:
            sid, home_used = fallback[0]
            return Resolution(sid=sid, method=METHOD_KICKOFF_EXACT).with_variants(
                home_used, None
            )
        candidates = tuple(sorted(sids or fallback_sids))
        if candidates:
            return Resolution(candidates=candidates)
        return Resolution()

    def row_for(self, sid: str) -> UniverseRow | None:
        """Sid → universe 行（kickoff 校准/别名产出用）。"""
        return self._by_sid.get(sid)


def _universe_row(
    sid: object,
    home: object,
    away: object,
    kickoff: object,
    league: object = None,
) -> UniverseRow | None:
    """
    fixture_universe 一行 → 映射投影行；开球缺行（NULL/不可解析）→ None。

    投影只有这一份：``load_universe``（同步的解析索引）与赛果核验的空集护栏
    都经它——「全集里算不算一行」两处同口径，护栏才判的是同步判的那份全集。
    联赛标签空白/NULL 归空串（标签未知）。
    """
    moment = _as_beijing_naive(kickoff)
    if moment is None:
        return None  # 开球缺行不参与映射（历史浅层场），audit 侧诚实计数
    return UniverseRow(
        sid=str(sid),
        home=str(home),
        away=str(away),
        kickoff_bj=moment,
        league=league.strip() if isinstance(league, str) else "",
    )


#: 全集投影的两条读法——有没有联赛列在读取前按列名判（旧形状的测试视图/早期
#: 银面没有这一列）；没有则标签取 NULL（未知），不让赛事门因列缺席把同步整次降级
_LOAD_UNIVERSE_SQL: dict[bool, str] = {
    True: "SELECT sid, league, home, away, kickoff FROM fixture_universe",
    False: "SELECT sid, NULL, home, away, kickoff FROM fixture_universe",
}


def _universe_has_league(con: DuckCon) -> bool:
    """fixture_universe 有没有 ``league`` 列（只看列名，不读行）。"""
    description = con.execute("SELECT * FROM fixture_universe LIMIT 0").description
    return any(column[0] == "league" for column in description)


def load_universe(con: DuckCon) -> Iterator[UniverseRow]:
    """
    fixture_universe → 映射投影行（视图缺席抛 duckdb.Error，调用方降级）。

    silver 的 kickoff 是站点墙钟（北京 naive）；TIMESTAMPTZ 形态（视图
    升级等）统一折回北京 naive，与两步法口径一致。联赛列有则一并投影
    （赛事门的源侧标签），没有则各行标签未知。
    """
    rows = con.execute(_LOAD_UNIVERSE_SQL[_universe_has_league(con)]).fetchall()
    for sid, league, home, away, kickoff in rows:
        row = _universe_row(sid, home, away, kickoff, league)
        if row is not None:
            yield row


def _as_beijing_naive(value: object) -> datetime | None:
    """Duckdb 时间标量（datetime/TIMESTAMPTZ/None）→ 北京 naive。"""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(_BEIJING).replace(tzinfo=None)


def live_universe_rows(
    rows: Iterable[MappingABC[str, object]],
) -> Iterator[UniverseRow]:
    """
    当期班 ``srct_shift_matches`` 行（corpus_store 供给的 dict）→ 映射投影。

    开球缺行（NULL/空串/不可解析）跳过——与 ``load_universe`` 同口径；
    checkpoint 属 corpus_store（ADR-0008），本模块只消费编排层递入的行。
    """
    for row in rows:
        kickoff = row.get("kickoff_utc")
        if not isinstance(kickoff, str) or not kickoff:
            continue
        league = row.get("league")
        try:
            yield UniverseRow(
                sid=str(row["sid"]),
                home=str(row["home"]),
                away=str(row["away"]),
                kickoff_bj=_beijing_naive(kickoff),
                # 当期班的联赛是日页原标签（建表缺省空串=未登记）
                league=league.strip() if isinstance(league, str) else "",
            )
        except (KeyError, ValueError):
            continue


@dataclass(frozen=True)
class UniverseResultRow(UniverseRow):
    """fixture_universe 赛果投影行（票 78 Elo/对账消费；比分可缺）。"""

    home_goals: int | None = None
    away_goals: int | None = None


def load_universe_results(con: DuckCon) -> list[UniverseResultRow]:
    """fixture_universe 全量赛果行（视图缺席抛 duckdb.Error，调用方降级）。"""
    rows = con.execute(
        """
        SELECT sid, league, home, away, kickoff, home_goals, away_goals
        FROM fixture_universe
        """
    ).fetchall()
    out: list[UniverseResultRow] = []
    for sid, league, home, away, kickoff, home_goals, away_goals in rows:
        moment = _as_beijing_naive(kickoff)
        if moment is None:
            continue
        out.append(
            UniverseResultRow(
                sid=str(sid),
                league=str(league),
                home=str(home),
                away=str(away),
                kickoff_bj=moment,
                home_goals=None if home_goals is None else int(home_goals),
                away_goals=None if away_goals is None else int(away_goals),
            )
        )
    return out


@dataclass
class MappingSyncStats:
    """
    一次映射同步的统计。

    ``degraded`` 非空=有输入不可信、**对应部分零动作**（其余照常）：语料桥
    缺席（整次零动作）/ universe 读空而库里有依赖它的链（整次零动作）/
    当期班未知（窗口内场不走 live 兜底、也不撤 live 链）。
    """

    fixtures: int = 0
    linked: int = 0
    ambiguous: int = 0
    unmapped: int = 0
    kickoff_aligned: int = 0
    kickoff_conflicts: int = 0
    competition_conflicts: int = 0
    live_linked: int = 0
    live_kickoff_rejected: int = 0
    srct_alias_pairs: list[tuple[int, str]] = field(default_factory=list)
    degraded: str | None = None
    # 扫描活窗外跳过的场次（留案票 01①）：活窗±2 天+manual 行之外
    # 的历史场每拍跳过——既有链冻结保留（不撤不重解析），计数缺账可见
    stale_skipped: int = 0

    def as_dict(self) -> dict[str, Any]:
        """统计 → 日志/CLI 字典（alias 对不回显全清单，只给计数）。"""
        return {
            "fixtures": self.fixtures,
            "linked": self.linked,
            "ambiguous": self.ambiguous,
            "unmapped": self.unmapped,
            "kickoff_aligned": self.kickoff_aligned,
            "kickoff_conflicts": self.kickoff_conflicts,
            "competition_conflicts": self.competition_conflicts,
            "live_linked": self.live_linked,
            "live_kickoff_rejected": self.live_kickoff_rejected,
            "stale_skipped": self.stale_skipped,
            "srct_alias_pairs": len(self.srct_alias_pairs),
            "degraded": self.degraded,
        }


def _manual_sid(conn: sqlite3.Connection, fixture_id: int) -> str | None:
    """该场 srct 链的 manual sid（非 manual/无链返回 None）。"""
    row = conn.execute(
        """
        SELECT method, source_match_id FROM source_match_links
        WHERE fixture_id = ? AND source = ?
        """,
        (fixture_id, SRCT_SOURCE),
    ).fetchone()
    if row is None or row["method"] != METHOD_MANUAL:
        return None
    return str(row["source_match_id"])


def _prior_link(conn: sqlite3.Connection, fixture_id: int) -> sqlite3.Row | None:
    """该场 srct 链的当前行（无行=None）。"""
    return conn.execute(
        """
        SELECT source_match_id, method, status, meta, confirmed_at, evidence, mapped_at
        FROM source_match_links
        WHERE fixture_id = ? AND source = ?
        """,
        (fixture_id, SRCT_SOURCE),
    ).fetchone()


def _write_link(  # noqa: PLR0913 链行六要素即审计面（同 _sync_one_fixture 先例）
    conn: sqlite3.Connection,
    fixture_id: int,
    *,
    sid: str | None,
    method: str | None,
    status: str,
    meta: dict[str, Any],
    confirmed_at: str | None,
    evidence: str | None,
    now: str,
) -> None:
    """
    落链行 + 版本留痕。

    指向/方法/状态/确认时刻/meta 任一变化才记一粒事件（``reason`` 记变化
    性质）；行整体未变则**不写**——单纯重复同步保留已有确认时刻，每拍全量
    重解析下写锁持有也不随链表规模增长。
    """
    prior = _prior_link(conn, fixture_id)
    if prior is None:
        reason = "linked"
    elif prior["source_match_id"] != sid:
        reason = "relinked"
    elif str(prior["status"]) != status or prior["method"] != method:
        reason = status
    elif prior["confirmed_at"] != confirmed_at:
        reason = "confirmed" if confirmed_at is not None else "demoted_candidate"
    else:
        reason = ""
    if (
        not reason
        and prior is not None
        and prior["evidence"] == evidence
        and load_meta(prior["meta"]) == meta
    ):
        return
    if reason:
        conn.execute(
            """
            INSERT INTO source_match_link_events (
                fixture_id, source, recorded_at, source_match_id, method, status,
                confirmed_at, evidence, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fixture_id,
                SRCT_SOURCE,
                now,
                sid,
                method,
                status,
                confirmed_at,
                evidence,
                reason,
            ),
        )
    conn.execute(
        """
        INSERT INTO source_match_links (
            fixture_id, source, source_match_id, method, status, meta, mapped_at,
            confirmed_at, evidence)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(fixture_id, source) DO UPDATE SET
            source_match_id = excluded.source_match_id,
            method = excluded.method,
            status = excluded.status,
            meta = excluded.meta,
            mapped_at = excluded.mapped_at,
            confirmed_at = excluded.confirmed_at,
            evidence = excluded.evidence
        """,
        (
            fixture_id,
            SRCT_SOURCE,
            sid,
            method,
            status,
            json.dumps(meta, ensure_ascii=False),
            now,
            confirmed_at,
            evidence,
        ),
    )


def _withdraw_unresolvable(conn: sqlite3.Connection, fixture_id: int, now: str) -> None:
    """
    不再解析得出的链：已确认的撤除（镜像真值）；未确认的候选/歧义行**保留**。

    规格「证据不足暂留待核」——撤掉后存量复核读不到它（只剩撤除版本），
    研究读口还会把它当成「完全无链」重新放开单侧查询兜底。
    """
    prior = _prior_link(conn, fixture_id)
    if prior is not None and prior["confirmed_at"] is None:
        return
    _remove_link(conn, fixture_id, now)


def _remove_link(conn: sqlite3.Connection, fixture_id: int, now: str) -> None:
    """撤除不再解析的非 manual 链（镜像真值）；撤除留一粒 ``unlinked`` 版本。"""
    prior = _prior_link(conn, fixture_id)
    if prior is not None and str(prior["method"]) != METHOD_MANUAL:
        conn.execute(
            """
            INSERT INTO source_match_link_events (
                fixture_id, source, recorded_at, source_match_id, method, status,
                confirmed_at, evidence, reason)
            VALUES (?, ?, ?, NULL, NULL, ?, NULL, NULL, 'withdrawn')
            """,
            (fixture_id, SRCT_SOURCE, now, STATUS_UNLINKED),
        )
    conn.execute(
        """
        DELETE FROM source_match_links
        WHERE fixture_id = ? AND source = ? AND method IS NOT ?
        """,
        (fixture_id, SRCT_SOURCE, METHOD_MANUAL),
    )


def link_fixture_sid(
    conn: sqlite3.Connection,
    fixture_id: int,
    sid: str,
    *,
    method: str,
    meta: dict[str, Any] | None = None,
    now: str | None = None,
) -> None:
    """
    显式落一条已确认映射（e2e 夹具/运维手工链；票 06）。

    与两步法匹配器同表同状态语义，绕过自动匹配直接指定——显式指定即
    双侧证据，落 ``confirmed``；消费端 ``srct_identity`` 读出 sid。
    """
    _write_link(
        conn,
        fixture_id,
        sid=sid,
        method=method,
        status=STATUS_LINKED,
        meta=meta or {"note": method},
        confirmed_at=_resolve_now(now),
        evidence="manual" if method == METHOD_MANUAL else "names",
        now=_resolve_now(now),
    )


def kickoff_drift_seconds(universe_bj: datetime, current_utc: str) -> float:
    """运行面开球相对 universe（源T canonical）的漂移秒数（目标 − 当前）。"""
    target_utc = universe_bj.replace(tzinfo=_BEIJING).astimezone(UTC)
    current = datetime.fromisoformat(current_utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return (target_utc - current).total_seconds()


def kickoff_conflicts(universe: UniverseRow, fixture_kickoff_utc: str) -> bool:
    """开球纪元对不上：漂移超出自动校准上限（改期/错链形态，须独立改期证据）。"""
    return (
        abs(kickoff_drift_seconds(universe.kickoff_bj, fixture_kickoff_utc))
        > KICKOFF_ALIGN_MAX_DRIFT_SECONDS
    )


def _align_kickoff(
    conn: sqlite3.Connection,
    fixture_id: int,
    universe_bj: datetime,
    current_utc: str,
    meta: dict[str, Any],
) -> bool:
    """
    Kickoff canonical=源T：fixtures.kickoff_utc 对齐 universe（票 77）。

    漂移 ≤12h 自动校准并留前值档案；超限只标记（改期/错链人工队列）。
    UPDATE 可能撞自然键唯一约束（同联赛同队目标时刻已有行）——SAVEPOINT
    内回滚该次，标记冲突不动全局事务。
    """
    drift = kickoff_drift_seconds(universe_bj, current_utc)
    if drift == 0:
        return False
    if abs(drift) > KICKOFF_ALIGN_MAX_DRIFT_SECONDS:
        meta["kickoff_conflict_seconds"] = int(drift)
        return False
    target_utc = universe_bj.replace(tzinfo=_BEIJING).astimezone(UTC)
    current = datetime.fromisoformat(current_utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    conn.execute("SAVEPOINT align_kickoff")
    try:
        fx_store.update_fixture_kickoff(conn, fixture_id, target_utc.isoformat())
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK TO align_kickoff")
        meta["kickoff_conflict_unique"] = True
        return False
    finally:
        conn.execute("RELEASE align_kickoff")
    meta["kickoff_previous"] = current_utc
    meta["kickoff_drift_seconds"] = int(drift)
    return True


def link_evidence(resolution: Resolution, home_name: str, away_name: str) -> str | None:
    """
    解析结果 → 确认依据（``source_match_links.evidence``）的唯一出处。

    双侧字面名同日=``names``；经（可信）别名双侧=``manual_alias``；单侧
    ``kickoff_exact`` 与无解=``None``——候选不确认，没有依据（比分不确认
    身份）。生产落链（``_confirmation``）与身份审计的重解析路径同名同义。
    """
    if resolution.method != METHOD_PRIMARY_KEY:
        return None
    home_is_alias = resolution.home_variant not in (None, home_name)
    away_is_alias = resolution.away_variant not in (None, away_name)
    return "manual_alias" if home_is_alias or away_is_alias else "names"


def _link_meta(
    resolution: Resolution, home_name: str, away_name: str, origin: str | None
) -> dict[str, Any]:
    """链 meta：命中方法 + live 来源 + 变体命中路径（provenance）。"""
    meta: dict[str, Any] = {"method": resolution.method}
    if origin is not None:
        meta["origin"] = origin
    if resolution.home_variant not in (None, home_name):
        meta["home_variant"] = resolution.home_variant
    if resolution.away_variant not in (None, away_name):
        meta["away_variant"] = resolution.away_variant
    return meta


def _unversioned_links(conn: sqlite3.Connection) -> set[int]:
    """
    行与其最新版本事件不一致的场次——未经版本化写入口改过。

    确认时刻只有在「行就是写入口最后落下的那一版」时才成立；混部期间旧代码
    的 upsert 只换指向不动 ``confirmed_at``、人工改库同理。这些行的确认按
    当前证据重新起算（一次集合查询，不逐行）。没有事件的行不在此列：v73 起
    每行都有种子版本，之后的新行只经写入口产生；混部期间旧代码插入的无事件
    行不含确认时刻，无确认可沿用。
    """
    return {
        int(row[0])
        for row in conn.execute(
            "\n".join(
                (
                    "SELECT l.fixture_id FROM source_match_links l",
                    "JOIN source_match_link_events e ON e.id = (",
                    "    SELECT max(x.id) FROM source_match_link_events x",
                    "    WHERE x.fixture_id = l.fixture_id AND x.source = l.source)",
                    "WHERE l.source = ? AND (",
                    "    l.source_match_id IS NOT e.source_match_id",
                    "    OR l.method IS NOT e.method OR l.status IS NOT e.status",
                    "    OR l.confirmed_at IS NOT e.confirmed_at)",
                )
            ),
            (SRCT_SOURCE,),
        )
    }


#: 链 meta 里确认所依据的身份事实（``identity_facts`` 的 JSON 形）；没有这个键=
#: 无从证明事实未变（本键上线前的旧链），确认按当前证据重核
CONFIRMED_FACTS = "confirmed_facts"
_FULL_FACTS = 7

#: 确认事实的旧形状长度：赛事两列入事实之前落的链只存前五项（源侧主客与开球
#: + 运行面主客名）
_LEGACY_FACTS = 5


def competition_verdict(
    runtime_league: str | None, source_league: str | None
) -> Literal["same", "conflict", "unknown"]:
    """
    两侧赛事标签是否指向同一赛事（运行面赛事门，ADR-0012 2026-11-30 修订）。

    ``same``：归一后同一赛事，或命中 ``JC_LEAGUE_TO_CATALOG`` 词表/精确相等；
    ``conflict``：都归一得出、却是两个不同赛事；``unknown``：任一侧缺失或源侧
    不在已登记可解释范围（不否决）。
    """
    if not runtime_league or not source_league:
        return "unknown"
    runtime_clean = runtime_league.strip()
    source_clean = source_league.strip()
    if not runtime_clean or not source_clean:
        return "unknown"
    runtime_key = JC_LEAGUE_ALIASES.get(runtime_clean, runtime_clean)
    source_key = scope_label_of(source_clean)
    if source_key is not None:
        return "same" if runtime_key == source_key else "conflict"
    if runtime_key == source_clean:
        return "same"
    targets = JC_LEAGUE_TO_CATALOG.get(runtime_clean) or JC_LEAGUE_TO_CATALOG.get(
        runtime_key
    )
    if targets is not None and source_clean in targets:
        return "same"
    return "unknown"


def identity_facts(
    universe: UniverseRow | None,
    home_name: str,
    away_name: str,
    competition: str | None = None,
) -> list[str] | None:
    """
    一条确认所依据的身份事实：源侧主客与开球 + 运行面主客名 + 两侧赛事标签。

    旧确认只在这份事实逐项未变时才续用——同 sid 换客队、换开球、任一侧赛事
    标签换成别的赛事都是「另一场比赛的事实」，旧确认对它不成立。运行面开球
    不在此列：它由校准向源侧看齐，列进来会把每次校准都当成事实变化。标签
    未知记空串（未知也是一种要原样保持的事实：标签后来出现=事实变了，重核）。
    """
    if universe is None:
        return None
    return [
        universe.home,
        universe.away,
        universe.kickoff_bj.isoformat(),
        home_name,
        away_name,
        competition or "",
        universe.league,
    ]


def _facts_carried(prior: object, facts: list[str] | None) -> bool:
    """
    旧确认存下的身份事实是否可以视为未变（:func:`identity_facts` 的 JSON 形）。

    存档与本次逐项相同=未变。旧形状存档（赛事两列上线前落的链，只存前五项）
    只比前五项：前五项相同即视为未变——赛事这一维在旧存档里没有「之前」可比，
    由赛事门按**当前证据**现判（对不上照样不确认，见 :func:`_record_linked`）；
    若把它一律当作「变了」，全部存量链会在上线后的第一拍被重置确认时刻，
    锚在那一拍之前的决策会在 as-of 读口里读成当时待核。没有存档=无从证明
    未变（本键上线前的旧链），按当前证据重核。
    """
    if facts is None or not isinstance(prior, list):
        return False
    prior_items = cast("list[object]", prior)
    if prior_items == facts:
        return True
    return len(prior_items) == _LEGACY_FACTS and prior_items == facts[:_LEGACY_FACTS]


def _confirmation(
    prior: sqlite3.Row | None,
    sid: str,
    evidence: str | None,
    now: str,
    *,
    trusted_prior: bool = True,
) -> tuple[str | None, str | None]:
    """
    确认时刻与依据（批 1 身份边界）。

    ``evidence``=本次解析的确认依据（``link_evidence``）：有依据=双侧名（字面名
    或注入的可信别名）+ 同日直证，立即确认；``None``=``kickoff_exact`` 单侧
    候选——比分不确认身份，只定位冲突。同 sid 重解且 ``trusted_prior`` 时保留
    既有确认时刻与依据；否则按当前证据重新起算（单侧=降回待核）。
    ``trusted_prior`` 由调用方给出=「行是写入口落下的最后一版 **且** 确认所依据
    的身份事实逐项未变」（:func:`identity_facts`）：行被版本化写入口之外改过
    （混部期间旧代码只换指向不动确认时刻）、或同 sid 的对阵/开球变了、或旧链
    没存事实而无从证明——存的确认都不沿用。
    """
    if (
        trusted_prior
        and prior is not None
        and prior["source_match_id"] == sid
        and prior["confirmed_at"]
    ):
        return str(prior["confirmed_at"]), prior["evidence"]
    if evidence is not None:
        return now, evidence
    return None, None


def _align_confirmed_kickoff(
    conn: sqlite3.Connection,
    universe: UniverseRow,
    row: sqlite3.Row,
    meta: dict[str, Any],
    stats: MappingSyncStats,
    *,
    align_kickoff: bool,
) -> bool:
    """
    已确认链的开球校准；返回 False=开球冲突（只标记，这一拍不可确认）。

    ``align_kickoff=False`` 用于 live 链（correctness F2）：在售场 JC 回灌与
    源T 校准互写会致 kickoff 摆动不收敛——live 命中开球差已被 ±10min 硬门
    兜住，不校准；universe 次日锚定后按历史口径正常校准一次。
    """
    if not align_kickoff:
        return True
    if _align_kickoff(
        conn, int(row["fixture_id"]), universe.kickoff_bj, str(row["kickoff_utc"]), meta
    ):
        stats.kickoff_aligned += 1
    if has_kickoff_conflict(meta):
        stats.kickoff_conflicts += 1
        return False
    return True


def _record_linked(  # noqa: PLR0913 落链要素=链行+统计+时钟（审计面，同 _write_link）
    conn: sqlite3.Connection,
    index: SidIndex,
    row: sqlite3.Row,
    resolution: Resolution,
    stats: MappingSyncStats,
    *,
    origin: str | None = None,
    align_kickoff: bool = True,
    now: str,
) -> None:
    """
    Linked 场落链：确认判定 + 已确认链副作用 + 版本留痕。

    确认的四个前提缺一不可：双侧名证据（或可续用的旧确认）、确认所依据的身份
    事实未变（:func:`identity_facts`）、赛事对得上（:func:`competition_verdict`；
    未知不否决）、开球纪元对得上（冲突须独立改期证据）。
    任一不成立=候选——不产别名、不校准开球（候选不得为同一链接产出可用来确认
    自己的证据）。
    """
    sid = resolution.sid
    if sid is None:  # 调用方约定仅 linked 分支进入；防御不可达
        return
    fixture_id = int(row["fixture_id"])
    trusted = fixture_id not in index.unversioned
    prior = _prior_link(conn, fixture_id)
    home_name, away_name = str(row["home_name"]), str(row["away_name"])
    competition = str(row["competition_name"])
    meta = _link_meta(resolution, home_name, away_name, origin)
    prior_meta: dict[str, Any] = (
        load_meta(prior["meta"])
        if trusted and prior is not None and prior["source_match_id"] == sid
        else {}
    )
    if prior_meta.get("score_check") is not None:
        meta["score_check"] = prior_meta["score_check"]
    universe = index.row_for(sid)
    facts = identity_facts(universe, home_name, away_name, competition)
    confirmed_at, evidence = _confirmation(
        prior,
        sid,
        link_evidence(resolution, home_name, away_name),
        now,
        trusted_prior=_facts_carried(prior_meta.get(CONFIRMED_FACTS), facts),
    )
    if confirmed_at is not None and universe is not None:
        if competition_verdict(competition, universe.league) == "conflict":
            # 赛事门：两个不同赛事的同名同日对——没有独立证据就不是同一场。
            # 标签未知/不可比不落到这里（赛事不否决）
            meta[META_COMPETITION_CONFLICT] = {
                "runtime": competition,
                "source": universe.league,
            }
            stats.competition_conflicts += 1
            confirmed_at, evidence = None, None
        elif _align_confirmed_kickoff(
            conn, universe, row, meta, stats, align_kickoff=align_kickoff
        ):
            meta[CONFIRMED_FACTS] = facts
            stats.srct_alias_pairs.append((int(row["home_team_id"]), universe.home))
            stats.srct_alias_pairs.append((int(row["away_team_id"]), universe.away))
        else:
            confirmed_at, evidence = None, None
    _write_link(
        conn,
        fixture_id,
        sid=sid,
        method=resolution.method,
        status=STATUS_LINKED,
        meta=meta,
        confirmed_at=confirmed_at,
        evidence=evidence,
        now=now,
    )


def _record_ambiguous(
    conn: sqlite3.Connection,
    fixture_id: int,
    candidates: tuple[str, ...],
    *,
    origin: str | None = None,
    now: str,
) -> None:
    """歧义落 ambiguous 行（候选进 meta 人工队列；origin 可选溯源）。"""
    meta: dict[str, Any] = {"candidates": list(candidates)}
    if origin is not None:
        meta["origin"] = origin
    _write_link(
        conn,
        fixture_id,
        sid=None,
        method=None,
        status=STATUS_AMBIGUOUS,
        meta=meta,
        confirmed_at=None,
        evidence=None,
        now=now,
    )


# ---- 映射判据，生产同步与身份审计（``identity_audit.review_links``）共用的
# 唯一出处：窗、变体组、带门的当期班解析只在下面改，证据名在
# ``link_evidence``——调用方不要另抄一份「同款」。----


def default_live_window(today: date) -> frozenset[str]:
    """
    缺省在售窗：竞彩业务日 ∈ 北京当期（``today``）±1 天。

    ``sync_fixture_links`` 的 ``live_business_dates`` 缺省值；身份审计按同一
    函数定窗。当期班档案是累积表——不设窗，窗外的旧链也会被它「证明」。
    """
    return frozenset(
        (today + timedelta(days=offset)).isoformat() for offset in (-1, 0, 1)
    )


def name_variants(
    row: sqlite3.Row, team_aliases: MappingABC[int, set[str]]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """场次的变体组 ``(主, 客)``：字面名 + 该队的可信别名（排序稳定）。"""
    home_variants = (
        str(row["home_name"]),
        *sorted(team_aliases.get(int(row["home_team_id"]), ())),
    )
    away_variants = (
        str(row["away_name"]),
        *sorted(team_aliases.get(int(row["away_team_id"]), ())),
    )
    return home_variants, away_variants


def resolve_live(
    live_index: SidIndex,
    home_variants: tuple[str, ...],
    away_variants: tuple[str, ...],
    kickoff_utc: str,
) -> tuple[Resolution, bool]:
    """
    当期班解析 + 开球硬门（只读）：``(两步法结果, 是否过门)``。

    ① 名+日不含开球，所以命中另查开球：与当期班行相差
    ≤``LIVE_KICKOFF_MAX_DRIFT_SECONDS``（含界）才过门；越界=改期/错档，
    调用方按「命中但不过门」处置，无命中时恒为不过门。
    """
    resolution = live_index.resolve_variants(home_variants, away_variants, kickoff_utc)
    row = live_index.row_for(resolution.sid) if resolution.sid else None
    fixture_bj = _beijing_naive(kickoff_utc)
    within_gate = (
        resolution.sid is not None
        and row is not None
        and abs((row.kickoff_bj - fixture_bj).total_seconds())
        <= LIVE_KICKOFF_MAX_DRIFT_SECONDS
    )
    return resolution, within_gate


def _sync_live_fallback(
    conn: sqlite3.Connection,
    live_index: SidIndex,
    row: sqlite3.Row,
    home_variants: tuple[str, ...],
    away_variants: tuple[str, ...],
    stats: MappingSyncStats,
    now: str,
) -> None:
    """
    Live 兜底分支（odds-read-switch 票 01）：universe 零命中场走当期班两步法。

    命中另加开球硬门（``resolve_live``，与身份审计同一判据；越界=改期/错档
    不入链）；歧义落候选；零命中撤历史 non-manual 已确认链（候选保留待复核）。
    """
    fixture_id = int(row["fixture_id"])
    live, within_gate = resolve_live(
        live_index, home_variants, away_variants, str(row["kickoff_utc"])
    )
    if within_gate:
        stats.linked += 1
        stats.live_linked += 1
        _record_linked(
            conn,
            live_index,
            row,
            live,
            stats,
            origin=ORIGIN_LIVE_SHIFT,
            align_kickoff=False,
            now=now,
        )
    elif live.sid is not None:
        stats.live_kickoff_rejected += 1
        stats.unmapped += 1
        _withdraw_unresolvable(conn, fixture_id, now)
    elif live.candidates:
        stats.ambiguous += 1
        _record_ambiguous(
            conn, fixture_id, live.candidates, origin=ORIGIN_LIVE_SHIFT, now=now
        )
    else:
        stats.unmapped += 1
        _withdraw_unresolvable(conn, fixture_id, now)


def _sync_manual_link(
    conn: sqlite3.Connection,
    index: SidIndex,
    row: sqlite3.Row,
    manual_sid: str,
    stats: MappingSyncStats,
) -> None:
    """
    Manual 分支：人工链视为已映射，自动同步不覆写。

    kickoff canonical=源T 不豁免（评审修正：人工裁决的是「这场=这个 sid」，
    开球仍以源T 为准）。
    """
    stats.linked += 1
    universe = index.row_for(manual_sid)
    if universe is None:
        return
    meta: dict[str, Any] = {}
    if _align_kickoff(
        conn, int(row["fixture_id"]), universe.kickoff_bj, str(row["kickoff_utc"]), meta
    ):
        stats.kickoff_aligned += 1
    if has_kickoff_conflict(meta):
        stats.kickoff_conflicts += 1


def _sync_one_fixture(  # noqa: PLR0913 分发接缝集随 manual/universe/live 三层累加（同 run_shift 先例）
    conn: sqlite3.Connection,
    index: SidIndex,
    live_index: SidIndex,
    *,
    live_unknown: bool,
    live_window: frozenset[str],
    scan_window: frozenset[str] = frozenset(),
    row: sqlite3.Row,
    home_variants: tuple[str, ...],
    away_variants: tuple[str, ...],
    stats: MappingSyncStats,
    now: str | None,
) -> None:
    """
    单场解析分发：manual 优先 → universe 两步法 → 范围门内 live 兜底。

    checkpoint 未知（空≠无）时窗口内场零动作不撤链；范围门外（历史
    业务日/无竞彩码）当期班不兜底。时刻戳在处理到本场时取（没注入时钟即
    写入当时的墙钟）——整趟共用开拍时刻，会让后写的确认被读成提前生效。
    """
    stamp = _resolve_now(now)
    fixture_id = int(row["fixture_id"])
    resolution = index.resolve_variants(
        home_variants, away_variants, str(row["kickoff_utc"])
    )
    manual_sid = _manual_sid(conn, fixture_id)
    if manual_sid is not None:
        _sync_manual_link(conn, index, row, manual_sid, stats)
    elif resolution.sid is not None:
        stats.linked += 1
        _record_linked(conn, index, row, resolution, stats, now=stamp)
    elif resolution.candidates:
        stats.ambiguous += 1
        _record_ambiguous(conn, fixture_id, resolution.candidates, now=stamp)
    elif row["business_date"] in live_window:
        if live_unknown:
            # checkpoint 未知（空≠无）：不做兜底也不撤现有 live 链（F1）
            if stats.degraded is None:
                stats.degraded = "live_rows unavailable"
        else:
            _sync_live_fallback(
                conn, live_index, row, home_variants, away_variants, stats, stamp
            )
    elif (
        live_unknown
        and str(row["business_date"] or "") in scan_window
        and is_live_shift_link(conn, fixture_id)
    ):
        # Ticket 11 Fix F: preserve confirmed live_shift links on +2d on-sale fixtures
        # when draw_results_sync runs with live_rows=None before day pages materialize.
        if stats.degraded is None:
            stats.degraded = "live_rows unavailable"
    else:
        stats.unmapped += 1
        _withdraw_unresolvable(conn, fixture_id, stamp)


def empty_universe_degraded(
    conn: sqlite3.Connection,
    universe: Sequence[UniverseRow],
    *,
    dependents: Literal["universe_backed", "any_link"] = "universe_backed",
) -> str | None:
    """
    比赛全集读空的护栏（空≠无）——同步、赛果核验、身份审计与开球覆写共用这一份判据。

    全集读得出却一行都没有，而库里有**依赖它的链**：这次空读不可信，返回降级
    原因（命中=整次零动作：同步不拿它撤链，核验不覆写核对，审计不逐行重解析，
    开球覆写不发布）。其余返回 None——全集非空不涉及；全集为空而库里没有依赖它
    的链是合法形态。只判「读得出但为空」：读失败（桥缺席、视图缺席）由调用方按
    自己的读口降级，不归这里。

    「依赖它的链」按 ``dependents`` 分两种口径，对应两条不同的规则：

    - ``"universe_backed"``（缺省；同步、审计）：只认**靠全集解析出来的链**——
      srct、带 sid、非人工、非 live 来源。人工链与 live 链不算：在售期「universe
      空、live 行在场」是合法形态，那时库里只有 live 来源的链，同步照常不降级。
    - ``"any_link"``（赛果核验、开球覆写）：**任何带 sid 的已链行**都算——它们
      守的不是「不拿空读撤链」，而是「不拿未知覆盖已存核对」「不拿降级输入
      发布」：人工链、live 链的行上同样存着核对，已确认行同样靠全集供开球，全集
      读空时这些一样读成未知。两种口径下只要有 universe-backed 链，原因就相同；
      库里只有人工/live 链时另具名（:data:`UNIVERSE_EMPTY_MANUAL_LIVE_ONLY`）。
    """
    if universe:
        return None
    universe_backed = 0
    others = 0
    for method, meta in conn.execute(
        """
        SELECT method, meta FROM source_match_links
        WHERE source = ? AND source_match_id IS NOT NULL
        """,
        (SRCT_SOURCE,),
    ):
        if (
            method == METHOD_MANUAL
            or load_meta(meta).get("origin") == ORIGIN_LIVE_SHIFT
        ):
            others += 1
        else:
            universe_backed += 1
    if universe_backed:
        return f"fixture_universe empty with {universe_backed} universe-backed links"
    if others and dependents == "any_link":
        return UNIVERSE_EMPTY_MANUAL_LIVE_ONLY
    return None


def sync_fixture_links(  # noqa: PLR0913 注入口=链解析所需全部输入（同 _record_linked 先例）
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    team_aliases: MappingABC[int, set[str]] | None = None,
    live_rows: Iterable[UniverseRow] | None = None,
    live_business_dates: Collection[str] | None = None,
    now: str | None = None,
    scan_all: bool = False,
    recheck_linked: bool = False,
) -> MappingSyncStats:
    """
    全量同步 fixture ↔ 源T sid 链（幂等；语料桥缺席降级零动作）。

    逐场变体组两步法解析（canonical 名 + ``team_aliases`` 注入的**可信**
    别名——人工裁决行；候选自产的自动别名不得回流确认，注入契约见
    ``team_align.trusted_alias_sets``。team_aliases 属 modelling，编排层取数
    注入，ADR-0008 属主红线）→ linked 落链（``_record_linked``）+ ambiguous
    落候选；不再解析得出的已确认链撤除，未确认的候选保留待复核。srct
    别名对由编排层交属主落库。

    live 兜底（odds-read-switch 票 01）：universe 零命中时对当期班
    ``srct_shift_matches`` 投影（``live_rows``，编排层注入）再走同款
    两步法，命中另加开球 ±10min 硬门，``meta.origin="live_shift"``。
    范围门：仅竞彩业务日 ∈ ``live_business_dates``（缺省=
    ``default_live_window``：北京当期 ±1 天）的场次走 live 兜底——当期班
    档案是累积表，不设门则历史零命中场全量混入（票面「映射只做在售场」）。
    空≠无（correctness F1）：``live_rows=None``=checkpoint 未知（**缺省**
    ——没读当期班的调用方不得凭缺省宣称「已知空」）→ 窗口内场不做兜底也
    **不撤现有 live 链**（``stats.degraded`` 记因）；``[]``=已知空 → 正常
    镜像真值撤链。universe 歧义不交 live 消歧（同 sid 空间，历史面多候选
    按票 77 口径进人工队列）。在售判据（窗、带门的解析）与身份审计共用，
    见 ``default_live_window`` / ``resolve_live``。

    存量复核（批 1：库存中的旧链接同样接受独立核验——别名可信度或对阵
    更正后，候选降级/确认/撤除都有版本留痕）：``recheck_linked``（mapping_sync
    每拍用）=**已有链行或曾被撤除**的场含活窗外一并按当前证据重解析（撤除
    后可自愈），从未有过链行的历史场仍冻结不解析；``scan_all``
    （``identity-audit --apply`` 用）=连从未链过的历史场也全量解析。``now``
    注入点供测试固定钟；缺省时每场取**处理到它时**的墙钟，不是开拍时刻。

    输入护栏（空≠无）：库里有**依赖 universe 的链**（非 live 来源、非人工），
    而 universe 读得出但为空——这次空读不可信，按降级零动作处理，不拿它撤链。
    只看这个前提，与同步模式、live 行无关：在售期「universe 空、live 行在场」
    是合法形态，那时库里只有 live 来源的链，不触发。部分为空的 universe 不在
    此列——缺的那几行的已确认链会被撤，行回来后下一拍自愈。判据只有
    :func:`empty_universe_degraded` 一份：身份审计（``identity_audit.review_links``）
    与同步同一口径——同一份输入同步是零动作，审计就不逐行给出「下一拍会撤链」
    的读数；赛果核验（``verify_link_evidence``）用它的 ``"any_link"`` 口径（比
    这里宽：人工/live 链也算依赖）——同步整次零动作的输入，核验一定不覆写核对。
    """
    stats = MappingSyncStats()
    if duck_con is None:
        stats.degraded = BRIDGE_UNAVAILABLE
        return stats
    try:
        universe = list(load_universe(duck_con))
        index = SidIndex.build(universe)
    except duckdb.Error as exc:
        logger.warning("mapping sync degraded, fixture_universe unavailable: {}", exc)
        stats.degraded = str(exc)
        return stats
    reason = empty_universe_degraded(conn, universe)
    if reason is not None:
        stats.degraded = reason
        logger.warning("mapping sync degraded: {}", stats.degraded)
        return stats
    index.unversioned = frozenset(_unversioned_links(conn))
    today = date.fromisoformat(fx_store.beijing_business_date())
    if live_business_dates is None:
        live_business_dates = default_live_window(today)
    live_window = frozenset(live_business_dates)
    # 扫描活窗（留案票 01①）：±2 天（live 兜底窗 ±1 外再加一天余量——
    # universe 行滞后补齐的次日仍可自动链）∪ 调用方显式声明的 live 窗
    # （声明的活日天然属活窗）；manual 行任何日期照常同步
    scan_window = frozenset(
        (today + timedelta(days=offset)).isoformat() for offset in (-2, -1, 0, 1, 2)
    ) | frozenset(live_business_dates)
    manual_ids = {
        int(row[0])
        for row in conn.execute(
            "SELECT fixture_id FROM source_match_links WHERE source = ? AND method = ?",
            (SRCT_SOURCE, METHOD_MANUAL),
        )
    }
    # 空≠无：None=checkpoint 未知（窗口内零动作不撤链）；[]/iterable=已知，正常兜底
    live_unknown = live_rows is None
    live_index = SidIndex.build(live_rows or ())
    live_index.unversioned = index.unversioned
    aliases: MappingABC[int, set[str]] = team_aliases or {}
    # 「曾有过链」取版本留痕而非当前行：撤除后的场仍在复核集里，输入恢复即自愈
    linked_ids: set[int] = (
        {
            int(row[0])
            for row in conn.execute(
                """
                SELECT DISTINCT fixture_id FROM source_match_link_events
                WHERE source = ? AND status = ?
                """,
                (SRCT_SOURCE, STATUS_LINKED),
            )
        }
        if recheck_linked
        else set()
    )
    for row in fx_store.fixtures_with_teams(conn):
        fixture_id = int(row["fixture_id"])
        # 无码场（business_date NULL）以开球日作时间信号——新非 JC 场不饿死
        in_window = (
            scan_all
            or fixture_id in linked_ids
            or str(row["business_date"] or "") in scan_window
            or (
                row["business_date"] is None
                and str(row["kickoff_utc"] or "")[:10]
                >= (today - timedelta(days=3)).isoformat()
            )
        )
        if not in_window and fixture_id not in manual_ids:
            stats.stale_skipped += 1
            continue
        stats.fixtures += 1
        home_variants, away_variants = name_variants(row, aliases)
        _sync_one_fixture(
            conn,
            index,
            live_index,
            live_unknown=live_unknown,
            live_window=live_window,
            scan_window=scan_window,
            row=row,
            home_variants=home_variants,
            away_variants=away_variants,
            stats=stats,
            now=now,
        )
    conn.commit()
    return stats


# ---- 链版本终点（quant-data-repair 票 02：错链已传播时逐条定位引用） ----
#: ``LinkVersionEnd.kind``：旧版本怎么结束的
END_WITHDRAWN = "withdrawn"  # 撤回：此后没有可用指向（撤除/歧义）
END_DEMOTED = "demoted"  # 降级：仍指向同一 sid，但确认作废（候选/拒绝）
END_REPOINTED = "repointed"  # 改指：确认仍在，指向换成了另一个 sid
LINK_VERSION_ENDS = (END_WITHDRAWN, END_DEMOTED, END_REPOINTED)


@dataclass(frozen=True)
class LinkVersionEnd:
    """
    一条已确认链版本的终点：旧版本在 ``[confirmed_at, ended_at)`` 内有效。

    终点=版本事件流里第一个让「已确认的指向」失效或改指的事件（撤回/降级/
    改指）。旧版本有效期间产生的下游事实可能引用了它——定位清单以此为窗口。
    同一个 sid 只是确认时刻刷新不算终点：链还是那条链，窗内事实引用的身份
    没变，列出来只是噪声。
    """

    fixture_id: int
    old_sid: str
    confirmed_at: str
    ended_at: str
    kind: str
    reason: str  # 终点那一粒版本事件的 reason 原文
    new_sid: str | None
    event_id: int


def _confirmed_version(row: sqlite3.Row) -> tuple[str, str] | None:
    """事件行若是「已确认的指向」→ (sid, 确认时刻)，否则 None。"""
    sid, confirmed = row["source_match_id"], row["confirmed_at"]
    if sid is None or confirmed is None or str(row["status"]) != STATUS_LINKED:
        return None
    return str(sid), str(confirmed)


def link_version_ends(
    conn: sqlite3.Connection,
    *,
    fixture_id: int | None = None,
    source_match_id: str | None = None,
    recorded_from: str | None = None,
    recorded_to: str | None = None,
) -> list[LinkVersionEnd]:
    """
    链版本的终点清单（只读）：哪些已确认指向在何时结束、怎么结束的。

    - ``fixture_id``：只看这一场；
    - ``source_match_id``：只看旧版本指向这个 sid 的终点（事件里曾指向过它
      的场都要走一遍版本流——改指之后终点落在别的 sid 上）；
    - ``recorded_from`` / ``recorded_to``：终点事件记录时刻的 ``[from, to)``
      窗（不给 sid 时的「这段时间里全部撤回/降级/改指」）。

    版本流只认 ``source_match_link_events``（append-only）：当前链行与最新
    事件不一致=未经版本化写入口改过，其确认不沿用，不在这里当版本。
    """
    # 候选场：给了 sid=事件里曾指向过该 sid 的场（终点事件本身可以指向别的
    # sid，时间窗留到逐版本判）；否则=（窗内）有过版本事件的场
    clauses = ["source = ?"]
    params: list[object] = [SRCT_SOURCE]
    if fixture_id is not None:
        clauses.append("fixture_id = ?")
        params.append(fixture_id)
    if source_match_id is not None:
        clauses.append("source_match_id = ?")
        params.append(source_match_id)
    else:
        if recorded_from is not None:
            clauses.append("recorded_at >= ?")
            params.append(recorded_from)
        if recorded_to is not None:
            clauses.append("recorded_at < ?")
            params.append(recorded_to)
    fixtures = [
        int(row[0])
        for row in conn.execute(
            "SELECT DISTINCT fixture_id FROM source_match_link_events"  # noqa: S608 子句=本函数内拼装的常量，值全参数绑定
            + f" WHERE {' AND '.join(clauses)} ORDER BY fixture_id",
            params,
        )
    ]
    ends: list[LinkVersionEnd] = []
    for candidate in fixtures:
        for old, new_version, event in _walk_versions(conn, candidate):
            ended_at = str(event["recorded_at"])
            if (recorded_from is not None and ended_at < recorded_from) or (
                recorded_to is not None and ended_at >= recorded_to
            ):
                continue
            if source_match_id is not None and old[0] != source_match_id:
                continue
            new_sid = new_version[0] if new_version is not None else None
            ends.append(
                LinkVersionEnd(
                    fixture_id=candidate,
                    old_sid=old[0],
                    confirmed_at=old[1],
                    ended_at=ended_at,
                    kind=_end_kind(event, new_version),
                    reason=str(event["reason"]),
                    new_sid=new_sid,
                    event_id=int(event["id"]),
                )
            )
    return ends


def _walk_versions(
    conn: sqlite3.Connection, fixture_id: int
) -> Iterator[tuple[tuple[str, str], tuple[str, str] | None, sqlite3.Row]]:
    """
    一场的版本游走。

    逐个「已确认版本 → 使它失效或改指的事件」产出 (旧版本 (sid, 确认时刻),
    事件后的事件版本（无确认=None), 事件行)。同 sid 的重新确认不产出。
    """
    current: tuple[str, str] | None = None
    events = conn.execute(
        """
        SELECT id, recorded_at, source_match_id, status, confirmed_at, reason
        FROM source_match_link_events
        WHERE fixture_id = ? AND source = ?
        ORDER BY id
        """,
        (fixture_id, SRCT_SOURCE),
    )
    for event in events:
        version = _confirmed_version(event)
        if current is None or (version is not None and version[0] == current[0]):
            # 首次确认，或同一个 sid 重新确认——后者的窗口起点不后移：链没变，
            # 自最早确认起的事实都可能引用它（有效窗取并集）
            current = version if current is None else current
            continue
        yield current, version, event
        current = version


def _end_kind(event: sqlite3.Row, new_version: tuple[str, str] | None) -> str:
    """终点性质：事件后没有可用指向=撤回（连指向都没了）或降级（指向还在、确认没了）；有=改指。"""
    if new_version is None:
        return END_WITHDRAWN if event["source_match_id"] is None else END_DEMOTED
    return END_REPOINTED


def srct_identity(
    conn: sqlite3.Connection, fixture_id: int, *, as_of: str | None = None
) -> SrctIdentity:
    """
    共享身份读取边界（批 1）：所有生产消费者经此读源T 身份。

    缺省读当前链行；``as_of`` 给定时按版本留痕复原**该时刻有效**的身份
    （确认生效时刻晚于 as_of 的=当时仍待核）——前向验收重现当时可用的
    身份，历史研究用事后确认的同场。被拒绝/待核/歧义各带原因返回，
    调用方不得回落自行匹配。
    """
    current = _prior_link(conn, fixture_id)
    if as_of is None:
        return identity_of(current, None)
    moment = _iso(as_of)
    changed_after = conn.execute(
        """
        SELECT 1 FROM source_match_link_events
        WHERE fixture_id = ? AND source = ? AND recorded_at > ?
        LIMIT 1
        """,
        (fixture_id, SRCT_SOURCE, moment),
    ).fetchone()
    row: sqlite3.Row | None = current
    if changed_after is not None or (
        current is not None and _iso(current["mapped_at"]) > moment
    ):
        # as_of 之后有过版本变化 → 复原 as_of 当时有效的版本（事件表不携
        # meta：比分冲突标签只对当前面有意义，as-of 一律按候选）
        row = conn.execute(
            """
            SELECT source_match_id, method, status, NULL AS meta, confirmed_at, evidence
            FROM source_match_link_events
            WHERE fixture_id = ? AND source = ? AND recorded_at <= ?
            ORDER BY recorded_at DESC, id DESC LIMIT 1
            """,
            (fixture_id, SRCT_SOURCE, moment),
        ).fetchone()
    # as_of 之后无变更 → 当前行即当时版本（未经写入口的行同样成立）
    return identity_of(row, moment)


def srct_sid_for_fixture_strict(
    conn: sqlite3.Connection, fixture_id: int, *, as_of: str | None = None
) -> str | None:
    """已确认 sid（候选/拒绝/歧义/缺链=None；``as_of`` 语义见 ``srct_identity``）。"""
    return srct_identity(conn, fixture_id, as_of=as_of).sid


def srct_sid_for_research(
    conn: sqlite3.Connection, fixture_id: int
) -> tuple[str | None, bool]:
    """
    历史研究读口：``(sid, 可否走旧查询兼容兜底)``。

    已确认→``(sid, False)``；完全无链行→``(None, True)``=明确标记的旧查询
    兼容（桥内两步法，旧报表可复现）；待核/拒绝/歧义→``(None, False)``——
    显式拒绝不得被查询期单侧推断覆盖（新严格消费不继承推断）。
    """
    identity = srct_identity(conn, fixture_id)
    return identity.sid, identity.state == STATE_UNLINKED


def research_sid_for_fixture_key(
    conn: sqlite3.Connection, home: str, away: str, kickoff_utc: str
) -> tuple[str | None, bool]:
    """
    **明确标记的历史研究**用的收盘提供方适配口：``(sid, 可否旧查询兼容)``。

    只供历史审计/复现（如延迟生存率审计的收盘提供方）——语义同
    ``srct_sid_for_research``：已确认给 sid；完全无链行才允许桥内两步兜底
    （旧报表可复现）；候选/拒绝/歧义不给也不兜。前向与正式消费用
    ``confirmed_sid_for_fixture_key``。
    """
    fixture_id = fx_store.fixture_id_by_key(conn, home, away, kickoff_utc)
    if fixture_id is None:
        return None, False
    return srct_sid_for_research(conn, fixture_id)


def confirmed_sid_resolver(
    conn: sqlite3.Connection, *, as_of: str | None = None
) -> Callable[[int], str | None]:
    """
    前向消费的 sid 解析器（``bind_quote_reads(resolve_sid=...)`` 注入口）。

    域内构造一次 reader 时用它替代散落的 lambda：只认已确认身份，
    ``as_of`` 钉决策时刻（缺省=当前最新确认）。
    """
    return lambda fixture_id: srct_sid_for_fixture_strict(conn, fixture_id, as_of=as_of)


def confirmed_sid_for_fixture_key(
    conn: sqlite3.Connection, home: str, away: str, kickoff_utc: str
) -> str | None:
    """
    运行面自然键（主客名 + 开球）→ 已确认 sid（收盘提供方注入缝适配口）。

    ``CloseProvider`` 只携队名与开球（注入缝协议不动）：经本库自然键定位
    fixture 后走同一条身份边界；多解/零链/未确认一律 None，不兜底。
    """
    fixture_id = fx_store.fixture_id_by_key(conn, home, away, kickoff_utc)
    return (
        srct_sid_for_fixture_strict(conn, fixture_id)
        if fixture_id is not None
        else None
    )


def link_state_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """链面状态计数（观测面日门输入；fixture × 源 恒一行）。"""
    counts: dict[str, int] = dict.fromkeys(
        (STATE_CONFIRMED, STATE_CANDIDATE, STATE_REJECTED, STATE_AMBIGUOUS), 0
    )
    for row in conn.execute(
        """
        SELECT source_match_id, method, status, meta, confirmed_at, evidence
        FROM source_match_links
        WHERE source = ?
        """,
        (SRCT_SOURCE,),
    ):
        counts[identity_of(row, None).state] += 1
    return counts


def independent_result(
    conn: sqlite3.Connection, fixture_id: int
) -> tuple[int, int] | None:
    """
    与源T sid 无关的正式赛果（非 ``srct`` 来源的 DrawResult）。

    候选不再写源T 赛果，但库存里可能留有旧宽松口径写入的 ``srct`` 行——
    它由同一 sid 派生，不能佐证自身身份，一律不作数。
    """
    row = conn.execute(
        """
        SELECT home_goals, away_goals FROM draw_results
        WHERE fixture_id = ? AND void = 0 AND source != ?
        """,
        (fixture_id, SRCT_SOURCE),
    ).fetchone()
    return (int(row["home_goals"]), int(row["away_goals"])) if row else None


def official_finals_by_fixture(
    conn: sqlite3.Connection,
    official_finals: MappingABC[int, tuple[int, int]] | None,
) -> dict[int, tuple[int, int]]:
    """官方完场（官方 matchId → 比分）→ fixture_id 键（经官方 MatchCode 对齐）。"""
    if not official_finals:
        return {}
    out: dict[int, tuple[int, int]] = {}
    for row in conn.execute(
        """
        SELECT fixture_id, source_match_id FROM match_codes
        WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
        """
    ):
        code = str(row["source_match_id"])
        if code.isascii() and code.isdigit():
            final = official_finals.get(int(code))
            if final is not None:
                out[int(row["fixture_id"])] = final
    return out


def settlement_check(
    result: tuple[int, int] | None, goals: tuple[int, int] | None
) -> Literal["ok", "mismatch", "unsettled"]:
    """独立赛果 × 目标 sid 终场：ok / mismatch / 任一侧缺席=unsettled。"""
    if result is None or goals is None:
        return "unsettled"
    return "ok" if result == goals else "mismatch"


class EvidenceCounts(TypedDict):
    """
    ``verify_link_evidence`` 的返回：全链计数 + 降级原因。

    ``degraded`` 非空=终面未知、**整次没写**（空≠无）：此时 ``ok`` /
    ``mismatch`` / ``rejected`` 恒为 0，已链行全部计入 ``unsettled``——那是
    「没核」的计数，不是核对结论。两种来由取值不同，调用方据此区分：语料桥
    缺席（:data:`BRIDGE_UNAVAILABLE`）与比赛全集读空（:func:`empty_universe_degraded`
    给出的原因）。``None``=核过并落账。
    """

    links: int
    confirmed: int
    pending: int
    rejected: int
    ok: int
    mismatch: int
    unsettled: int
    degraded: str | None


def _universe_with_goals(
    con: DuckCon,
) -> tuple[list[UniverseRow], dict[str, tuple[int, int]]]:
    """
    fixture_universe 读一次，出（映射投影行, sid → 终场）。

    投影与 ``load_universe`` 同一份（空集护栏的判据输入）；终场任一侧缺比分
    即无。护栏与比分必须出自同一次读：分两次读的话，两次之间全集可能变
    （silver 重建窗口）——护栏放行的是头一份快照，写库依据的却是后一份。
    终场不以开球为条件（开球缺行的比分此前照样参与核对，口径不变）。视图
    缺席抛 ``duckdb.Error``，由调用方处置。
    """
    universe: list[UniverseRow] = []
    goals: dict[str, tuple[int, int]] = {}
    for sid, home, away, kickoff, home_goals, away_goals in con.execute(
        """
        SELECT sid, home, away, kickoff, home_goals, away_goals FROM fixture_universe
        """
    ).fetchall():
        if home_goals is not None and away_goals is not None:
            goals[str(sid)] = (int(home_goals), int(away_goals))
        row = _universe_row(sid, home, away, kickoff)
        if row is not None:
            universe.append(row)
    return universe, goals


def _unchecked_counts(
    counts: EvidenceCounts, rows: Sequence[sqlite3.Row], reason: str
) -> EvidenceCounts:
    """
    终面未知的只报数（桥缺席 / 全集读空同一类处理）：已链行全部计入 unsettled。

    ``unsettled`` 在这里是「没核」的计数，不是核对结论——``ok`` / ``mismatch`` /
    ``rejected`` 保持入参里的 0。返回新 dict，不改入参。（不叫 unverified：
    那个词留给身份审计的别名依赖清单。）
    """
    confirmed = sum(1 for row in rows if row["confirmed_at"])
    return {
        **counts,
        "degraded": reason,
        "unsettled": len(rows),
        "confirmed": confirmed,
        "pending": len(rows) - confirmed,
    }


def verify_link_evidence(
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    official_finals: MappingABC[int, tuple[int, int]] | None = None,
) -> EvidenceCounts:
    """
    全链独立结算核对（批 1：核对的赛果只认独立来源；**比分不确认身份**）。

    独立赛果 = 非 ``srct`` 的正式 DrawResult，缺席时取体彩官方完场
    （``official_finals``：官方 matchId → 比分，编排层经
    ``ingest.uniform.final_scores`` 供入——分层契约本模块不 import ingest；
    按官方 MatchCode 对齐，与源T sid 无关）。× 目标 sid 的 fixture_universe
    终场 → ``meta.score_check``。比分在这里只做一件事——**定位冲突**：

    - 候选（``confirmed_at`` 为空）：相符仍只是候选（``pending``）；不符 →
      ``rejected``；无比分 → 待核。候选只能由双侧球队身份证据（字面名/
      人工别名的 ``primary_key``，或人工链）确认——单侧、同刻、比分相同
      都不够（续修规格批 1；复审反例：同主队同开球的错场可因官方比分恰好
      相等而被误确认）。
    - 已确认链：只记 ``meta.score_check``，不动确认——双侧直证不因行政
      改判作废，冲突进裁决队列。

    只在 ``score_check`` 变化时写，且是**条件更新 meta 一列**（行须仍是读到的
    快照）：整行回写会把并发重链的结果退回快照值，每拍全量重写也让写锁随
    链表规模增长。

    终面未知时只报数、**不写**（空≠无；返回的 ``degraded`` 带原因），两种来由：
    语料桥缺席（:data:`BRIDGE_UNAVAILABLE`），或桥在而比赛全集读成空、库里有
    已链行（:func:`empty_universe_degraded` 的 ``"any_link"`` 口径）——核验守的
    是「不拿未知覆盖已存核对」：人工链、live 来源的链的行上同样存着核对，所以
    任何带 sid 的已链行都算依赖，比同步的口径（只认靠全集解析出来的链）宽。有
    universe-backed 链时与同步同一句话——同步整次零动作，核验就不拿一次空读覆
    写已存的核对（否则已确认链的核对被刷成 ``unsettled``、被拒候选洗回普通
    候选，直到全集回来后的下一次核验才复原）；库里只有人工/live 链时同步照常
    （在售期「全集空、在售链在场」是合法形态），核验仍不覆写。库里没有已链行
    时没有可覆盖的核对，不降级也不写。
    """
    rows = conn.execute(
        """
        SELECT fixture_id, source_match_id, method, status, meta, confirmed_at
        FROM source_match_links
        WHERE source = ? AND status = ?
        ORDER BY fixture_id
        """,
        (SRCT_SOURCE, STATUS_LINKED),
    ).fetchall()
    counts: EvidenceCounts = {
        "links": len(rows),
        "confirmed": 0,
        "pending": 0,
        "rejected": 0,
        "ok": 0,
        "mismatch": 0,
        "unsettled": 0,
        "degraded": None,
    }
    if not rows:
        return counts
    if duck_con is None:
        # 桥缺席=终场未知（空≠无）：只报 unsettled 计数，不把「未知」写成
        # 事实去覆盖已存的核对（被拒的候选会在桥回来前读成待核）
        return _unchecked_counts(counts, rows, BRIDGE_UNAVAILABLE)
    universe, universe_goals = _universe_with_goals(duck_con)
    # any_link 口径：库里任何带 sid 的已链行（含人工链、live 链）行上都存着核对
    reason = empty_universe_degraded(conn, universe, dependents="any_link")
    if reason is not None:
        # 全集读空而库里有已链行=终面同样未知：与桥缺席同一类处理
        logger.warning("link evidence degraded, nothing written: {}", reason)
        return _unchecked_counts(counts, rows, reason)
    official = official_finals_by_fixture(conn, official_finals)
    for row in rows:
        fixture_id = int(row["fixture_id"])
        check = settlement_check(
            independent_result(conn, fixture_id) or official.get(fixture_id),
            universe_goals.get(str(row["source_match_id"])),
        )
        counts[check] += 1
        if row["confirmed_at"] is not None:
            counts["confirmed"] += 1
        else:
            counts["rejected" if check == "mismatch" else "pending"] += 1
        meta = load_meta(row["meta"])
        if meta.get("score_check") == check:
            continue
        meta["score_check"] = check
        conn.execute(
            """
            UPDATE source_match_links SET meta = ?
            WHERE fixture_id = ? AND source = ? AND source_match_id IS ?
              AND confirmed_at IS ? AND meta IS ?
            """,
            (
                json.dumps(meta, ensure_ascii=False),
                fixture_id,
                SRCT_SOURCE,
                row["source_match_id"],
                row["confirmed_at"],
                row["meta"],
            ),
        )
    conn.commit()
    return counts


@dataclass(frozen=True)
class LinkedSidTeams:
    """一条已链场次的身份对子输入（identity-alias 票 01）。"""

    sid: str
    fixture_id: int
    home_team_id: int
    away_team_id: int


def linked_sid_teams(
    conn: sqlite3.Connection, skip_team_ids: Collection[int]
) -> list[LinkedSidTeams]:
    """
    全部已链场次 → (sid, 主/客 team_id) 清单（identity-alias 票 01）。

    只读 own-table 查询，供编排层按 sid 读源T raw odds 页取英文名产
    (team_id, 英文名) 对子（对子落库归 team_align，ADR-0012 红线）。
    **只读已确认链**（批 1）：候选的英文名不得回流模型域（understat/
    FD join 依赖别名——错绑学出的别名比漏登记更危险）。
    ``skip_team_ids``=已持 srct_en 别名的队——队级幂等门，跳过后常态
    每拍近零读。不限活窗：历史链全量参与（首次回填面），队级跳过兜住
    成本。
    """
    skip = frozenset(skip_team_ids)
    rows = conn.execute(
        "\n".join(
            (
                "SELECT l.source_match_id sid, l.fixture_id,",
                "       f.home_team_id, f.away_team_id",
                "FROM source_match_links l",
                "JOIN fixtures f ON f.id = l.fixture_id",
                " ".join(("WHERE l.source = ? AND", CONFIRMED_LINK_SQL_ALIASED)),
            )
        ),
        (SRCT_SOURCE,),
    ).fetchall()
    return [
        LinkedSidTeams(
            sid=str(r["sid"]),
            fixture_id=int(r["fixture_id"]),
            home_team_id=int(r["home_team_id"]),
            away_team_id=int(r["away_team_id"]),
        )
        for r in rows
        if int(r["home_team_id"]) not in skip or int(r["away_team_id"]) not in skip
    ]


# IN 绑定分块（十年面 ~49k id 超 SQLite 绑定变量上限——老 999/新 32766，
# 统一按保守 900 分块）
_ID_CHUNK = 900


def _chunked(ids: Collection[int]) -> Iterator[tuple[int, ...]]:
    ordered = tuple(sorted(set(ids)))
    for i in range(0, len(ordered), _ID_CHUNK):
        yield ordered[i : i + _ID_CHUNK]


def srct_sids_for_fixtures(
    conn: sqlite3.Connection, fixture_ids: Collection[int]
) -> dict[int, str]:
    """批量版已确认 sid 读口（分块单查；UNIQUE(fixture_id, source) 保证同义）。"""
    out: dict[int, str] = {}
    for chunk in _chunked(fixture_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT fixture_id, source_match_id FROM source_match_links
            WHERE source = ? AND {CONFIRMED_LINK_SQL}
              AND fixture_id IN ({placeholders})
            """,  # noqa: S608
            (SRCT_SOURCE, *chunk),
        ).fetchall()
        out.update({int(r["fixture_id"]): str(r["source_match_id"]) for r in rows})
    return out


def joined_fixture_ids(
    conn: sqlite3.Connection, fixture_ids: Collection[int]
) -> set[int]:
    """
    广义 joined 批量判定（has_srct_link 的批量版，票 01 单一出处语义）。

    odds_api 历史链 ∪ **已确认** srct 链（批 1：候选无可消费的国际价，
    不算 joined）。候选面消费（轨二拍点等）用本入口，勿内联复写谓词——
    读源再切换时只改 mapping 一处。
    """
    out = set(srct_sids_for_fixtures(conn, fixture_ids))
    for chunk in _chunked(fixture_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT id FROM fixtures
            WHERE odds_api_event_id IS NOT NULL AND id IN ({placeholders})
            """,  # noqa: S608
            chunk,
        ).fetchall()
        out.update(int(r["id"]) for r in rows)
    return out


def has_srct_link(conn: sqlite3.Connection, fixture_id: int) -> bool:
    """Joined 判定单一出处：odds_api 历史行 ∪ 已确认 srct 链（候选不算）。"""
    row = conn.execute(
        "\n".join(
            (
                "SELECT f.odds_api_event_id,",
                "(SELECT 1 FROM source_match_links l",
                "WHERE l.fixture_id = f.id AND l.source = ?",
                "AND " + CONFIRMED_LINK_SQL_ALIASED,
                "LIMIT 1) AS linked",
                "FROM fixtures f WHERE f.id = ?",
            )
        ),
        (SRCT_SOURCE, fixture_id),
    ).fetchone()
    return row is not None and (
        row["odds_api_event_id"] is not None or row["linked"] is not None
    )


def source_identity_rows(
    con: DuckCon, sids: Collection[str]
) -> dict[str, tuple[str, str, str] | None]:
    """
    ``sid`` → 此刻的源侧身份事实 ``(主, 客, 开球)``（行缺席/开球缺=None）。

    形状与 :func:`identity_facts` 的前三项一致，供写入口在两次同步**之间**核对：
    链确认所依据的源侧对阵已变而同步还没跑，读到的数据同样属于旧身份。
    视图缺席抛 ``duckdb.Error``，由调用方处置。
    """
    out: dict[str, tuple[str, str, str] | None] = {}
    ordered = sorted(set(sids))
    for start in range(0, len(ordered), _ID_CHUNK):
        chunk = ordered[start : start + _ID_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        for sid, home, away, kickoff in con.execute(
            f"""
            SELECT sid, home, away, kickoff FROM fixture_universe
            WHERE sid IN ({placeholders})
            """,  # noqa: S608
            chunk,
        ).fetchall():
            row = _universe_row(sid, home, away, kickoff)
            out[str(sid)] = (
                (row.home, row.away, row.kickoff_bj.isoformat()) if row else None
            )
    return out


def is_live_shift_link(conn: sqlite3.Connection, fixture_id: int) -> bool:
    """Return True if the fixture has a confirmed ``origin='live_shift'`` link."""
    row = _prior_link(conn, fixture_id)
    if row is None or row["confirmed_at"] is None or row["status"] != STATUS_LINKED:
        return False
    return load_meta(row["meta"]).get("origin") == ORIGIN_LIVE_SHIFT


def _kickoff_matches_confirmed_fact(
    fixture_kickoff_utc: str, fact_kickoff: str, *, is_live_shift: bool
) -> bool:
    fixture_bj = fx_store.beijing_naive(fixture_kickoff_utc)
    if not is_live_shift:
        return fixture_bj.isoformat() == fact_kickoff
    try:
        fact_dt = datetime.fromisoformat(fact_kickoff)
    except ValueError:
        return False
    fact_bj = (
        fx_store.beijing_naive(fact_kickoff) if fact_dt.tzinfo is not None else fact_dt
    )
    return abs((fixture_bj - fact_bj).total_seconds()) <= LIVE_KICKOFF_MAX_DRIFT_SECONDS


def decision_teams(
    conn: sqlite3.Connection, fixture_id: int
) -> tuple[str, str, str] | None:
    """Read a certified pair only while both sides and competition agree."""
    row = _prior_link(conn, fixture_id)
    if row is None or identity_of(row, None).sid is None:
        return None
    meta = load_meta(row["meta"])
    facts = meta.get(CONFIRMED_FACTS)
    if (
        not isinstance(facts, list)
        or len(facts) != _FULL_FACTS
        or meta.get("score_check") == "mismatch"
        or not all(isinstance(x, str) and x for x in facts)
    ):
        return None
    home, away, kickoff, official_home, official_away, league, source_league = facts
    matches = conn.execute(
        """
        SELECT ht.canonical_name,at.canonical_name,c.name,f.kickoff_utc
        FROM fixtures f JOIN competitions c ON f.competition_id=c.id
        JOIN teams ht ON ht.id=f.home_team_id JOIN teams at ON at.id=f.away_team_id
        WHERE f.id=? AND NOT EXISTS (
         SELECT 1 FROM source_match_links WHERE fixture_id<>?
         AND source=? AND source_match_id=? AND confirmed_at IS NOT NULL)
    """,
        (fixture_id, fixture_id, SRCT_SOURCE, row["source_match_id"]),
    ).fetchone()
    if (
        matches is None
        or tuple(matches[:3]) != (official_home, official_away, league)
        or competition_verdict(league, source_league) != "same"
        or home == away
        or not _kickoff_matches_confirmed_fact(
            matches[3],
            kickoff,
            is_live_shift=meta.get("origin") == ORIGIN_LIVE_SHIFT,
        )
    ):
        return None
    return home, away, source_league


def identity_versions(
    conn: sqlite3.Connection, fixture_ids: Collection[int]
) -> dict[int, tuple[str | None, str | None]]:
    """
    fixture_id → 此刻的身份版本 ``(sid, 确认时刻)``（无链行的场次不出现）。

    供「读数据在事务外、落事实在短事务内」的写入口核对：此刻的版本与读到的不
    同=读后并发改链，读到的数据属于旧身份，不得落库。
    """
    out: dict[int, tuple[str | None, str | None]] = {}
    for chunk in _chunked(fixture_ids):
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT fixture_id, source_match_id, confirmed_at FROM source_match_links
            WHERE source = ? AND fixture_id IN ({placeholders})
            """,  # noqa: S608
            (SRCT_SOURCE, *chunk),
        ).fetchall()
        out.update(
            {
                int(r["fixture_id"]): (r["source_match_id"], r["confirmed_at"])
                for r in rows
            }
        )
    return out


def pending_srct_results(
    conn: sqlite3.Connection,
    now_iso: str,
    *,
    lookback_days: int = 7,
) -> list[sqlite3.Row]:
    """
    待出赛果场次（已开赛、无开奖、近 N 天）× 源T 链状态（票 76 物化输入）。

    返回行带 fixture_id/kickoff_utc/主客 canonical 名/联赛与 sid、确认时刻、链
    meta（unlinked/候选场 sid 为 NULL——CorpusScope 外差集与待核链同走 uniform
    官方兜底通道：批 1 起源T 赛果只从已确认链供给，候选不得写正式赛果；确认
    时刻是读到的身份版本，落事实前须原样核对——``identity_versions``；meta 里的
    ``confirmed_facts`` 用来核对源侧事实——``source_identity_rows``）。
    窗口语义与 uniform.candidate_business_dates 同源（票 44 待出推导）。
    """
    floor = (datetime.fromisoformat(now_iso) - timedelta(days=lookback_days)).isoformat(
        timespec="seconds"
    )
    return conn.execute(
        "\n".join(
            (
                "SELECT f.id AS fixture_id, f.kickoff_utc,",
                "       th.canonical_name AS home_name,",
                "       ta.canonical_name AS away_name,",
                "       c.name AS competition_name, c.tier AS competition_tier,",
                "       l.source_match_id AS sid, l.confirmed_at AS confirmed_at,",
                "       l.meta AS link_meta, l.method AS link_method",
                "FROM fixtures f",
                "JOIN teams th ON th.id = f.home_team_id",
                "JOIN teams ta ON ta.id = f.away_team_id",
                "JOIN competitions c ON c.id = f.competition_id",
                "LEFT JOIN draw_results d ON d.fixture_id = f.id",
                "LEFT JOIN source_match_links l ON l.fixture_id = f.id",
                "AND l.source = 'srct' AND " + CONFIRMED_LINK_SQL_ALIASED,
                "WHERE f.kickoff_utc <= ? AND f.kickoff_utc >= ? AND d.id IS NULL",
                "ORDER BY f.kickoff_utc",
            )
        ),
        (now_iso, floor),
    ).fetchall()


def jc_identity_consistency(
    conn: sqlite3.Connection, face_sids: dict[str, str]
) -> dict[str, Any]:
    """
    运行面前向链 × v2 目录面共享样本一致性（srct-identity-repair 批 1）。

    spec 验收面「旧链与新规则」：历史桥、运行 SourceMatchLink 和同一读口
    对共享样本一致。链路 = match_codes(kind='jingcai') → fixture →
    source_match_links(srct, **已确认**) 的 sid——候选/歧义行不是运行面的
    答案，不进比对；对照 ``face_sids``（v2 面读口
    ``jc_srct_identity.catalog_face_sids`` 供入——ADR-0008 两侧表 SQL 各归
    属主，本函数只碰自己拥有的两张表）。只报数不裁决，冲突逐例列出。
    """
    links = {
        int(row["fixture_id"]): str(row["source_match_id"])
        for row in conn.execute(
            "\n".join(
                (
                    "SELECT fixture_id, source_match_id FROM source_match_links",
                    f"WHERE source = ? AND {CONFIRMED_LINK_SQL}",
                )
            ),
            (SRCT_SOURCE,),
        )
    }
    shared = 0
    agree = 0
    run_only = 0
    conflicts: list[dict[str, str]] = []
    for row in conn.execute(
        """
        SELECT source_match_id AS jc_match_id, fixture_id FROM match_codes
        WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
        """
    ):
        jc_match_id = str(row["jc_match_id"])
        run_sid = links.get(int(row["fixture_id"]))
        catalog_sid = face_sids.get(jc_match_id)
        if run_sid is None:
            continue  # fixture 未链 srct（前向链未及）不进共享样本
        if catalog_sid is None:
            run_only += 1
            continue
        shared += 1
        if run_sid == catalog_sid:
            agree += 1
        else:
            conflicts.append(
                {
                    "jc_match_id": jc_match_id,
                    "run_sid": run_sid,
                    "catalog_sid": catalog_sid,
                }
            )
    return {
        "shared": shared,
        "agree": agree,
        "conflicts": conflicts,
        "run_linked_without_catalog": run_only,
    }


@dataclass(frozen=True)
class KickoffOverrides:
    """
    ``srct_kickoff_overrides`` 的返回：覆写表 + 降级原因。

    ``degraded`` 非空=这次读不出可信的覆写，``overrides`` 恒为空。调用方**不得**
    把它当「没有覆写」去发布——竞彩银层的 kickoff 冗余列会整体回落台账值（历史
    回填场为 NULL），要据原因让位。``None``=覆写可信，空表就是真的没有覆写。
    """

    overrides: dict[str, int]
    degraded: str | None = None


def srct_kickoff_overrides(
    conn: sqlite3.Connection, duck_con: DuckCon | None
) -> KickoffOverrides:
    """
    Jc matchId → 源T canonical 开球 epoch ms（票 77：jc_silver 冗余列改走映射）。

    链路 = match_codes(kind='jingcai') → fixture → **已确认** link sid →
    fixture_universe.kickoff（同包表，ADR-0008 归 data；批 1：候选不供
    标准开球）。

    读不出可信的覆写时 ``degraded`` 带原因、覆写表为空（降级的输入不发布，
    :class:`KickoffOverrides`），三种来由取值不同：语料桥缺席
    （:data:`BRIDGE_UNAVAILABLE`）；全集视图读不出（``duckdb.Error`` 原文，与
    ``sync_fixture_links`` 同一处置）；桥在、视图在而全集读成空、库里有带 sid 的
    已链行（:func:`empty_universe_degraded` 的 ``"any_link"`` 口径——人工链、live
    链的已确认行同样靠全集供开球）。库里没有已确认链时不读全集：没有依赖它的
    内容，空表就是真的没有覆写。
    """
    if duck_con is None:
        return KickoffOverrides({}, BRIDGE_UNAVAILABLE)
    links = {
        int(row["fixture_id"]): str(row["source_match_id"])
        for row in conn.execute(
            "\n".join(
                (
                    "SELECT fixture_id, source_match_id FROM source_match_links",
                    "WHERE source = ? AND " + CONFIRMED_LINK_SQL,
                )
            ),
            (SRCT_SOURCE,),
        )
    }
    if not links:
        return KickoffOverrides({})
    try:
        universe = list(load_universe(duck_con))
    except duckdb.Error as exc:
        logger.warning("kickoff overrides degraded, universe unavailable: {}", exc)
        return KickoffOverrides({}, str(exc))
    reason = empty_universe_degraded(conn, universe, dependents="any_link")
    if reason is not None:
        logger.warning("kickoff overrides degraded: {}", reason)
        return KickoffOverrides({}, reason)
    index = SidIndex.build(universe)
    overrides: dict[str, int] = {}
    for row in conn.execute(
        """
        SELECT source_match_id AS jc_match_id, fixture_id FROM match_codes
        WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
        """
    ):
        sid = links.get(int(row["fixture_id"]))
        if sid is None:
            continue
        universe = index.row_for(sid)
        if universe is None:
            continue
        moment = universe.kickoff_bj.replace(tzinfo=_BEIJING)
        overrides[str(row["jc_match_id"])] = int(moment.timestamp() * 1000)
    return KickoffOverrides(overrides)


@dataclass
class AuditBucket:
    """一联赛分桶（audit 聚合行，构建时可变）。"""

    competition: str
    tier: str
    total: int
    linked: int
    ambiguous: int
    unmapped: int

    @property
    def unmapped_rate(self) -> float:
        """未映射率（分母为桶内全部场次）。"""
        return self.unmapped / self.total if self.total else 0.0


CORE_TIER_UNMAPPED_THRESHOLD = 0.02  # 起步门：tier1 未映射 <2%（票 77）


def link_versions(conn: sqlite3.Connection, fixture_id: int) -> list[dict[str, Any]]:
    """该场 srct 链的版本留痕（时间升序；时点查询/复盘用）。"""
    return [
        {
            "recorded_at": str(row["recorded_at"]),
            "sid": row["source_match_id"],
            "method": row["method"],
            "status": str(row["status"]),
            "confirmed_at": row["confirmed_at"],
            "evidence": row["evidence"],
            "reason": str(row["reason"]),
        }
        for row in conn.execute(
            """
            SELECT recorded_at, source_match_id, method, status, confirmed_at,
                   evidence, reason
            FROM source_match_link_events
            WHERE fixture_id = ? AND source = ?
            ORDER BY recorded_at, id
            """,
            (fixture_id, SRCT_SOURCE),
        )
    ]


def isolate_links(
    conn: sqlite3.Connection,
    fixture_ids: Collection[int],
    *,
    reason: str,
    now: str | None = None,
    expected: MappingABC[int, tuple[Any, ...]] | None = None,
) -> list[int]:
    """
    把指定场次的链降回候选（期末复算的显式隔离动作）。

    期末复算发现发布结果与同输入全量复算不一致时，``identity-recompute
    --isolate`` 显式调用：清确认时刻与依据、留 ``meta.isolated`` 原因、
    追加版本事件；行与其余字段保留可追溯。返回实际降级的 fixture_id
    （无链行/已是候选的跳过）。

    ``expected``（期末复算供入）=隔离依据所在的已发布结果，fixture_id →
    ``(sid, 状态, 确认时刻)``：当前行与之不同（快照之后已被重链/确认/降级）
    的跳过——复算落后于生产时，不得拿旧快照去隔离已经更新的事实行。整段
    在一个写事务内完成（判读与降级之间不容并发改写）。
    """
    now_iso = _resolve_now(now)
    demoted: list[int] = []
    with atomic(conn):
        for fixture_id in sorted(set(fixture_ids)):
            prior = _prior_link(conn, fixture_id)
            if prior is None or prior["confirmed_at"] is None:
                continue
            if expected is not None and expected.get(fixture_id) != (
                prior["source_match_id"],
                identity_of(prior, None).state,
                prior["confirmed_at"],
            ):
                continue
            meta = load_meta(prior["meta"])
            meta.pop(CONFIRMED_FACTS, None)  # 降回候选：旧确认依据的事实随确认一起作废
            meta["isolated"] = reason
            _write_link(
                conn,
                fixture_id,
                sid=str(prior["source_match_id"]),
                method=str(prior["method"]),
                status=str(prior["status"]),
                meta=meta,
                confirmed_at=None,
                evidence=None,
                now=now_iso,
            )
            demoted.append(fixture_id)
    return demoted


def audit_mapping(conn: sqlite3.Connection) -> dict[str, Any]:
    """
    映射审计报告：源×联赛分桶未映射/歧义率 + 歧义人工队列 + 起步门。

    表空 = 同步从未跑过（``sync_pending`` 置位），此时分桶仍按未映射
    呈现（诚实计数，不伪装成通过）。
    """
    links: dict[int, sqlite3.Row] = {
        int(row["fixture_id"]): row
        for row in conn.execute(
            """
            SELECT fixture_id, status, meta FROM source_match_links
            WHERE source = ?
            """,
            (SRCT_SOURCE,),
        )
    }
    buckets: dict[str, AuditBucket] = {}
    ambiguous_queue: list[dict[str, Any]] = []
    for row in fx_store.fixtures_with_teams(conn):
        fixture_id = int(row["fixture_id"])
        name = str(row["competition_name"])
        bucket = buckets.setdefault(
            name,
            AuditBucket(
                competition=name,
                tier=str(row["competition_tier"]),
                total=0,
                linked=0,
                ambiguous=0,
                unmapped=0,
            ),
        )
        bucket.total += 1
        link = links.get(fixture_id)
        if link is None:
            bucket.unmapped += 1
        elif str(link["status"]) == STATUS_LINKED:
            bucket.linked += 1
        else:
            bucket.ambiguous += 1
            meta = json.loads(str(link["meta"] or "{}"))
            ambiguous_queue.append(
                {
                    "fixture_id": fixture_id,
                    "competition": name,
                    "home": str(row["home_name"]),
                    "away": str(row["away_name"]),
                    "kickoff_utc": str(row["kickoff_utc"]),
                    "candidates": meta.get("candidates", []),
                }
            )
    tier1 = [b for b in buckets.values() if b.tier == "tier1"]
    tier1_total = sum(b.total for b in tier1)
    tier1_unmapped = sum(b.unmapped for b in tier1)
    tier1_rate = (tier1_unmapped / tier1_total) if tier1_total else 0.0
    total = sum(b.total for b in buckets.values())
    return {
        "source": SRCT_SOURCE,
        "fixtures": total,
        "linked": sum(b.linked for b in buckets.values()),
        "ambiguous": sum(b.ambiguous for b in buckets.values()),
        "unmapped": sum(b.unmapped for b in buckets.values()),
        "sync_pending": not links and total > 0,
        "per_competition": {
            b.competition: {
                "tier": b.tier,
                "total": b.total,
                "linked": b.linked,
                "ambiguous": b.ambiguous,
                "unmapped": b.unmapped,
                "unmapped_rate": round(b.unmapped_rate, 4),
            }
            for b in sorted(buckets.values(), key=lambda b: b.competition)
        },
        "ambiguous_queue": sorted(ambiguous_queue, key=lambda item: item["fixture_id"]),
        "core_league_gate": {
            "tier1_unmapped_rate": round(tier1_rate, 4),
            "threshold": CORE_TIER_UNMAPPED_THRESHOLD,
            "pass": tier1_rate < CORE_TIER_UNMAPPED_THRESHOLD,
            "tier1_fixtures": tier1_total,
        },
    }


def _has_contract_semantics_column(conn: sqlite3.Connection) -> bool:
    cols = {
        str(row[1])
        for row in conn.execute("PRAGMA table_info(source_match_links)").fetchall()
    }
    return "contract_semantics" in cols


def confirmed_polymarket_links(
    conn: sqlite3.Connection,
) -> dict[str, tuple[int, str | None]]:
    """Return confirmed ``polymarket`` market_id -> ``(fixture_id, semantics)``."""
    has_sem = _has_contract_semantics_column(conn)
    sem_expr = "contract_semantics" if has_sem else "NULL AS contract_semantics"
    rows = conn.execute(
        f"""
        SELECT source_match_id, fixture_id, {sem_expr}
        FROM source_match_links
        WHERE source = 'polymarket'
          AND {CONFIRMED_LINK_SQL}
          AND source_match_id IS NOT NULL
        """  # noqa: S608 constant SQL fragment
    ).fetchall()
    return {
        str(row["source_match_id"]): (
            int(row["fixture_id"]),
            str(row["contract_semantics"])
            if row["contract_semantics"] is not None
            else None,
        )
        for row in rows
    }


def listed_polymarket_srct_sids(conn: sqlite3.Connection) -> frozenset[str]:
    """Return confirmed Source T sids linked to active mapped Polymarket fixtures."""
    if not _has_contract_semantics_column(conn):
        return frozenset()
    rows = conn.execute(
        """
        SELECT DISTINCT sr.source_match_id AS sid
        FROM source_match_links pm
        JOIN source_match_links sr ON sr.fixture_id = pm.fixture_id
        WHERE pm.source = 'polymarket'
          AND pm.status = 'linked' AND pm.confirmed_at IS NOT NULL
          AND COALESCE(pm.contract_semantics, 'unmapped_rule') != 'unmapped_rule'
          AND sr.source = 'srct'
          AND sr.status = 'linked' AND sr.confirmed_at IS NOT NULL
          AND sr.source_match_id IS NOT NULL
        """
    ).fetchall()
    return frozenset(str(row["sid"]) for row in rows if row["sid"])


def unlinked_fotmob_schedule_dates(
    conn: sqlite3.Connection,
    *,
    at: datetime,
    horizon_days: int = 3,
) -> list[str]:
    """Return sorted ``YYYYMMDD`` UTC dates for upcoming fixtures unlinked in fotmob."""
    lo = at - timedelta(hours=6)
    hi = at + timedelta(days=horizon_days)
    rows = conn.execute(
        """
        SELECT f.id, f.kickoff_utc
        FROM fixtures f
        LEFT JOIN source_match_links fm
          ON fm.fixture_id = f.id AND fm.source = 'fotmob' AND fm.status = 'linked'
        WHERE fm.fixture_id IS NULL
        """,
    ).fetchall()
    dates: set[str] = set()
    for row in rows:
        ko_dt = fx_store.kickoff_to_utc(str(row["kickoff_utc"]))
        if ko_dt is not None and lo <= ko_dt <= hi:
            dates.add(ko_dt.strftime("%Y%m%d"))
    return sorted(dates)


def confirmed_fotmob_targets(
    conn: sqlite3.Connection,
    *,
    at: datetime | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Return ``(fotmob_match_ids, {fotmob_id: srct_sid})`` for linked fixtures."""
    rows = conn.execute(
        """
        SELECT ext.source_match_id AS ext_id,
               ext.confirmed_at AS ext_confirmed_at,
               f.kickoff_utc AS kickoff_utc,
               sr.source_match_id AS sid,
               sr.confirmed_at AS sr_confirmed_at
        FROM source_match_links ext
        JOIN fixtures f ON f.id = ext.fixture_id
        LEFT JOIN source_match_links sr
          ON sr.fixture_id = ext.fixture_id
         AND sr.source = 'srct'
         AND sr.status = 'linked'
         AND sr.confirmed_at IS NOT NULL
         AND sr.source_match_id IS NOT NULL
        WHERE ext.source = 'fotmob'
          AND ext.status = 'linked'
          AND ext.confirmed_at IS NOT NULL
          AND ext.source_match_id IS NOT NULL
        """,
    ).fetchall()
    hi = at + timedelta(days=2) if at is not None else None
    match_ids: set[str] = set()
    sids_by_ext: dict[str, set[str]] = {}
    for row in rows:
        if at is not None and hi is not None:
            ko_dt = fx_store.kickoff_to_utc(str(row["kickoff_utc"]))
            ext_dt = fx_store.kickoff_to_utc(str(row["ext_confirmed_at"]))
            if ko_dt is None or ext_dt is None or ext_dt > at or not (at < ko_dt <= hi):
                continue
        ext_id = str(row["ext_id"])
        match_ids.add(ext_id)
        if row["sid"] is not None:
            if at is not None:
                sr_dt = (
                    fx_store.kickoff_to_utc(str(row["sr_confirmed_at"]))
                    if row["sr_confirmed_at"] is not None
                    else None
                )
                if sr_dt is None or sr_dt > at:
                    continue
            sids_by_ext.setdefault(ext_id, set()).add(str(row["sid"]))
    sid_map = {
        mid: next(iter(sids)) for mid, sids in sids_by_ext.items() if len(sids) == 1
    }
    return sorted(match_ids), sid_map


def confirmed_external_links(
    conn: sqlite3.Connection, source: str, *, at: datetime | None = None
) -> dict[str, str]:
    """Return confirmed ``external_match_id -> srct_sid`` for a secondary source."""
    rows = conn.execute(
        """
        SELECT ext.source_match_id AS ext_id, sr.source_match_id AS sid
        FROM source_match_links ext
        JOIN source_match_links sr ON sr.fixture_id = ext.fixture_id
        JOIN fixtures f ON f.id=ext.fixture_id
        WHERE ext.source = ?
          AND (? IS NULL OR (julianday(ext.confirmed_at)<=julianday(?)
               AND julianday(sr.confirmed_at)<=julianday(?)
               AND julianday(f.kickoff_utc)>julianday(?)
               AND julianday(f.kickoff_utc)<=julianday(?,'+2 days')) )
          AND ext.status = 'linked' AND ext.confirmed_at IS NOT NULL
          AND ext.source_match_id IS NOT NULL
          AND sr.source = 'srct'
          AND sr.status = 'linked' AND sr.confirmed_at IS NOT NULL
          AND sr.source_match_id IS NOT NULL
        """,
        (source, *([at.isoformat() if at else None] * 5)),
    ).fetchall()
    links: dict[str, set[str]] = {}
    for row in rows:
        links.setdefault(str(row["ext_id"]), set()).add(str(row["sid"]))
    return {mid: next(iter(sids)) for mid, sids in links.items() if len(sids) == 1}


def _resolve_unique_team_id(
    conn: sqlite3.Connection,
    raw_name: str,
    name_to_ids: MappingABC[str, set[int]],
) -> int | None:
    """Resolve team name deterministically only when uniquely matched."""
    cleaned = raw_name.strip()
    if not cleaned:
        return None
    hits = name_to_ids.get(cleaned)
    if hits is not None and len(hits) == 1:
        return next(iter(hits))
    return None


def materialize_controlled_shift_fixtures(  # noqa: C901
    conn: sqlite3.Connection,
    live_rows: Sequence[UniverseRow],
    *,
    team_aliases: MappingABC[int, set[str]] | None = None,
    listed_polymarket_sids: Collection[str] = (),
) -> int:
    """
    Materialize controlled non-Sporttery fixtures into ``fixtures`` (MD-04 / Ex-2).

    Strict inclusion policy (M-1):
    - Admits ONLY rows in ``CorpusScope 15`` (via ``scope_label_of``) OR explicitly
      linked in ``listed_polymarket_sids``. Tail leagues (e.g. 印度超/泰乙) are skipped.
    - Resolves both teams deterministically against existing ``teams.canonical_name``
      and unambiguous ``team_aliases`` (no fuzzy matching).
    - Reuses existing compatible fixtures within ``±12h`` to avoid duplicates.
    """
    if not live_rows:
        return 0
    pm_sids = {str(s).strip() for s in listed_polymarket_sids if str(s).strip()}
    name_to_ids: dict[str, set[int]] = {}
    for row in conn.execute("SELECT id, canonical_name FROM teams").fetchall():
        tid = int(row["id"])
        cname = str(row["canonical_name"]).strip()
        if cname:
            name_to_ids.setdefault(cname, set()).add(tid)
        if team_aliases and tid in team_aliases:
            for alias in team_aliases[tid]:
                a_clean = alias.strip()
                if a_clean:
                    name_to_ids.setdefault(a_clean, set()).add(tid)

    created = 0
    with atomic(conn):
        for row in live_rows:
            scoped_league = scope_label_of(row.league) if row.league else None
            in_pm = row.sid in pm_sids
            if scoped_league is None and not in_pm:
                continue
            home_id = _resolve_unique_team_id(conn, row.home, name_to_ids)
            away_id = _resolve_unique_team_id(conn, row.away, name_to_ids)
            if home_id is None or away_id is None or home_id == away_id:
                continue
            ko_utc = (
                row.kickoff_bj.replace(tzinfo=_BEIJING)
                .astimezone(UTC)
                .isoformat(timespec="seconds")
            )
            if (
                fx_store.find_compatible_fixture_for_teams(
                    conn, home_id, away_id, ko_utc, tolerance_hours=12.0
                )
                is not None
            ):
                continue
            comp_label = scoped_league or row.league.strip()
            if not comp_label:
                continue
            canonical_comp = JC_LEAGUE_ALIASES.get(comp_label, comp_label)
            tier = Tier.TIER1 if canonical_comp in TIER1_COMPETITIONS else Tier.TIER2
            comp_id = fx_store.upsert_competition(conn, canonical_comp, tier=tier)
            fx_store.upsert_fixture(conn, comp_id, ko_utc, home_id, away_id)
            created += 1
    return created


def _fotmob_team_name_index(conn: sqlite3.Connection) -> dict[str, set[int]]:
    """Build normalized team-name -> team_id set from ``teams`` and ``team_aliases``."""
    index: dict[str, set[int]] = {}
    for row in conn.execute("SELECT id, canonical_name FROM teams").fetchall():
        norm = str(row[1]).strip().lower()
        if norm:
            index.setdefault(norm, set()).add(int(row[0]))
    for row in conn.execute(
        "SELECT team_id, alias FROM team_aliases "
        "WHERE source IN ('srct_en', 'srct', 'odds_api', 'manual', 'fotmob')"
    ).fetchall():
        norm = str(row[1]).strip().lower()
        if norm:
            index.setdefault(norm, set()).add(int(row[0]))
    return index


def _collect_fotmob_candidates(
    schedule_matches: Sequence[MappingABC[str, Any]],
    fixtures: Sequence[tuple[int, int, int, datetime | None]],
    name_idx: MappingABC[str, set[int]],
    tol_seconds: float,
) -> tuple[dict[int, list[str]], dict[str, set[int]], int]:
    candidates_by_fixture: dict[int, list[str]] = {}
    fixtures_by_mid: dict[str, set[int]] = {}
    unmatched = 0
    for item in schedule_matches:
        mid = str(item.get("id") or item.get("match_id") or "").strip()
        home_raw = str(item.get("home_name") or item.get("home") or "").strip().lower()
        away_raw = str(item.get("away_name") or item.get("away") or "").strip().lower()
        ko_raw = item.get("kickoff_utc") or item.get("kickoff")
        ko_dt = fx_store.kickoff_to_utc(str(ko_raw)) if ko_raw else None
        home_ids = name_idx.get(home_raw, set())
        away_ids = name_idx.get(away_raw, set())
        if not mid or ko_dt is None or len(home_ids) != 1 or len(away_ids) != 1:
            unmatched += 1
            continue
        hid, aid = next(iter(home_ids)), next(iter(away_ids))
        hits = [
            fid
            for fid, f_hid, f_aid, f_ko in fixtures
            if f_hid == hid
            and f_aid == aid
            and f_ko is not None
            and abs((f_ko - ko_dt).total_seconds()) <= tol_seconds
        ]
        if not hits:
            unmatched += 1
            continue
        for fid in hits:
            candidates_by_fixture.setdefault(fid, []).append(mid)
            fixtures_by_mid.setdefault(mid, set()).add(fid)
    return candidates_by_fixture, fixtures_by_mid, unmatched


def auto_link_fotmob_schedule(
    conn: sqlite3.Connection,
    schedule_matches: Sequence[MappingABC[str, Any]],
    *,
    tolerance_minutes: int = 10,
    now: str | None = None,
) -> dict[str, int]:
    """
    Auto-link FotMob daily schedule items via deterministic ``srct_en`` + ``±10m`` gate.

    - Bijection ``1:1`` guard: both multi-candidate forward hits (``fid -> mids``) and
      reverse collisions where multiple local ``Fixture``s claim the same external
      FotMob ``match_id`` (including pre-existing linked rows) are written as
      ``status='ambiguous'`` for human review, never force-linked.
    - Existing ``linked`` or ``manual`` links are strictly preserved.
    """
    ts = now or utc_now_iso()
    name_idx = _fotmob_team_name_index(conn)
    fixtures = [
        (int(r[0]), int(r[1]), int(r[2]), fx_store.kickoff_to_utc(str(r[3])))
        for r in conn.execute(
            "SELECT id, home_team_id, away_team_id, kickoff_utc FROM fixtures"
        ).fetchall()
    ]
    existing_rows = conn.execute(
        "SELECT fixture_id, status, method, source_match_id "
        "FROM source_match_links WHERE source = 'fotmob'"
    ).fetchall()
    existing_links: dict[int, tuple[str, str | None]] = {
        int(r[0]): (str(r[1]), str(r[2]) if r[2] is not None else None)
        for r in existing_rows
    }
    candidates_by_fixture, fixtures_by_mid, unmatched = _collect_fotmob_candidates(
        schedule_matches, fixtures, name_idx, float(tolerance_minutes) * 60.0
    )
    for r in existing_rows:
        if str(r[1]) == "linked" and r[3] is not None:
            ext_mid = str(r[3]).strip()
            if ext_mid:
                fixtures_by_mid.setdefault(ext_mid, set()).add(int(r[0]))

    stats = {
        "linked": 0,
        "ambiguous": 0,
        "skipped_existing": 0,
        "unmatched": unmatched,
    }

    for fid, mids in candidates_by_fixture.items():
        prev = existing_links.get(fid)
        if prev is not None and (prev[0] == "linked" or prev[1] == "manual"):
            stats["skipped_existing"] += 1
            continue
        uniq_mids = list(dict.fromkeys(mids))
        if len(uniq_mids) == 1 and len(fixtures_by_mid.get(uniq_mids[0], ())) == 1:
            conn.execute(
                """
                INSERT INTO source_match_links (
                    fixture_id, source, source_match_id, method, status,
                    meta, mapped_at, confirmed_at, evidence
                ) VALUES (?, 'fotmob', ?, 'kickoff_exact', 'linked', ?, ?, ?, ?)
                ON CONFLICT(fixture_id, source) DO UPDATE SET
                    source_match_id = excluded.source_match_id,
                    method = excluded.method,
                    status = excluded.status,
                    meta = excluded.meta,
                    mapped_at = excluded.mapped_at,
                    confirmed_at = excluded.confirmed_at,
                    evidence = excluded.evidence
                """,
                (
                    fid,
                    uniq_mids[0],
                    json.dumps({"auto_linker": "srct_en_kickoff_10m"}),
                    ts,
                    ts,
                    "fotmob_schedule_auto",
                ),
            )
            stats["linked"] += 1
        else:
            collision_fids = sorted(
                {
                    other_fid
                    for mid in uniq_mids
                    for other_fid in fixtures_by_mid.get(mid, ())
                }
            )
            meta_payload: dict[str, object] = {"candidates": uniq_mids}
            if len(collision_fids) > 1:
                meta_payload["collision_fixtures"] = collision_fids
            conn.execute(
                """
                INSERT INTO source_match_links (
                    fixture_id, source, source_match_id, method, status,
                    meta, mapped_at, confirmed_at, evidence
                ) VALUES (?, 'fotmob', NULL, NULL, 'ambiguous', ?, ?, NULL, ?)
                ON CONFLICT(fixture_id, source) DO UPDATE SET
                    source_match_id = NULL,
                    method = NULL,
                    status = 'ambiguous',
                    meta = excluded.meta,
                    mapped_at = excluded.mapped_at,
                    confirmed_at = NULL,
                    evidence = excluded.evidence
                """,
                (
                    fid,
                    json.dumps(meta_payload),
                    ts,
                    "fotmob_schedule_ambiguous",
                ),
            )
            stats["ambiguous"] += 1
    return stats


__all__ = [
    "META_COMPETITION_CONFLICT",
    "UNIVERSE_EMPTY_MANUAL_LIVE_ONLY",
    "AuditBucket",
    "EvidenceCounts",
    "KickoffOverrides",
    "MappingSyncStats",
    "Resolution",
    "SidIndex",
    "SrctIdentity",
    "UniverseResultRow",
    "UniverseRow",
    "audit_mapping",
    "auto_link_fotmob_schedule",
    "competition_verdict",
    "confirmed_external_links",
    "confirmed_fotmob_targets",
    "confirmed_polymarket_links",
    "confirmed_sid_for_fixture_key",
    "confirmed_sid_resolver",
    "has_kickoff_conflict",
    "has_srct_link",
    "identity_facts",
    "identity_of",
    "independent_result",
    "isolate_links",
    "kickoff_conflicts",
    "link_state_counts",
    "link_versions",
    "listed_polymarket_srct_sids",
    "live_universe_rows",
    "load_meta",
    "load_universe",
    "materialize_controlled_shift_fixtures",
    "normalize_instant",
    "official_finals_by_fixture",
    "research_sid_for_fixture_key",
    "source_identity_rows",
    "srct_identity",
    "srct_kickoff_overrides",
    "srct_sid_for_fixture_strict",
    "srct_sid_for_research",
    "sync_fixture_links",
    "unlinked_fotmob_schedule_dates",
    "verify_link_evidence",
]
