"""
书商×每场收盘对齐件（feature-mining-20261115 票 05；研究库面）。

per (sid, bookmaker_id) 的 1x2 **盘前最后完整三元组 + 落时点**物化面——
⑤书商分歧族与⑥市场语言族共用的分析分母（满季 2017/18 起，top-8 书×
14 联赛验收面见 :func:`coverage_account`）。**只建面不建假设**：本模块
不产任何分歧指标或统计。

收盘定义（PIT 纪律，与既有先例同一语义）：

- 资格线 = ``published_at ≤ kickoff``（源自报时点先于开球；含等于——
  gold ``_trajectory_close`` 与 clv 收盘锚同线；**corpus_gate 门②锚相异
  = 严格 ``<``**（``_anchor_last_pre_kickoff``，corpus_gate.py:589）——
  恰等 kickoff 的组真树实测 20,941 个 (sid, 书) 对（0.25%），两语义的
  分歧仅限该边界组）；
- 「最后完整」= 资格行中 ``odds_home/draw/away`` 全非 NULL 的最后一笔
  （CONTEXT 词条「最后可见记录价」——残价解析行不顶掉前一笔完整价；
  三向不完整的书本场无行，quote_evidence 读侧同口径）；
- 同刻并列 ``source_order`` 后行胜（gold/corpus_gate 同则）；
- 落时点 = 随行 ``published_at``（收盘最后更新时刻）+ ``observed_at``
  （本机观测，audit 非准入键）+ ``kickoff_utc``——三钟齐备，事后可
  对齐核验，无前视。该价**不表示开球时点实际可见或可下注**（词条
  红线），消费方不得当作可成交价。

口径细节：

- league/season 取 fixture_universe（canonical），不用事件面 hive 分区
  （``_unknown`` 637 场归因缺口不污染面定位列）；
- kickoff 由北京 naive 墙钟按 ``Asia/Shanghai`` 落 UTC（跨日边界正确）；
- 书面 = 全部书商（分歧族分母需要跨书面），不截 top-8——top-8 只是
  验收账的切片。

消费红线（面不改，读侧自守）：

- 面不过滤价质：哨兵价行（odds ≤ 1.0，真树实测 64 行）忠实入面——
  ⑤⑥ 读侧自加 ``odds > 1.0`` 过滤（``coverage_account`` 的
  ``invalid_odds_rows`` 单列计数可查）；
- 面不区分已赛/未赛；语料前向生长后未赛场次会入面——消费方须以
  ``kickoff_utc`` 早于分析日自筛（需比分再 join fixture_universe 取）。

增量纪律：``observed_at`` 水印（含等于的尾批重算）——水位后无新事件
则零动作零写入；受影响 sid 全量重算（DELETE+INSERT，幂等）；silver
值改写（observed_at 不动）不在增量承诺内，``--full`` 全量重建兜底。
写入口径：整跑一事务（atomic），重跑字节级一致（流序确定）。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

import duckdb
from loguru import logger

from goalx_backend.data import far_rows, mapping
from goalx_backend.data.leagues import CORPUS_SCOPE_LEAGUES
from goalx_backend.db import atomic, utc_now_iso

DuckCon = duckdb.DuckDBPyConnection

#: 面版本戳（口径变更时递增，stats 可查）
CLOSE_FACE_VERSION = "book_close_alignment_v1"

#: 欧赔市场码（quote_evidence.SRCT_MARKET 同值；读侧常量区先例，本模块
#: 不引 quote_evidence——保持对 evaluation 的低依赖面）
MARKET_1X2 = "1x2"

#: top-8 书验收面（02-inventory ②族口径；name_en 与语料字典精确匹配，
#: 「Bet 365」含空格是字典实际拼写）
TOP8_BOOK_NAMES: tuple[str, ...] = (
    "Bet 365",
    "Pinnacle",
    "William Hill",
    "Ladbrokes",
    "Crown",
    "Interwetten",
    "1xBet",
    "Betfair",
)

#: 覆盖率账验收线（票面：top-8×14 联赛 ≥98%）
COVERAGE_THRESHOLD = 0.98

# 流式扫描批大小（gold _CLOSE_BATCH_ROWS 同量级：批取行 + 流式写控内存）
_STREAM_BATCH_ROWS = 100_000
# 增量受影响 sid 的 IN 列表分片上限（SQLite 变量帽之下留余量）
_SID_CHUNK = 400


def _iso_from_ms(ms: int | None) -> str | None:
    """Epoch 毫秒 → UTC ISO 串（毫秒精度，水位不损精度）。"""
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC).isoformat(timespec="milliseconds")


def _ms_from_iso(iso: str | None) -> int | None:
    """UTC ISO 串 → epoch 毫秒；None 透传。"""
    if iso is None:
        return None
    moment = datetime.fromisoformat(iso)
    return int(moment.timestamp() * 1000)


def _scope_leagues_sql() -> str:
    """联赛白名单 SQL 字面量（值全部来自模块常量，非用户输入）。"""
    return ",".join(f"'{name}'" for name in CORPUS_SCOPE_LEAGUES)


def _scoped_cte() -> str:
    """验收面场次 CTE：scope 联赛 + kickoff 非空，北京墙钟落 UTC 毫秒。"""
    return f"""
        scoped AS (
            SELECT sid, league, season,
                   epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') AS kickoff_ms
            FROM fixture_universe
            WHERE kickoff IS NOT NULL
              AND league IN ({_scope_leagues_sql()})
        )
    """  # noqa: S608 联赛清单=模块常量，非用户输入


def _load_state(rconn: sqlite3.Connection) -> sqlite3.Row | None:
    """增量水位单行账（未建/未跑=None）。"""
    return rconn.execute(
        """
        SELECT watermark_observed_at, last_run_at, last_full_run_at, stats
        FROM book_close_state WHERE id = 1
        """
    ).fetchone()


def _sids_with_new_events(duck_con: DuckCon, watermark_ms: int) -> list[str]:
    """
    水位（含等于）之后有新事件的受影响 sid 集（scope 面内）。

    含等于是尾批防线：与水位同毫秒晚到的事件不漏（代价=水位持有场
    每次被重算，内容幂等）。
    """
    rows = duck_con.execute(
        f"""
        WITH {_scoped_cte()}
        SELECT DISTINCT e.sid
        FROM odds_change_event e
        JOIN scoped ON scoped.sid = e.sid
        WHERE e.market = ? AND epoch_ms(e.observed_at) >= ?
        """,  # noqa: S608 联赛清单=模块常量
        [MARKET_1X2, watermark_ms],
    ).fetchall()
    return [str(r[0]) for r in rows]


def _closing_stream(
    duck_con: DuckCon, sids: list[str] | None
) -> duckdb.DuckDBPyConnection:
    """
    逐书收盘流查询（sids=None 全量，否则只重算受影响场）。

    ORDER BY sid, bookmaker_id——流序确定，幂等重建字节级一致。返回
    游标——调用方 fetchmany 流式消费。远期行读侧隔离
    （:mod:`goalx_backend.data.far_rows`）：资格线内早于开球 300 天以上的行
    不参与末笔决胜。
    """
    sid_clause = "" if sids is None else "AND e.sid IN (SELECT unnest(?))"
    far = far_rows.far_predicate("epoch_ms(e.published_at)", "scoped.kickoff_ms")
    # published_at IS NOT NULL 防御线：arg_max 对 NULL 键 struct 取最大
    # （2026-11-15 实测），坏行胜出即 close_q.p=NULL → NOT NULL 违例炸库；
    # 今日被 silver 跳行契约与比较子句双重挡住，显式排除零成本（correctness F1）
    sql = f"""
        WITH {_scoped_cte()}
        SELECT p.sid, p.bookmaker_id, s.league, s.season, s.kickoff_ms,
               p.close_q, p.last_obs_ms
        FROM (
            SELECT e.sid, e.bookmaker_id,
                   arg_max(
                       struct_pack(
                           h := e.odds_home, d := e.odds_draw, a := e.odds_away,
                           p := epoch_ms(e.published_at),
                           o := epoch_ms(e.observed_at)
                       ),
                       struct_pack(
                           t := epoch_ms(e.published_at), s := e.source_order
                       )
                   ) FILTER (
                       WHERE e.published_at IS NOT NULL
                         AND e.odds_home IS NOT NULL AND e.odds_draw IS NOT NULL
                         AND e.odds_away IS NOT NULL
                         AND epoch_ms(e.published_at) <= scoped.kickoff_ms
                         AND NOT {far}
                   ) AS close_q,
                   max(epoch_ms(e.observed_at)) AS last_obs_ms
            FROM odds_change_event e
            JOIN scoped ON scoped.sid = e.sid
            WHERE e.market = ? {sid_clause}
            GROUP BY e.sid, e.bookmaker_id
        ) p
        JOIN scoped s ON s.sid = p.sid
        WHERE p.close_q IS NOT NULL
        ORDER BY p.sid, p.bookmaker_id
        """  # noqa: S608 表/列名全字面量；sid_clause 二值常量
    params: list[Any] = [MARKET_1X2]
    if sids is not None:
        params.append(sids)
    return duck_con.execute(sql, params)


def _isolated_far_report(
    duck_con: DuckCon, sids: list[str] | None
) -> dict[str, object]:
    """
    这次重算范围内被读侧隔离的远期行（``isolated_far`` 报告体）。

    scope/市场/sid 筛选与收盘流同文。只为把隔离具名带出：一场某书的收盘
    因隔离消失时，报告上要能看出原因。零隔离=显式的 0。
    """
    sid_clause = "" if sids is None else "AND e.sid IN (SELECT unnest(?))"
    far = far_rows.far_predicate("epoch_ms(e.published_at)", "scoped.kickoff_ms")
    sql = f"""
        WITH {_scoped_cte()}
        SELECT e.sid, count(*)
        FROM odds_change_event e
        JOIN scoped ON scoped.sid = e.sid
        WHERE e.market = ? {sid_clause}
          AND e.published_at IS NOT NULL AND {far}
        GROUP BY e.sid
        """  # noqa: S608 表/列名全字面量；sid_clause 二值常量
    params: list[Any] = [MARKET_1X2]
    if sids is not None:
        params.append(sids)
    with far_rows.isolation_ledger() as ledger:
        for sid, count in duck_con.execute(sql, params).fetchall():
            far_rows.note_isolated(str(sid), int(count), where="book close alignment")
        return ledger.report()


def _face_row_tuple(
    sid: str,
    book: str,
    league: str,
    season: str,
    kickoff_ms: int,
    close_q: dict[str, Any],
    built_at: str,
) -> tuple[Any, ...]:
    """流行 → 表行（三元组 + 三钟；observed 缺席诚实 NULL）。"""
    return (
        sid,
        book,
        league,
        season,
        _iso_from_ms(kickoff_ms),
        close_q["h"],
        close_q["d"],
        close_q["a"],
        _iso_from_ms(close_q["p"]),
        _iso_from_ms(close_q["o"]),
        built_at,
    )


def materialize_book_close(
    rconn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    full: bool = False,
    now: str | None = None,
) -> dict[str, Any]:
    """
    物化/增量书商×每场收盘对齐件（研究库 ``book_close_alignment``）。

    首跑（无水位）或 ``full=True`` → 全量重建；否则按 ``observed_at``
    水印增量：水位（含等于）后有新事件的 sid 全量重算（DELETE+INSERT）。
    duck 桥缺席 = degraded 零动作不清旧面（prematch_standings 先例）。
    整跑一事务：中途失败回滚，旧面完整。返回报告 dict（CLI/测试消费）。
    """
    if duck_con is None:
        return {
            "face_version": CLOSE_FACE_VERSION,
            "mode": "degraded",
            "rows": 0,
            "sids_recomputed": 0,
            "watermark_observed_at": None,
            "built_at": now or utc_now_iso(),
            "degraded": mapping.BRIDGE_UNAVAILABLE,
        }
    built_at = now or utc_now_iso()
    state = _load_state(rconn)
    watermark_iso: str | None = (
        str(state["watermark_observed_at"]) if state is not None else None
    )
    # 增量沿用水位行的 last_full_run_at；全量（含首跑）落本次时刻
    last_full_run_at = str(state["last_full_run_at"]) if state is not None else built_at
    max_obs_ms: int | None = _ms_from_iso(watermark_iso)
    full_mode = full or max_obs_ms is None
    sids: list[str] | None = None
    if not full_mode and max_obs_ms is not None:
        sids = _sids_with_new_events(duck_con, max_obs_ms)
    isolated_far = _isolated_far_report(duck_con, sids)
    cur = _closing_stream(duck_con, sids)

    rows_written = 0
    with atomic(rconn):
        if sids is None:
            rconn.execute("DELETE FROM book_close_alignment")
        else:
            for start in range(0, len(sids), _SID_CHUNK):
                chunk = sids[start : start + _SID_CHUNK]
                marks = ",".join("?" * len(chunk))
                rconn.execute(
                    f"DELETE FROM book_close_alignment WHERE sid IN ({marks})",  # noqa: S608 marks=定长占位，非表名
                    chunk,
                )
        while True:
            batch = cur.fetchmany(_STREAM_BATCH_ROWS)
            if not batch:
                break
            payload: list[tuple[Any, ...]] = []
            for sid, book, league, season, kickoff_ms, close_q, last_obs in batch:
                payload.append(
                    _face_row_tuple(
                        str(sid),
                        str(book),
                        str(league),
                        str(season),
                        int(kickoff_ms),
                        close_q,
                        built_at,
                    )
                )
                if last_obs is not None and (
                    max_obs_ms is None or int(last_obs) > max_obs_ms
                ):
                    max_obs_ms = int(last_obs)
            rconn.executemany(
                """
                INSERT INTO book_close_alignment (
                    sid, bookmaker_id, league, season, kickoff_utc,
                    odds_home, odds_draw, odds_away,
                    published_at, observed_at, built_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                payload,
            )
            rows_written += len(payload)
        watermark_out = _iso_from_ms(max_obs_ms)
        stats = {
            "face_version": CLOSE_FACE_VERSION,
            "mode": "full" if full_mode else "incremental",
            "rows": rows_written,
            "sids_recomputed": len(sids) if sids is not None else None,
            # 读侧隔离的远期行（票 01）：零隔离也落显式的 0
            "isolated_far": isolated_far,
        }
        rconn.execute(
            """
            INSERT INTO book_close_state (
                id, watermark_observed_at, last_run_at, last_full_run_at, stats)
            VALUES (1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                watermark_observed_at = excluded.watermark_observed_at,
                last_run_at = excluded.last_run_at,
                last_full_run_at = excluded.last_full_run_at,
                stats = excluded.stats
            """,
            (
                watermark_out,
                built_at,
                built_at if full_mode else last_full_run_at,
                json.dumps(stats, ensure_ascii=False),
            ),
        )
    if full_mode:
        logger.info(
            "book-close 全量重建：{} 行（水位 {}）", rows_written, watermark_out
        )
    else:
        logger.info(
            "book-close 增量：{} sid 重算 {} 行（水位 {}）",
            len(sids or []),
            rows_written,
            watermark_out,
        )
    return {
        "face_version": CLOSE_FACE_VERSION,
        "mode": stats["mode"],
        "rows": rows_written,
        "sids_recomputed": stats["sids_recomputed"],
        "watermark_observed_at": watermark_out,
        "built_at": built_at,
        "isolated_far": stats["isolated_far"],
    }


