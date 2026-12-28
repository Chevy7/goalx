"""
身份不可用名单（srct-identity-repair 批 0；表=v65 identity_exclusions）。

已证错误的跨源绑定、别名与报价源经**排除关系**退出读取资格：原料行保留
（append-only 证据不动），消费侧由本模块的读口统一过滤。三类 kind：

- ``propline_binding`` (fixture_id, event_id)：禁 join 重绑（时间窗冷启动
  会复发同款错绑——同刻四场只剩可解码的朗斯场时）；
- ``alias`` (team_id, alias, source)：退出全部别名读口（join 交叉核对、
  三级解析索引、clubelo/TM 别名桥、英文普查）——错绑学出的别名不得
  反过来证明自身（spec §一「自动推导出的别名不能反过来证明自身」）;
- ``quote_source`` (fixture_id, source)：该场该源的 odds_snapshots 整体
  不可消费（哨兵第二源腿等）。

批 3 起名单将同时约束新采集、别名学习、哨兵与研究读取（spec §二横跨
约束）；本批先落 join/写入/读侧守卫。追加新排除=只 INSERT（表触发器
禁 UPDATE/DELETE）；解除排除走**取代关系**（新行+人工裁决），不回改。

ADR-0008：本表 SQL 归本模块单一出处。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

# 别名读口统一过滤条件（team_aliases 以别名 ta 引用时内联；值全字面量）
ALIAS_FILTER_SQL = """
    NOT EXISTS (
        SELECT 1 FROM identity_exclusions e
        WHERE e.kind = 'alias' AND e.team_id = ta.team_id
          AND e.alias = ta.alias AND e.source = ta.source
    )
"""


def excluded_aliases(conn: sqlite3.Connection) -> set[tuple[int, str, str]]:
    """被排除的 (team_id, alias, source) 三元组全集。"""
    return {
        (int(row["team_id"]), str(row["alias"]), str(row["source"]))
        for row in conn.execute(
            """
            SELECT team_id, alias, source FROM identity_exclusions
            WHERE kind = 'alias'
            """
        )
    }


def excluded_fixture_sources(conn: sqlite3.Connection) -> set[tuple[int, str]]:
    """
    被排除的 (fixture_id, source) 报价消费对全集（批 3 起解除感知）。

    ``quote_source_rescinds`` 在列的对 = 整对阻断已被定点解除，改走观测
    级隔离（``excluded_quote_snapshots``）——写口重开（正确重绑的新行
    可入），读口对被隔离观测逐行排除。identity_exclusions 原行 append-only
    保留（阻断史与解除史并读）。
    """
    return {
        (int(row["fixture_id"]), str(row["source"]))
        for row in conn.execute(
            """
            SELECT fixture_id, source FROM identity_exclusions
            WHERE kind = 'quote_source'
              AND NOT EXISTS (
                  SELECT 1 FROM quote_source_rescinds r
                  WHERE r.fixture_id = identity_exclusions.fixture_id
                    AND r.source = identity_exclusions.source
              )
            """
        )
    }


def rescinded_fixture_sources(conn: sqlite3.Connection) -> set[tuple[int, str]]:
    """已定点解除整对阻断的 (fixture_id, source)（v70 批 3）。"""
    return {
        (int(row["fixture_id"]), str(row["source"]))
        for row in conn.execute("SELECT fixture_id, source FROM quote_source_rescinds")
    }


_DIGEST_LEN = 64


@dataclass(frozen=True)
class QuoteBlocks:
    """Stable content/event exclusions and unresolved legacy row IDs."""

    groups: frozenset[str]
    events: frozenset[str]
    rows: frozenset[int]
    legacy: frozenset[int]

    def covers(self, row: sqlite3.Row) -> bool:
        """A rebuilt catalog can reuse row IDs. It cannot change signed content."""
        try:
            meta = json.loads(row["meta"] or "{}")
        except ValueError:
            meta = None
        if isinstance(meta, dict):
            if meta.get("group") and str(meta["group"]) in self.groups:
                return True
            if meta.get("event_id") and str(meta["event_id"]) in self.events:
                return True
            if meta.get("group") and meta.get("event_id"):
                return row["id"] in self.rows
        return row["id"] in self.legacy


def quote_blocks(conn: sqlite3.Connection, fid: int, source: str) -> QuoteBlocks:
    """Resolve a reviewed exclusion by group hash or wrong-event reason first."""
    groups = set()
    events = set()
    rows = set()
    legacy = set()
    for sid, reason, ref in conn.execute(
        "SELECT snapshot_id,reason,evidence_ref FROM quote_snapshot_exclusions "
        "WHERE fixture_id=? AND source=?",
        (fid, source),
    ):
        legacy.add(sid)
        group = ref.removeprefix("group:")
        event = reason.removeprefix("wrong_event_")
        if len(group) == _DIGEST_LEN and all(c in "0123456789abcdef" for c in group):
            groups.add(group)
        elif reason.startswith("wrong_event_") and event.isdecimal():
            events.add(event)
        else:
            rows.add(sid)
    return QuoteBlocks(
        frozenset(groups), frozenset(events), frozenset(rows), frozenset(legacy)
    )


def excluded_quote_snapshots(conn: sqlite3.Connection) -> set[int]:
    """
    被行级隔离的 odds_snapshots.id 全集（v70 批 3）。

    错绑事件写入的快照行逐行隔离——正确重绑（归档回填）的新行不受影响。
    哨兵读口（quote_evidence.propline_pinnacle_closing_triplet）内联同款
    子查询（单往返）；本函数是行级隔离读侧的规范 API，新读点从这里引。
    """
    return {
        int(row["snapshot_id"])
        for row in conn.execute("SELECT snapshot_id FROM quote_snapshot_exclusions")
    }


def excluded_propline_bindings(conn: sqlite3.Connection) -> set[tuple[int, str]]:
    """被排除的 (fixture_id, propline_event_id) 绑定对全集。"""
    return {
        (int(row["fixture_id"]), str(row["event_id"]))
        for row in conn.execute(
            """
            SELECT fixture_id, event_id FROM identity_exclusions
            WHERE kind = 'propline_binding'
            """
        )
    }


def alias_excluded(
    conn: sqlite3.Connection, team_id: int, alias: str, source: str
) -> bool:
    """单条别名是否在排除名单（写入守卫用）。"""
    row = conn.execute(
        """
        SELECT 1 FROM identity_exclusions
        WHERE kind = 'alias' AND team_id = ? AND alias = ? AND source = ?
        """,
        (team_id, alias, source),
    ).fetchone()
    return row is not None
