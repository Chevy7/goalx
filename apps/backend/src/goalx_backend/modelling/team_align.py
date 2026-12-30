"""
球队名对齐层（票 25）：fd 训练域英文名 ↔ 竞彩预测域。

fd（football-data.co.uk）用缩写英文名（Man United、Nott'm Forest、Ath
Madrid）；竞彩场次的 canonical 队名是中文，但 odds_api join 时事件英文队名
会持久化进 team_aliases（source=odds_api）。本模块提供确定性规范化与三级
匹配（精确 → 规范化等价 → 词元子集唯一命中），把训练域名字解析到预测域
team，或反向把 fixture 球队映射到模型工件里的训练域队名；并输出五大 hist
队名对当前别名的覆盖率与缺口报告。

人工覆盖：team_aliases(source=manual) 参与同一索引，写入即生效；重跑幂等
（全部 INSERT OR IGNORE / 只读查询）。
"""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field

from goalx_backend.data import fixtures as fx_store
from goalx_backend.data import identity_exclusions as ix_store
from goalx_backend.data import results as rs_store
from goalx_backend.db import atomic, table_exists

# identity 票 02：align-report 辅线守门阈值——覆盖率低于此值报 degraded
# （起步 0.95，达标后收紧）
ALIGNMENT_DEGRADED_COVERAGE = 0.95

# 俱乐部法律形态词元（两侧都剥离，使 "FC Koln"↔"Koln" 等价）
STRIP_TOKENS = frozenset(
    {
        "fc",
        "cf",
        "afc",
        "cfc",
        "ac",
        "as",
        "ca",
        "cd",
        "sc",
        "ss",
        "sk",
        "bk",
        "fk",
        "if",
        "ud",
        "sd",
        "us",
        "sv",
        "vfb",
        "vfl",
        "de",
    }
)

# fd 缩写 → 规范展开（键值均为规范化后的全名串；词元子集覆盖不了的情形）
ABBREVIATIONS: dict[str, str] = {
    "man united": "manchester united",
    "man city": "manchester city",
    "nottm forest": "nottingham forest",
    "wolves": "wolverhampton",
    "spurs": "tottenham",
    "ein frankfurt": "eintracht frankfurt",
    "m gladbach": "borussia monchengladbach",
    "mgladbach": "borussia monchengladbach",
    "gladbach": "borussia monchengladbach",
    "ath bilbao": "athletic bilbao",
    "ath madrid": "atletico madrid",
    "paris sg": "paris saint germain",
    "psg": "paris saint germain",
    "inter": "inter milan",
    "internazionale": "inter milan",
    "espanol": "espanyol",
    "hamburger": "hamburg",
    "st etienne": "saint etienne",
    "stoke": "stoke city",
}


def normalize_team_name(name: str) -> str:
    """
    确定性规范化：去重音 → 小写 → 去标点 → 剥离法律词元/纯数字 → 缩写展开。

    返回空格连接的词元串；同名恒同值（幂等）。
    """
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = "".join(c for c in decomposed if not unicodedata.combining(c))
    lowered = ascii_only.lower()
    # 撇号直接删除（Nott'm→nottm），其余标点转空格
    no_apostrophe = lowered.replace("'", "")
    cleaned = "".join(c if c.isalnum() else " " for c in no_apostrophe)
    tokens = [
        t for t in cleaned.split() if t and t not in STRIP_TOKENS and not t.isdigit()
    ]
    joined = " ".join(tokens)
    expanded = ABBREVIATIONS.get(joined, joined)
    return expanded