def _resolve_books(
    duck_con: DuckCon, names: tuple[str, ...]
) -> tuple[dict[str, str], list[dict[str, str]]]:
    """
    书名 → bookmaker_id（space=1x2 字典精确匹配）。

    返回 (命中名→id, 未命中/歧义清单)；歧义（同名多 id）不硬配，进清单
    留痕（确定性任意选择仍是任意选择——report-audit 先例）。
    """
    rows = duck_con.execute(
        "SELECT name_en, bookmaker_id FROM bookmaker WHERE space = ?",
        [MARKET_1X2],
    ).fetchall()
    by_name: dict[str, list[str]] = {}
    for name, book_id in rows:
        if name is not None:
            by_name.setdefault(str(name), []).append(str(book_id))
    resolved: dict[str, str] = {}
    unmatched: list[dict[str, str]] = []
    for name in names:
        hits = by_name.get(name, [])
        if len(hits) == 1:
            resolved[name] = hits[0]
        else:
            unmatched.append(
                {"name": name, "reason": "ambiguous" if hits else "not_found"}
            )
    return resolved, unmatched


def coverage_account(
    rconn: sqlite3.Connection,
    duck_con: DuckCon,
    *,
    names: tuple[str, ...] = TOP8_BOOK_NAMES,
    threshold: float = COVERAGE_THRESHOLD,
) -> dict[str, Any]:
    """
    覆盖率账（验收面）：top-N 书×14 联赛场次覆盖矩阵。

    分母 = 该联赛有任一 1x2 事件的 scope 场次数（02-inventory ②族对账
    口径）；分子 = 面内该书有收盘行的场次数。只报数不裁决——
    ``meets_threshold`` 如实标全部格子是否 ≥ 线，缺口单列不藏；
    ``face.invalid_odds_rows`` = 哨兵价行（odds ≤ 1.0）计数——面忠实
    保留，⑤⑥ 读侧自加 ``odds > 1.0`` 过滤（消费红线）。
    """
    denom_rows = duck_con.execute(
        f"""
        WITH {_scoped_cte()}
        SELECT s.league, COUNT(DISTINCT e.sid)
        FROM odds_change_event e
        JOIN scoped s ON s.sid = e.sid
        WHERE e.market = ?
        GROUP BY s.league
        """,  # noqa: S608 联赛清单=模块常量
        [MARKET_1X2],
    ).fetchall()
    totals = {str(league): int(n) for league, n in denom_rows}
    numer: dict[tuple[str, str], int] = {
        (str(r[0]), str(r[1])): int(r[2])
        for r in rconn.execute(
            """
            SELECT league, bookmaker_id, COUNT(DISTINCT sid)
            FROM book_close_alignment GROUP BY league, bookmaker_id
            """
        )
    }
    resolved, unmatched = _resolve_books(duck_con, names)
    books: dict[str, Any] = {}
    min_cell: dict[str, Any] | None = None
    meets = bool(resolved) and bool(totals)
    for name in sorted(resolved):
        book_id = resolved[name]
        cells: dict[str, dict[str, float]] = {}
        book_min: float | None = None
        for league in sorted(totals):
            total = totals[league]
            covered = numer.get((league, book_id), 0)
            coverage = covered / total if total else 0.0
            cells[league] = {
                "covered": covered,
                "total": total,
                "coverage": round(coverage, 4),
            }
            if book_min is None or coverage < book_min:
                book_min = coverage
            if coverage < threshold:
                meets = False
            if min_cell is None or coverage < min_cell["coverage"]:
                min_cell = {
                    "book": name,
                    "league": league,
                    "coverage": round(coverage, 4),
                }
        books[name] = {
            "bookmaker_id": book_id,
            "min_coverage": book_min,
            "cells": cells,
        }
    face = rconn.execute(
        """
        SELECT COUNT(*), COUNT(DISTINCT sid), COUNT(DISTINCT bookmaker_id)
        FROM book_close_alignment
        """
    ).fetchone()
    # 哨兵价行（odds ≤ 1.0）忠实入面不滤（F2）：单列计数供消费红线自守
    invalid = rconn.execute(
        """
        SELECT COUNT(*) FROM book_close_alignment
        WHERE odds_home <= 1.0 OR odds_draw <= 1.0 OR odds_away <= 1.0
        """
    ).fetchone()
    return {
        "threshold": threshold,
        "face": {
            "rows": int(face[0]),
            "sids": int(face[1]),
            "books": int(face[2]),
            "invalid_odds_rows": int(invalid[0]),
        },
        "leagues": sorted(totals),
        "matches_with_events": totals,
        "books": books,
        "books_unmatched": unmatched,
        "min_cell": min_cell,
        "meets_threshold": meets,
    }
