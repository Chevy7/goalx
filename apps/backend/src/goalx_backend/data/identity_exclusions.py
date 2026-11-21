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

import sqlite3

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
    """被排除的 (fixture_id, source) 报价消费对全集。"""
    return {
        (int(row["fixture_id"]), str(row["source"]))
        for row in conn.execute(
            """
            SELECT fixture_id, source FROM identity_exclusions
            WHERE kind = 'quote_source'
            """
        )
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