@dataclass(frozen=True)
class NameIndex:
    """名字 → id 的三级匹配索引（exact → normalized → token-subset 唯一）。"""

    entries: dict[int, str]  # id → 原名（报告用）
    _normalized: dict[str, int] = field(default_factory=dict)
    _tokens: dict[tuple[str, ...], int] = field(default_factory=dict)

    @classmethod
    def build(cls, names_to_id: dict[str, int]) -> NameIndex:
        """Build an index; later duplicate ids for one name are ignored (first wins)."""
        entries: dict[int, str] = {}
        normalized_index: dict[str, int] = {}
        for name, target in names_to_id.items():
            entries[target] = name
            normalized_index.setdefault(normalize_team_name(name), target)
        token_index: dict[tuple[str, ...], int] = {}
        for normalized, target in normalized_index.items():
            token_index.setdefault(tuple(normalized.split()), target)
        return cls(entries=entries, _normalized=normalized_index, _tokens=token_index)

    def resolve_exact(self, name: str) -> int | None:
        """
        前两级 only（exact → normalized）；词元子集层不开放。

        供消费方做域门（correctness-review F1）：词元子集层是松配层，
        单词元查询可唯一子集命中长名候选（Rangers ⊂ Queens Park Rangers）——
        跨域消费面（查询名可能来自索引覆盖域之外）必须自证查询域后再走
        ``resolve``，或退到本方法只许精确两级。
        """
        return self._normalized.get(normalize_team_name(name))

    def resolve(self, name: str) -> int | None:
        """Resolve a name to an id; ambiguity across teams yields None."""
        exact = self.resolve_exact(name)
        if exact is not None:
            return exact
        key = set(normalize_team_name(name).split())
        if not key:
            return None
        hits: set[int] = {
            target
            for tokens, target in self._tokens.items()
            if key < set(tokens) or set(tokens) < key
        }
        if len(hits) == 1:
            return hits.pop()
        return None


def alias_index(conn: sqlite3.Connection) -> NameIndex:
    """team_aliases 全量（含 manual）构建的解析索引；排除名单行不进索引。"""
    names: dict[str, int] = {}
    rows = conn.execute(
        f"""
        SELECT ta.team_id, ta.alias FROM team_aliases ta
        WHERE {ix_store.ALIAS_FILTER_SQL}
        ORDER BY ta.id
        """,  # noqa: S608 过滤片段=identity_exclusions 模块常量，值全参数化
    ).fetchall()
    for row in rows:
        names.setdefault(str(row["alias"]), int(row["team_id"]))
    return NameIndex.build(names)


def match_model_team(model_teams: list[str], aliases: list[str]) -> str | None:
    """
    反向映射：fixture 的别名列表 → 模型工件中的训练域队名。

    以模型队名建索引，逐别名解析；全部别名都未命中或跨队歧义返回 None。
    """
    index = NameIndex.build({name: pos for pos, name in enumerate(model_teams)})
    for alias in aliases:
        pos = index.resolve(alias)
        if pos is not None:
            return model_teams[pos]
    return None


@dataclass
class AlignmentReport:
    """五大 hist 队名 ↔ 当前别名的覆盖率报告（票 25 验收）。"""

    per_competition: dict[str, dict[str, int]] = field(default_factory=dict)
    unmatched: list[dict[str, str]] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        """全部 hist 队名的总体映射覆盖率（0..1）。"""
        total = sum(comp["total"] for comp in self.per_competition.values())
        matched = sum(comp["matched"] for comp in self.per_competition.values())
        return matched / total if total else 0.0

    @property
    def status(self) -> str:
        """覆盖率守门（identity 票 02）：< 阈值 → degraded。"""
        return "degraded" if self.coverage < ALIGNMENT_DEGRADED_COVERAGE else "ok"


def build_alignment_report(conn: sqlite3.Connection) -> AlignmentReport:
    """逐联赛报告 hist 队名解析覆盖率；未匹配清单逐条列出（明确可查）。"""
    report = AlignmentReport()
    index = alias_index(conn)
    rows = rs_store.hist_team_names(conn)
    by_comp: dict[str, list[str]] = {}
    for row in rows:
        by_comp.setdefault(str(row["competition"]), []).append(str(row["team"]))
    for competition, teams in by_comp.items():
        matched = 0
        for team in teams:
            if index.resolve(team) is not None:
                matched += 1
            else:
                report.unmatched.append({"competition": competition, "team": team})
        report.per_competition[competition] = {
            "total": len(teams),
            "matched": matched,
        }
    return report


def backfill_aliases_from_events(
    conn: sqlite3.Connection,
    events: list[tuple[str, str, str]],
) -> int:
    """
    从 (event_id, home_team, away_team) 回填 team_aliases(source=odds_api)。

    事件按 fixtures.odds_api_event_id 关联到已 join 场次；幂等（重复写忽略）。
    返回新增别名数。
    """
    if not events:
        return 0
    by_event = {event_id: (home, away) for event_id, home, away in events}
    rows = fx_store.fixtures_for_events(conn, list(by_event))
    added = 0
    for row in rows:
        names = by_event.get(str(row["odds_api_event_id"]))
        if names is None:
            continue
        for team_id, alias in (
            (int(row["home_team_id"]), names[0]),
            (int(row["away_team_id"]), names[1]),
        ):
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
                VALUES (?, 'odds_api', ?)
                """,
                (team_id, alias),
            )
            if cur.rowcount > 0:
                added += 1
    return added


def set_manual_alias(conn: sqlite3.Connection, team: str, alias: str) -> None:
    """人工覆盖：给 canonical 球队追加 manual 别名（即时生效，票 25）。"""
    row = fx_store.find_team_by_name(conn, team)
    if row is None:
        raise LookupError(f"球队不存在: {team}")
    conn.execute(
        """
        INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
        VALUES (?, 'manual', ?)
        """,
        (int(row["id"]), alias),
    )
    conn.commit()


def odds_api_aliases_for_team(conn: sqlite3.Connection, team_id: int) -> set[str]:
    """该 canonical 队已知的 Odds API 侧英文名集合（join 匹配用；排除名单行不进）。"""
    return {
        str(row["alias"])
        for row in conn.execute(
            f"""
            SELECT ta.alias FROM team_aliases ta
            WHERE ta.team_id = ? AND ta.source = 'odds_api'
              AND {ix_store.ALIAS_FILTER_SQL}
            """,  # noqa: S608 过滤片段=模块常量，值全参数化
            (team_id,),
        )
    }


def ordered_english_aliases_for_team(
    conn: sqlite3.Connection, team_id: int
) -> list[str]:
    """
    该 canonical 队的英文/人工别名列表（优先级：manual → srct_en → odds_api）。

    Bug 5：情报采集不再硬依赖已退场的 ``odds_api`` 别名，优先复用人工核准
    与源T 英文名（排除名单行仍由 ``ALIAS_FILTER_SQL`` 过滤）。
    """
    rows = conn.execute(
        f"""
        SELECT ta.alias, ta.source FROM team_aliases ta
        WHERE ta.team_id = ? AND ta.source IN ('manual', 'srct_en', 'odds_api')
          AND {ix_store.ALIAS_FILTER_SQL}
        ORDER BY CASE ta.source
            WHEN 'manual' THEN 0
            WHEN 'srct_en' THEN 1
            ELSE 2
        END, ta.alias
        """,  # noqa: S608 过滤片段=模块常量，值全参数化
        (team_id,),
    ).fetchall()
    return [str(row["alias"]) for row in rows]


def record_odds_api_alias(conn: sqlite3.Connection, team_id: int, alias: str) -> None:
    """Join 命中时回填一条 Odds API 别名（幂等；排除名单行不再学回）。"""
    if ix_store.alias_excluded(conn, team_id, alias, "odds_api"):
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
        VALUES (?, 'odds_api', ?)
        """,
        (team_id, alias),
    )


def record_propline_alias(conn: sqlite3.Connection, team_id: int, alias: str) -> None:
    """Join 命中时回填一条 PropLine 侧英文名（幂等；排除名单行不再学回，批 0）。"""
    if ix_store.alias_excluded(conn, team_id, alias, "propline"):
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
        VALUES (?, 'propline', ?)
        """,
        (team_id, alias),
    )


def record_srct_aliases(
    conn: sqlite3.Connection, pairs: Sequence[tuple[int, str]]
) -> int:
    """
    映射同步产出的 (team_id, 源T队名) 对落 source='srct'（票 77；幂等）。

    源T 中文名与竞彩 canonical 大体同语但存在命名变体——落别名行后，
    后续源T侧名字（阵容/情报/轨迹）可经统一索引解析到同一 team。
    批 1 起映射层只为**已确认链**产出对子（候选不自证），故新增行恒为
    自身名或人工别名的重述；库存里的非自身 ``srct`` 行来源不可证，**不
    参与**场次匹配（见 ``trusted_alias_sets``），只供名字解析索引。
    """
    added = 0
    for team_id, alias in pairs:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
            VALUES (?, 'srct', ?)
            """,
            (team_id, alias),
        )
        if cur.rowcount > 0:
            added += 1
    conn.commit()
    return added


def srct_alias_rows_for_teams(
    conn: sqlite3.Connection, team_ids: Sequence[int]
) -> list[sqlite3.Row]:
    """
    这些队的 ``source='srct'`` 别名行（id/队/别名；按队、id 定序）。

    错链定位用（quant-data-repair 票 02）：映射链产出的 (team_id, 源T队名) 对
    都落这个来源——链撤了，别名行不会自己走。表没有时间列，产生时刻无从
    按窗筛，调用方按队取全量再裁。
    """
    wanted = sorted(set(team_ids))
    if not wanted:
        return []
    marks = ",".join("?" for _ in wanted)
    return conn.execute(
        "SELECT id, team_id, alias FROM team_aliases"  # noqa: S608 marks=定长占位，值全参数绑定
        + f" WHERE source = 'srct' AND team_id IN ({marks}) ORDER BY team_id, id",
        wanted,
    ).fetchall()


def nonself_srct_aliases(conn: sqlite3.Connection) -> list[tuple[int, str, str]]:
    """
    非自身 ``srct`` 别名清单：``(team_id, alias, canonical_name)``。

    存量身份复核的出证输入（srct-identity-followup 批 1）——这些行历史上
    可由单侧候选链产出，来源不可证。``team_aliases`` 归本包（ADR-0008）；
    canonical 名经 data 属主读口取（不直查 teams）。
    """
    names = fx_store.team_canonical_names(conn)
    return sorted(
        (int(row["team_id"]), str(row["alias"]), names.get(int(row["team_id"]), ""))
        for row in conn.execute(
            """
            SELECT team_id, alias FROM team_aliases
            WHERE source = 'srct'
            """
        )
        if names.get(int(row["team_id"])) != str(row["alias"])
    )


def trusted_alias_sets(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """
    team_id → **可信**别名集（场次匹配变体组的唯一合法注入，批 1）。

    只含人工裁决行（``source='manual'``）：确认一场身份的别名必须有独立
    来源或人工裁决——自动派生的 ``srct`` 别名（历史上可由单侧候选链产出，
    回头把同一链升成双侧）不再参与匹配。存量非自身 ``srct`` 别名经复核
    （CLI ``identity-audit``）后以 ``set_manual_alias`` 晋升即可恢复参与。
    """
    out: dict[int, set[str]] = {}
    for row in conn.execute(
        f"""SELECT ta.team_id, ta.alias FROM team_aliases ta
        WHERE ta.source='manual' AND {ix_store.ALIAS_FILTER_SQL}
        """  # noqa: S608 过滤片段只由模块常量提供
    ):
        out.setdefault(int(row["team_id"]), set()).add(str(row["alias"]))
    return out


def record_srct_en_aliases(
    conn: sqlite3.Connection, pairs: Sequence[tuple[int, str]]
) -> tuple[int, list[tuple[str, int, int]]]:
    """
    映射同步产出的 (team_id, 源T英文名) 对落 source='srct_en'（幂等）。

    identity-alias 票 01：英文别名是模型域解析的命脉，同名异队**不得
    静默**——整批 BEGIN IMMEDIATE（atomic）串行化并发同步，检查+落库
    同锁内无 TOCTOU；冲突检测跨源（manual/odds_api 等已登记同名异队
    同样拦下——变体队错绑比漏登记更危险），记 (alias, 原team, 后team)
    清单并跳过，交人工裁决（定则 1）。
    """
    added = 0
    conflicts: list[tuple[str, int, int]] = []
    with atomic(conn):
        for team_id, alias in pairs:
            row = conn.execute(
                "SELECT team_id FROM team_aliases WHERE alias = ? AND team_id != ?",
                (alias, team_id),
            ).fetchone()
            if row is not None:
                conflicts.append((alias, int(row["team_id"]), team_id))
                continue
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
                VALUES (?, 'srct_en', ?)
                """,
                (team_id, alias),
            )
            if cur.rowcount > 0:
                added += 1
    return added, conflicts


def srct_en_team_ids(conn: sqlite3.Connection) -> set[int]:
    """已持 srct_en 别名的队（编排层的队级幂等门，票 01）。"""
    return {
        int(row["team_id"])
        for row in conn.execute(
            "SELECT DISTINCT team_id FROM team_aliases WHERE source = 'srct_en'"
        )
    }


def english_alias_census(conn: sqlite3.Connection) -> dict[str, object]:
    """
    竞彩 universe 队 × 英文别名可解析普查（identity-alias 票 01）。

    分母=竞彩业务日引用到的全部 team（fixtures_with_teams 的 data 入口，
    ADR-0008 不裸 SQL 他包表）；分子=持英文供给源任一别名的 team；未解析
    清单全列（人工补线/晨检守门输入）。只读。
    """
    teams: dict[int, str] = {}
    for row in fx_store.fixtures_with_teams(conn):
        if row["business_date"] is None:
            continue  # 无竞彩码场不在普查分母
        teams[int(row["home_team_id"])] = str(row["home_name"])
        teams[int(row["away_team_id"])] = str(row["away_name"])
    aliased = {
        int(row["team_id"])
        for row in conn.execute(
            f"""
            SELECT DISTINCT ta.team_id FROM team_aliases ta
            WHERE (ta.source IN (?, ?, ?, ?)
                   OR (ta.source = 'manual' AND ta.alias GLOB '*[A-Za-z]*'))
              AND {ix_store.ALIAS_FILTER_SQL}
            """,  # noqa: S608 过滤片段=模块常量，值全参数化
            ("srct_en", "odds_api", "propline", "clubelo"),
        )
    }
    covered = aliased & teams.keys()
    unresolved = sorted(name for tid, name in teams.items() if tid not in covered)
    return {
        "jc_teams": len(teams),
        "english_resolvable": len(covered),
        "unresolved": unresolved,
    }


@dataclass
class ClubeloAliasReport:
    """clubelo 英文俱乐部名 ↔ 现有英文别名桥的对齐报告（票 77）。"""

    clubs_total: int = 0
    matched: int = 0
    added: int = 0
    unmatched: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """报告 → 日志/CLI 字典（未匹配清单全列，人工补线用）。"""
        return {
            "clubs_total": self.clubs_total,
            "matched": self.matched,
            "added": self.added,
            "unmatched": self.unmatched,
        }


def sync_clubelo_aliases(
    conn: sqlite3.Connection, clubs: Sequence[str]
) -> ClubeloAliasReport:
    """
    Clubelo 英文俱乐部名 → 中文 canonical team 的别名桥（票 77 消费侧）。

    clubelo 与竞彩不同语，不能字符串直配；锚=已登记的英文别名
    （srct_en/odds_api/propline/manual——identity-alias 票 01 起含活水
    srct_en，桥不再随 join 源停采自饿；manual 中文条目不参与碰撞）建
    三级索引，唯一命中即落 team_aliases(source='clubelo')。未命中
    （低级别队/别名未覆盖）进报告人工队列，不硬配（定则 1）。
    """
    names: dict[str, int] = {}
    rows = conn.execute(
        f"""
        SELECT ta.team_id, ta.alias FROM team_aliases ta
        WHERE ta.source IN ('srct_en', 'odds_api', 'propline', 'manual')
          AND {ix_store.ALIAS_FILTER_SQL}
        ORDER BY ta.id
        """  # noqa: S608 过滤片段=模块常量，值全参数化
    ).fetchall()
    for row in rows:
        names.setdefault(str(row["alias"]), int(row["team_id"]))
    index = NameIndex.build(names)
    report = ClubeloAliasReport(clubs_total=len(clubs))
    for club in clubs:
        team_id = index.resolve(club)
        if team_id is None:
            report.unmatched.append(club)
            continue
        report.matched += 1
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
            VALUES (?, 'clubelo', ?)
            """,
            (team_id, club),
        )
        if cur.rowcount > 0:
            report.added += 1
    conn.commit()
    return report


def clubelo_alias_for_team(conn: sqlite3.Connection, team_id: int) -> str | None:
    """该 team 的 clubelo 侧俱乐部名（未接通返回 None）。"""
    row = conn.execute(
        """
        SELECT alias FROM team_aliases
        WHERE team_id = ? AND source = 'clubelo' ORDER BY id LIMIT 1
        """,
        (team_id,),
    ).fetchone()
    return str(row["alias"]) if row else None


def transfermarkt_aliases_by_team(
    conn: sqlite3.Connection,
) -> dict[int, tuple[str, ...]]:
    """
    team_id → TM 俱乐部名**全集**（transfermarkt 别名桥读口；票 09 消费）。

    同 team 多别名全量返回（id 序=落库序；correctness-review F7：TM 改名
    窗口内新旧名并存时，消费方逐名试解而不是首 id 独裁——旧名先落库但
    任期面可能只挂新名）。
    """
    out: dict[int, tuple[str, ...]] = {}
    rows = conn.execute(
        """
        SELECT team_id, alias FROM team_aliases
        WHERE source = 'transfermarkt' ORDER BY id
        """
    ).fetchall()
    for row in rows:
        out.setdefault(int(row["team_id"]), ())
        out[int(row["team_id"])] = (*out[int(row["team_id"])], str(row["alias"]))
    return out


def sync_tm_club_aliases(
    conn: sqlite3.Connection, clubs: Sequence[str]
) -> ClubeloAliasReport:
    """
    TM 俱乐部英文名 → 中文 canonical team 的别名桥（autoresearch 票 18）。

    sync_clubelo_aliases 同型。锚=英文活水（srct_en/odds_api/propline/
    clubelo/manual 英文条目）三级索引，唯一命中即落
    team_aliases(source='transfermarkt')；未命中进报告人工队列，不硬配。
    """
    names: dict[str, int] = {}
    rows = conn.execute(
        f"""
        SELECT ta.team_id, ta.alias FROM team_aliases ta
        WHERE ta.source IN ('srct_en', 'odds_api', 'propline', 'clubelo', 'manual')
          AND {ix_store.ALIAS_FILTER_SQL}
        ORDER BY ta.id
        """  # noqa: S608 过滤片段=模块常量，值全参数化
    ).fetchall()
    for row in rows:
        names.setdefault(str(row["alias"]), int(row["team_id"]))
    index = NameIndex.build(names)
    report = ClubeloAliasReport(clubs_total=len(clubs))
    for club in clubs:
        team_id = index.resolve(club)
        if team_id is None:
            report.unmatched.append(club)
            continue
        report.matched += 1
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO team_aliases (team_id, source, alias)
            VALUES (?, 'transfermarkt', ?)
            """,
            (team_id, club),
        )
        if cur.rowcount > 0:
            report.added += 1
    conn.commit()
    return report


def aliases_for_team(conn: sqlite3.Connection, team_id: int) -> list[str]:
    """该队全部别名（id 序=落库序）；排除名单行不进（forecast 消费口）。"""
    return [
        str(row["alias"])
        for row in conn.execute(
            f"""
            SELECT ta.alias FROM team_aliases ta
            WHERE ta.team_id = ?
              AND {ix_store.ALIAS_FILTER_SQL}
            ORDER BY ta.id
            """,  # noqa: S608 过滤片段=模块常量，值全参数化
            (team_id,),
        )
    ]


def alias_row_count(
    conn: sqlite3.Connection, team_id: int, alias: str, source: str
) -> int:
    """
    该 (team, alias, source) 的原料行数（批 0 对账报告的「保留不删」验证口）。

    排除名单只退消费不删原料——报告以本读口证明行仍在（证据完整）。
    """
    return int(
        conn.execute(
            """
            SELECT COUNT(*) AS n FROM team_aliases
            WHERE team_id = ? AND alias = ? AND source = ?
            """,
            (team_id, alias, source),
        ).fetchone()["n"]
    )


def english_aliases_for_team(conn: sqlite3.Connection, team_id: int) -> set[str]:
    """
    该队已知英文名（odds_api + propline 并集，join 交叉核对用，票 50）。

    排除名单行不进（批 0 止损：错绑学出的污染别名不得引导后续 join）。
    """
    return {
        str(row["alias"])
        for row in conn.execute(
            f"""
            SELECT ta.alias FROM team_aliases ta
            WHERE ta.team_id = ? AND ta.source IN ('odds_api', 'propline')
              AND {ix_store.ALIAS_FILTER_SQL}
            """,  # noqa: S608 过滤片段=模块常量，值全参数化
            (team_id,),
        )
    }


def team_aliases_watermark(conn: sqlite3.Connection) -> str:
    """Return a compact watermark across `team_aliases` incl. in-place edits."""
    if not table_exists(conn, "team_aliases"):
        return "missing"
    r = conn.execute(
        "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(SUM(team_id), 0), "
        "COALESCE(SUM(length(alias) + length(source)), 0), "
        "COALESCE(MIN(alias), ''), COALESCE(MAX(alias), '') FROM team_aliases"
    ).fetchone()
    return f"ta:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}"
