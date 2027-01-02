"""赛程/市场域仓储：赛事、球队、场次、销售编号与赔率快照。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as dtime
from typing import Any

from goalx_backend.db import table_exists, utc_now_iso
from goalx_backend.models import (
    MatchCodeInput,
    ObservationInput,
    QuoteConfirmationInput,
    SaleStatusInput,
    SnapshotInput,
    Tier,
)

CST = timezone(timedelta(hours=8))  # 竞彩官方时区：北京时间


def business_date_or_today(start: date | None) -> str:
    """起始业务日参数（None=今天）→ isoformat 串（票 02 B3 三端点同款）。"""
    return start.isoformat() if start is not None else beijing_business_date()


def beijing_business_date(now: datetime | None = None) -> str:
    """业务日 = 北京时区日历日（spec §3；全仓唯一出处）。"""
    return (now or datetime.now(UTC)).astimezone(CST).strftime("%Y-%m-%d")


def beijing_naive(kickoff_utc: str) -> datetime:
    """
    ISO 串（含偏移或 Z）→ 北京墙钟 naive（票 75 兜底/票 77 映射共用）。

    naive 输入按 UTC 解释（防御：运行面 kickoff 恒带偏移，银层墙钟恒 naive）。
    """
    parsed = datetime.fromisoformat(kickoff_utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(CST).replace(tzinfo=None)


def kickoff_utc_iso(beijing_naive: str) -> str:
    """
    北京墙钟 naive 串 → UTC aware ISO 串（写侧；票 07 silver v2）。

    非法串 raise（写侧错误=数据错误，fail-loud 不静默）。
    """
    parsed = beijing_naive_to_utc(beijing_naive)
    if parsed is None:
        raise ValueError(f"非法北京墙钟 kickoff: {beijing_naive!r}")
    return parsed.isoformat(timespec="seconds")


def kickoff_to_utc(value: str) -> datetime | None:
    """
    Kickoff 串 → UTC aware（双模读侧；票 07）。

    v2 行=UTC aware（写侧已转，原样用）；v1 legacy=北京墙钟 naive
    （经 ``beijing_naive_to_utc`` 真转换）。两代共存期单一读口。
    """
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC)
    return beijing_naive_to_utc(value)


def beijing_naive_to_utc(value: str) -> datetime | None:
    """
    北京墙钟 naive 串 → UTC aware（``beijing_naive`` 的逆；非法串=None）。

    kickoff 时刻口径单一真相源（caliber-loop 票 01）：抽取器 PIT 判定与
    评测侧时距面共用，不许两处各写一份。aware 输入一律 None（fail-loud：
    重贴时区标签正是被修掉的 −8h 偏差来源，不许静默复活）。
    """
    try:
        naive = datetime.fromisoformat(value.replace(" ", "T"))
    except ValueError:
        return None
    if naive.tzinfo is not None:
        return None
    return naive.replace(tzinfo=CST).astimezone(UTC)


def _lookup_id(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> int:
    """Fetch an id by natural key; raises LookupError when absent."""
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise LookupError(f"upsert id lookup failed: {params}")
    return int(row["id"])


def upsert_competition(
    conn: sqlite3.Connection,
    name: str,
    *,
    tier: Tier = Tier.TIER2,
    odds_api_sport_key: str | None = None,
    api_football_league_id: int | None = None,
) -> int:
    """Insert or update a competition by name; return its id."""
    conn.execute(
        """
            INSERT INTO competitions
(name, tier, odds_api_sport_key,
            api_football_league_id, created_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(name)
            DO UPDATE SET tier=excluded.tier,
            odds_api_sport_key=COALESCE(
excluded.odds_api_sport_key,
            competitions.odds_api_sport_key),
            api_football_league_id=COALESCE(
excluded.api_football_league_id,
            competitions.api_football_league_id)
        """,
        (name, tier.value, odds_api_sport_key, api_football_league_id, utc_now_iso()),
    )
    return _lookup_id(conn, "SELECT id FROM competitions WHERE name = ?", (name,))


def find_team_by_name(
    conn: sqlite3.Connection, canonical_name: str
) -> sqlite3.Row | None:
    """按 canonical 队名查球队行（人工别名覆盖用）。"""
    return conn.execute(
        "SELECT id FROM teams WHERE canonical_name = ?", (canonical_name,)
    ).fetchone()


def first_full_had_quote_at(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> str | None:
    """
    该场 HAD 三向完整、在售、不晚于 ``as_of`` 的最早本机观测时刻（无=None）。

    续修批 3 生命周期证据的「同锚合格数据」步：在售状态 × 体彩 HAD 快照
    三向（均 >1）× 本机观测时刻 ≤ 锚。按观测分组取整拍三向齐全，不让
    跨拍拼出的「三向」冒充（SQL 归本包）。
    """
    row = conn.execute(
        """
        SELECT min(q.observed_at) AS quoted
        FROM sale_statuses a
        JOIN quote_observations q ON a.observation_id = q.id
        JOIN odds_snapshots o
          ON o.observation_id = q.id AND o.fixture_id = a.fixture_id
         AND o.market_code = a.market_code AND o.source = 'sporttery'
        WHERE a.fixture_id = ? AND a.market_code = 'had' AND a.sale_state = 'on_sale'
          AND q.observed_at <= ? AND q.source = 'sporttery'
        GROUP BY a.observation_id
        HAVING count(DISTINCT CASE WHEN o.odds > 1 THEN o.selection_code END) = 3
        ORDER BY quoted
        LIMIT 1
        """,
        (fixture_id, as_of),
    ).fetchone()
    return str(row["quoted"]) if row and row["quoted"] else None


def jingcai_fixture_ids(conn: sqlite3.Connection) -> set[int]:
    """带竞彩码的全部场次 ID（逐场身份对账的 fixture 分母；SQL 归本包）。"""
    return {
        int(row[0])
        for row in conn.execute(
            "SELECT DISTINCT fixture_id FROM match_codes WHERE kind = 'jingcai'"
        )
    }


def jingcai_fixture_ids_by_match_id(conn: sqlite3.Connection) -> dict[str, int]:
    """官方 MatchCode → fixture_id（带竞彩码的场次全集；SQL 归本包）。"""
    return {
        str(row["source_match_id"]): int(row["fixture_id"])
        for row in conn.execute(
            """
            SELECT fixture_id, source_match_id FROM match_codes
            WHERE kind = 'jingcai' AND source_match_id IS NOT NULL
            """
        )
    }


def fixtures_with_official_quotes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    有竞彩官方报价快照的场次：fixture_id、开球（UTC ISO）、有报价的玩法集。

    同拍菜单基线的母体（quant-data-repair 票 03）；玩法集为逗号分隔的 market_code。
    """
    sql = (
        "SELECT s.fixture_id AS fixture_id, f.kickoff_utc AS kickoff_utc,"
        " group_concat(DISTINCT s.market_code) AS markets"
        " FROM odds_snapshots s JOIN fixtures f ON f.id = s.fixture_id"
        " WHERE s.source = 'sporttery' GROUP BY s.fixture_id ORDER BY s.fixture_id"
    )
    return conn.execute(sql).fetchall()


def jingcai_codes_for_fixture(
    conn: sqlite3.Connection, fixture_id: int
) -> list[sqlite3.Row]:
    """
    场次的全部竞彩编号行（官方 matchId/业务日/单关旗），最晚业务日在前。

    改期重挂/双挂的场次会有多条——同锚菜单回放拿全部 ``source_match_id``
    去原文抓取里定位该场（锚时挂在哪个编号下由抓取说话）。
    """
    return conn.execute(
        """
            SELECT * FROM match_codes
            WHERE kind = 'jingcai' AND fixture_id = ?
            ORDER BY business_date DESC, id DESC
        """,
        (fixture_id,),
    ).fetchall()


def team_canonical_names(conn: sqlite3.Connection) -> dict[int, str]:
    """team_id → canonical 名全集（跨包只读口；teams 表 SQL 归本包）。"""
    return {
        int(row["id"]): str(row["canonical_name"])
        for row in conn.execute("SELECT id, canonical_name FROM teams")
    }


def upsert_team(conn: sqlite3.Connection, canonical_name: str) -> int:
    """Insert a team by canonical name (idempotent); return its id."""
    conn.execute(
        """
            INSERT INTO teams (canonical_name, created_at) VALUES (?, ?)
ON
            CONFLICT(canonical_name) DO NOTHING
        """,
        (canonical_name, utc_now_iso()),
    )
    return _lookup_id(
        conn, "SELECT id FROM teams WHERE canonical_name = ?", (canonical_name,)
    )


def upsert_fixture(
    conn: sqlite3.Connection,
    competition_id: int,
    kickoff_utc: str,
    home_team_id: int,
    away_team_id: int,
    *,
    stage: str | None = None,
) -> int:
    """Insert a fixture on its natural key (idempotent); return its id."""
    conn.execute(
        """
            INSERT INTO fixtures
(competition_id, kickoff_utc, home_team_id,
            away_team_id, stage)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(competition_id,
            kickoff_utc, home_team_id, away_team_id)
DO NOTHING
        """,
        (competition_id, kickoff_utc, home_team_id, away_team_id, stage),
    )
    return _lookup_id(
        conn,
        """
            SELECT id FROM fixtures WHERE competition_id = ? AND kickoff_utc = ?
AND
            home_team_id = ? AND away_team_id = ?
        """,
        (competition_id, kickoff_utc, home_team_id, away_team_id),
    )


def update_fixture_kickoff(
    conn: sqlite3.Connection, fixture_id: int, kickoff_utc: str
) -> None:
    """Reschedule: move an existing fixture's kickoff（票 35：改期不新造比赛）。"""
    conn.execute(
        "UPDATE fixtures SET kickoff_utc = ? WHERE id = ?", (kickoff_utc, fixture_id)
    )


def find_fixture_by_source_match(
    conn: sqlite3.Connection, kind: str, source_match_id: str
) -> sqlite3.Row | None:
    """Locate a fixture via a source-system match id (e.g. sporttery matchId)."""
    return conn.execute(
        """
            SELECT f.* FROM fixtures f JOIN match_codes mc ON mc.fixture_id = f.id
WHERE
            mc.kind = ? AND mc.source_match_id = ?
        """,
        (kind, source_match_id),
    ).fetchone()


def unique_jc_fixture_by_source_match(
    conn: sqlite3.Connection, source_match_id: str
) -> tuple[int, str] | None:
    """
    源T match id → (fixture_id, kickoff_utc)；仅当 id 唯一命中一个竞彩场次。

    池映射 id 直连（pool-mapping-goals4/01）专用：多 fixture 命中=歧义，
    返回 None 由消费端回落名字+时间窗路径，不猜。
    """
    rows = conn.execute(
        """
            SELECT DISTINCT f.id AS fid, f.kickoff_utc AS kickoff
            FROM fixtures f
            JOIN match_codes mc ON mc.fixture_id = f.id
            WHERE mc.kind = 'jingcai' AND mc.source_match_id = ?
        """,
        (source_match_id,),
    ).fetchall()
    if len(rows) != 1:
        return None
    return int(rows[0]["fid"]), str(rows[0]["kickoff"])


def jc_board_rows_in_horizon(
    conn: sqlite3.Connection,
    *,
    business_dates: tuple[str, ...],
    kickoff_from_iso: str,
    kickoff_to_iso: str,
) -> list[sqlite3.Row]:
    """
    竞彩业务日 × [from, to] 开球窗内的板上场次（票 05 等源T 面）。

    fid/编号/开球/队名；窗含已开球场（from 可早于 now——晨检看昨夜
    深夜场残差）。fixtures/match_codes 属主查询（ADR-0008）。
    """
    marks = ",".join("?" for _ in business_dates)
    return conn.execute(
        f"""
            SELECT DISTINCT f.id AS fid, f.kickoff_utc AS kickoff,
                   mc.code AS code, ht.canonical_name AS home, at.canonical_name AS away
            FROM fixtures f
            JOIN match_codes mc ON mc.fixture_id = f.id
              AND mc.kind = 'jingcai' AND mc.business_date IN ({marks})
            JOIN teams ht ON ht.id = f.home_team_id
            JOIN teams at ON at.id = f.away_team_id
            WHERE f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        """,  # noqa: S608 — 占位符由 business_dates 定宽构造，非用户输入
        (*business_dates, kickoff_from_iso, kickoff_to_iso),
    ).fetchall()


def jc_fixtures_by_competition_window(
    conn: sqlite3.Connection,
    *,
    competitions: tuple[str, ...],
    kickoff_from_iso: str,
    kickoff_to_iso: str,
) -> list[sqlite3.Row]:
    """
    指定联赛 ∩ 竞彩宇宙 ∩ [from, to) 开球窗的场次（票 34 断点哨兵配对域）。

    DISTINCT fixture 身份 + 主客 canonical 队名 + 联赛名投影；窗为半开
    区间。fixtures/match_codes/competitions/teams 属主查询（ADR-0008），
    ISO 周桶等哨兵口径在调用方（evaluation/anchor_sentinel）。
    """
    marks = ",".join("?" for _ in competitions)
    return conn.execute(
        f"""
            SELECT DISTINCT f.id, f.kickoff_utc,
                   ht.canonical_name AS home_name, at.canonical_name AS away_name,
                   c.name AS competition_name
            FROM fixtures f
            JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
            JOIN competitions c ON c.id = f.competition_id
            JOIN teams ht ON ht.id = f.home_team_id
            JOIN teams at ON at.id = f.away_team_id
            WHERE c.name IN ({marks})
              AND f.kickoff_utc >= ? AND f.kickoff_utc < ?
            ORDER BY f.id
        """,  # noqa: S608 — 占位符由 competitions 定宽构造，非用户输入
        (*competitions, kickoff_from_iso, kickoff_to_iso),
    ).fetchall()


def fixture_counts_by_competition(
    conn: sqlite3.Connection, *, kickoff_from_iso: str, kickoff_to_iso: str
) -> dict[str, int]:
    """
    [from, to) 开球窗内按联赛的场次数（vision-build 票 08 联赛分布信号读面）。

    fixtures/competitions 属主查询（ADR-0008）；半开窗与断点哨兵同语义。
    PSI 口径与越阈判定在调用方（evaluation/contraction，prereg 附录 C）。
    """
    rows = conn.execute(
        """
            SELECT c.name AS competition_name, COUNT(*) AS n
            FROM fixtures f
            JOIN competitions c ON c.id = f.competition_id
            WHERE f.kickoff_utc >= ? AND f.kickoff_utc < ?
            GROUP BY c.name
        """,
        (kickoff_from_iso, kickoff_to_iso),
    ).fetchall()
    return {str(row["competition_name"]): int(row["n"]) for row in rows}


def upsert_match_code(conn: sqlite3.Connection, code: MatchCodeInput) -> int:
    """Insert or refresh an official sales code for a fixture; return its id."""
    conn.execute(
        """
            INSERT INTO match_codes
(fixture_id, kind, business_date, code,
            source_match_id, is_single)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(kind,
            business_date, code) DO UPDATE SET
fixture_id=excluded.fixture_id,
            source_match_id=excluded.source_match_id,
is_single=excluded.is_single
        """,
        (
            code.fixture_id,
            code.kind,
            code.business_date,
            code.code,
            code.source_match_id,
            code.is_single,
        ),
    )
    return _lookup_id(
        conn,
        "SELECT id FROM match_codes WHERE kind = ? AND business_date = ? AND code = ?",
        (code.kind, code.business_date, code.code),
    )


def record_quote_observation(conn: sqlite3.Connection, obs: ObservationInput) -> int:
    """Append one raw-observation evidence row; return its id."""
    cur = conn.execute(
        """
            INSERT INTO quote_observations
(source, purpose, observed_at, source_updated_at, snapshot_at,
            endpoint, parse_version, raw_sha256, raw_ref, summary, created_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            obs.source,
            obs.purpose.value,
            obs.observed_at,
            obs.source_updated_at,
            obs.snapshot_at,
            obs.endpoint,
            obs.parse_version,
            obs.raw_sha256,
            obs.raw_ref,
            obs.summary,
            utc_now_iso(),
        ),
    )
    row_id = int(cur.lastrowid or 0)
    if row_id <= 0:
        raise RuntimeError("quote_observation insert failed")
    return row_id


@dataclass(frozen=True)
class FixtureBrief:
    """Compact fixture display identity for ticket/receipt/history enrichment."""

    fixture_id: int
    match_code: str | None
    home_team: str
    away_team: str
    competition: str | None = None
    kickoff_utc: str | None = None
    business_date: str | None = None


def fixture_briefs_by_ids(
    conn: sqlite3.Connection, fixture_ids: Iterable[int]
) -> dict[int, FixtureBrief]:
    """Batch-load ``FixtureBrief`` metadata keyed by ``fixture_id``."""
    ids = sorted({int(fid) for fid in fixture_ids})
    if not ids:
        return {}
    out: dict[int, FixtureBrief] = {}
    chunk_size = 900
    for start in range(0, len(ids), chunk_size):
        chunk = ids[start : start + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT f.id AS fixture_id,
                   f.kickoff_utc AS kickoff_utc,
                   c.name AS competition,
                   (
                       SELECT mc.code FROM match_codes mc
                       WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
                       ORDER BY mc.business_date DESC, mc.code
                       LIMIT 1
                   ) AS match_code,
                   (
                       SELECT mc.business_date FROM match_codes mc
                       WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
                       ORDER BY mc.business_date DESC, mc.code
                       LIMIT 1
                   ) AS business_date,
                   ht.canonical_name AS home_team,
                   at2.canonical_name AS away_team
            FROM fixtures f
            JOIN competitions c ON c.id = f.competition_id
            JOIN teams ht ON ht.id = f.home_team_id
            JOIN teams at2 ON at2.id = f.away_team_id
            WHERE f.id IN ({placeholders})
            """,  # noqa: S608 constant placeholder expansion
            chunk,
        ).fetchall()
        for row in rows:
            out[int(row["fixture_id"])] = FixtureBrief(
                fixture_id=int(row["fixture_id"]),
                match_code=(
                    str(row["match_code"]) if row["match_code"] is not None else None
                ),
                home_team=str(row["home_team"]),
                away_team=str(row["away_team"]),
                competition=(
                    str(row["competition"]) if row["competition"] is not None else None
                ),
                kickoff_utc=(
                    str(row["kickoff_utc"]) if row["kickoff_utc"] is not None else None
                ),
                business_date=(
                    str(row["business_date"])
                    if row["business_date"] is not None
                    else None
                ),
            )
    return out


def pending_draw_fixtures_window(
    conn: sqlite3.Connection,
    *,
    business_dates: tuple[str, ...],
    open_fixture_ids: Iterable[int],
    now_utc_iso: str,
) -> list[sqlite3.Row]:
    """待出赛果清单（WC-05）：近 3 日已开赛场次 ∪ 挂未结注场次（剔除已有赛果）。"""
    open_ids = sorted({int(fid) for fid in open_fixture_ids})
    date_marks = ",".join("?" for _ in business_dates)
    params: list[object] = [*business_dates, now_utc_iso]
    open_clause = ""
    if open_ids:
        open_marks = ",".join("?" for _ in open_ids)
        open_clause = f" OR f.id IN ({open_marks})"
        params.extend(open_ids)
    return conn.execute(
        f"""
        SELECT f.id AS fixture_id,
               f.kickoff_utc AS kickoff_utc,
               c.name AS competition,
               (
                   SELECT mc.code FROM match_codes mc
                   WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
                   ORDER BY mc.business_date DESC, mc.code
                   LIMIT 1
               ) AS match_code,
               (
                   SELECT mc.business_date FROM match_codes mc
                   WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
                   ORDER BY mc.business_date DESC, mc.code
                   LIMIT 1
               ) AS business_date,
               ht.canonical_name AS home_team,
               at2.canonical_name AS away_team
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams at2 ON at2.id = f.away_team_id
        LEFT JOIN draw_results dr ON dr.fixture_id = f.id
        WHERE dr.id IS NULL
          AND (
              (
                  EXISTS (
                      SELECT 1 FROM match_codes mc2
                      WHERE mc2.fixture_id = f.id
                        AND mc2.kind = 'jingcai'
                        AND mc2.business_date IN ({date_marks})
                  )
                  AND f.kickoff_utc <= ?
              )
              {open_clause}
          )
        ORDER BY f.kickoff_utc ASC, f.id ASC
        """,  # noqa: S608
        params,
    ).fetchall()


def upcoming_fixtures_within(
    conn: sqlite3.Connection, now_utc_iso: str, end_utc_iso: str
) -> list[sqlite3.Row]:
    """Return fixtures kicking off in ``[now_utc_iso, end_utc_iso]`` with team names."""
    return conn.execute(
        """
        SELECT f.id AS fixture_id, f.kickoff_utc,
               c.name AS competition_name,
               ht.canonical_name AS home_team,
               at.canonical_name AS away_team
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams at ON at.id = f.away_team_id
        WHERE f.kickoff_utc >= ? AND f.kickoff_utc <= ?
        ORDER BY f.kickoff_utc, f.id
        """,
        (now_utc_iso, end_utc_iso),
    ).fetchall()


def latest_observation_time(conn: sqlite3.Connection) -> str | None:
    """最新原始观测时刻（无行 None）——采集活性读数（晨检消费，ADR-0008）。"""
    row = conn.execute(
        "SELECT MAX(observed_at) AS m FROM quote_observations"
    ).fetchone()
    return None if row is None or row["m"] is None else str(row["m"])


def latest_sporttery_observation_time(conn: sqlite3.Connection) -> str | None:
    """最新竞彩官方原始观测时刻（无行 None）——日间确认新鲜度节流读数。"""
    row = conn.execute(
        "SELECT MAX(observed_at) AS m FROM quote_observations"
        " WHERE source = 'sporttery'"
    ).fetchone()
    return None if row is None or row["m"] is None else str(row["m"])


def has_future_on_sale_jingcai_fixture(conn: sqlite3.Connection, now_iso: str) -> bool:
    """True when any future-kickoff Jingcai fixture currently has ``on_sale`` status."""
    row = conn.execute(
        """
        SELECT 1
        FROM fixtures f
        JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
        WHERE f.kickoff_utc > ?
          AND COALESCE(
              (
                  SELECT s.sale_state
                  FROM sale_statuses s
                  WHERE s.fixture_id = f.id
                  ORDER BY s.observed_at DESC, s.id DESC
                  LIMIT 1
              ),
              'unknown'
          ) = 'on_sale'
        LIMIT 1
        """,
        (now_iso,),
    ).fetchone()
    return row is not None


def ms_to_iso(ms: int) -> str:
    """毫秒时间戳 → UTC 秒精度 ISO 串（与 ``observed_at`` 现役写入格式同构）。"""
    return datetime.fromtimestamp(ms // 1000, tz=UTC).isoformat(timespec="seconds")


def observations_asof(
    conn: sqlite3.Connection,
    as_of_ms: int,
    *,
    source: str,
    endpoint: str,
    limit: int | None = None,
) -> Iterator[sqlite3.Row]:
    """
    ``observed_at`` 不晚于 as_of 的观测行，从新到旧（同锚菜单回放读口）。

    截断到秒精度 ISO 串比较（全库 UTC 归一秒精度，同
    ``latest_sale_status_asof`` 纪律）；``limit`` 为空即不设上限，调用方
    逐条消费可提前停。
    """
    sql = """
        SELECT * FROM quote_observations
        WHERE source = ? AND endpoint = ? AND observed_at <= ?
        ORDER BY observed_at DESC, id DESC
    """
    params: list[Any] = [source, endpoint, ms_to_iso(as_of_ms)]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    yield from conn.execute(sql, params)


def observations_after(
    conn: sqlite3.Connection,
    after_ms: int,
    *,
    source: str,
    endpoint: str,
    limit: int | None = None,
) -> Iterator[sqlite3.Row]:
    """``observed_at`` 晚于 after 的观测行，从旧到新（停售证据前向扫描）。"""
    sql = """
        SELECT * FROM quote_observations
        WHERE source = ? AND endpoint = ? AND observed_at > ?
        ORDER BY observed_at ASC, id ASC
    """
    params: list[Any] = [source, endpoint, ms_to_iso(after_ms)]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    yield from conn.execute(sql, params)


def record_had_confirmation(
    conn: sqlite3.Connection, fixture_id: int, observed_at: str, observation_id: int
) -> None:
    """
    追加一条 had 报价确认观测关联（票 03；v40 表）。

    每次成功观测（无论价格是否变化）都留 (observation, fixture) 关联——
    同价重采被快照自然键去重后，本表仍是"最近一次成功确认"的证据源。
    UNIQUE(observation_id, fixture_id) 吸收同证据重解析；observed_at 冗余
    自观测行（as-of 单表 MAX 免 join，与 sale_statuses 同范式）。
    """
    conn.execute(
        """
        INSERT OR IGNORE INTO had_quote_confirmations
            (observation_id, fixture_id, observed_at, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (observation_id, fixture_id, observed_at, utc_now_iso()),
    )


def record_parlay_formulas(
    conn: sqlite3.Connection,
    formulas_sha256: str,
    formulas: Mapping[str, Collection[str]],
    observation_id: int,
) -> None:
    """
    落一份过关公式表（内容寻址：同内容只留一行；v77 表）。

    公式表是 payload 级的静态规则，逐份原文相同——按内容哈希存一份，确认
    关联行只引用哈希，不在每行里重复整张表。
    """
    conn.execute(
        """
            INSERT OR IGNORE INTO parlay_formula_tables
                (formulas_sha256, formulas, first_observation_id, created_at)
            VALUES (?, ?, ?, ?)
        """,
        (
            formulas_sha256,
            json.dumps(
                {code: sorted(names) for code, names in sorted(formulas.items())},
                ensure_ascii=False,
                sort_keys=True,
            ),
            observation_id,
            utc_now_iso(),
        ),
    )


def parlay_formulas_table(
    conn: sqlite3.Connection, formulas_sha256: str
) -> dict[str, list[str]] | None:
    """按内容哈希取过关公式表（玩法 → 公式列表）；没存过=None。"""
    row = conn.execute(
        "SELECT formulas FROM parlay_formula_tables WHERE formulas_sha256 = ?",
        (formulas_sha256,),
    ).fetchone()
    return None if row is None else json.loads(str(row["formulas"]))


def record_quote_confirmation(
    conn: sqlite3.Connection, confirmation: QuoteConfirmationInput
) -> bool:
    """
    追加一条同拍确认关联（v77 表，append-only）；返回是否真的追加了。

    自然键 (observation_id, fixture_id, match_id)：同一份证据重解析时跳过。
    """
    cur = conn.execute(
        """
            INSERT OR IGNORE INTO quote_confirmations
                (observation_id, fixture_id, match_id, business_date, sale_state,
                 blocks, switches, formulas_sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            confirmation.observation_id,
            confirmation.fixture_id,
            confirmation.match_id,
            confirmation.business_date,
            confirmation.sale_state,
            json.dumps(confirmation.blocks, ensure_ascii=False, sort_keys=True),
            (
                json.dumps(confirmation.switches, ensure_ascii=False, sort_keys=True)
                if confirmation.switches is not None
                else None
            ),
            confirmation.formulas_sha256,
            utc_now_iso(),
        ),
    )
    return cur.rowcount > 0


#: 确认关联行连同观测行的时刻与原文哈希（读口共用的一份 SELECT）
_CONFIRMATION_SELECT = """
    SELECT c.observation_id, c.fixture_id, c.match_id, c.business_date,
           c.sale_state, c.blocks, c.switches, c.formulas_sha256,
           q.observed_at, q.raw_sha256
    FROM quote_confirmations c
    JOIN quote_observations q ON q.id = c.observation_id
"""


def quote_confirmation(
    conn: sqlite3.Connection, observation_id: int, fixture_id: int
) -> sqlite3.Row | None:
    """某次观测对某场的确认关联（同场多编号取最晚业务日的）；无=None。"""
    return conn.execute(
        _CONFIRMATION_SELECT
        + " WHERE c.observation_id = ? AND c.fixture_id = ?"
        + " ORDER BY c.business_date DESC, c.id DESC LIMIT 1",
        (observation_id, fixture_id),
    ).fetchone()


def latest_confirmation_asof(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> sqlite3.Row | None:
    """as_of 前最近一条对该场留有确认关联的观测（不读原文）；无=None。"""
    return conn.execute(
        _CONFIRMATION_SELECT
        + " WHERE c.fixture_id = ? AND q.observed_at <= ?"
        + " ORDER BY q.observed_at DESC, c.observation_id DESC LIMIT 1",
        (fixture_id, as_of),
    ).fetchone()


def snapshots_at_source_clock(
    conn: sqlite3.Connection, fixture_id: int, market_code: str, captured_at: str
) -> list[sqlite3.Row]:
    """
    某场某玩法在某个价钟（价块源自报时刻）上的全部快照行。

    确认关联靠 (场, 玩法, 价钟) 连回各选项的价。不限 purpose：同一价钟下同一
    选项出现两个价就是自然键歧义，由读口 fail-closed。
    """
    return conn.execute(
        """
            SELECT selection_code, odds, meta FROM odds_snapshots
            WHERE fixture_id = ? AND market_code = ? AND source = 'sporttery'
              AND captured_at = ?
        """,
        (fixture_id, market_code, captured_at),
    ).fetchall()


def latest_had_confirmation_asof(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> str | None:
    """as_of 前最近一次 had 报价成功确认的观测时刻（无行返回 None）。"""
    row = conn.execute(
        """
        SELECT MAX(observed_at) AS latest FROM had_quote_confirmations
        WHERE fixture_id = ? AND observed_at <= ?
        """,
        (fixture_id, as_of),
    ).fetchone()
    return str(row["latest"]) if row["latest"] else None


def append_sale_status(conn: sqlite3.Connection, status: SaleStatusInput) -> int:
    """Append a sale-status observation (append-only 时序, 票 35)."""
    cur = conn.execute(
        """
            INSERT INTO sale_statuses
(fixture_id, market_code, sale_state, single_eligible, observed_at,
            source_updated_at, observation_id, created_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            status.fixture_id,
            status.market_code,
            status.sale_state,
            None if status.single_eligible is None else int(status.single_eligible),
            status.observed_at,
            status.source_updated_at,
            status.observation_id,
            utc_now_iso(),
        ),
    )
    row_id = int(cur.lastrowid or 0)
    if row_id <= 0:
        raise RuntimeError("sale_status insert failed")
    return row_id


def sale_status_row_exists(conn: sqlite3.Connection, status: SaleStatusInput) -> bool:
    """
    同自然键的销售状态行是否已存在（票 38 重解析幂等用）。

    自然键 = 证据身份（observation_id + observed_at）+ 判定内容
    （fixture/market/sale_state/single_eligible）。实时采集每次观测有
    新 observation_id，不会被本判重吸收（票 35"报价未变也保留观测证据"）；
    只有对同一证据的重解析才会命中跳过。observation_id 为空的调用没有
    证据身份，由调用方决定是否判重。
    """
    row = conn.execute(
        """
            SELECT 1 FROM sale_statuses
            WHERE fixture_id = ? AND observed_at = ?
              AND market_code IS ? AND sale_state = ?
              AND single_eligible IS ?
              AND observation_id IS ?
            LIMIT 1
        """,
        (
            status.fixture_id,
            status.observed_at,
            status.market_code,
            status.sale_state,
            None if status.single_eligible is None else int(status.single_eligible),
            status.observation_id,
        ),
    ).fetchone()
    return row is not None


#: 竞彩每日销售窗缺省界（北京时；票09 考据 ~11:30–22:00）。开售侧由当日
#: 首个 on_sale 观测锚覆写（开售是全局事件；开得晚的日子缺省界自愈）。
SALE_WINDOW_DEFAULT_OPEN = dtime(11, 30)
SALE_WINDOW_DEFAULT_CLOSE = dtime(22, 0)


def beijing_day(ts: str) -> str:
    """ISO 时刻 → 北京日历日（销售窗锚的日键）。"""
    return beijing_naive(ts).strftime("%Y-%m-%d")


def sale_window_anchor(conn: sqlite3.Connection, beijing_day: str) -> str | None:
    """
    该北京日首个 on_sale 观测时刻（ISO UTC）；当日未观测到开售则 None。

    前提（correctness W1/I1/I3，2026-11-01 审；票 04 观测加密后语义更新）：
    锚是首**观测**非真开售时刻——[缺省开, 锚) 盲带内的窗外归因偏保守。
    观测密度（票 04 起）：10:00/12:30/16:30/19:00 定拍 + probe 开售轮询
    （北京 [11:00,12:30) 零候选带内 5 分钟一拍至翻转）→ 销售日锚精度
    ≈5 分钟，盲带收窄至轮询拍距；单条异常早观测会前移当日锚；区间
    比较按字典序，仅限 observed_at 全库 UTC 归一秒精度格式（现役写入
    方恒如此）；不钳位 at 之后的行——回溯归因取当日终锚是设计，live
    前视由写入侧 observed_at≤墙钟保证。
    """
    start = beijing_naive_to_utc(f"{beijing_day} 00:00")
    if start is None:
        return None
    end = start + timedelta(hours=24)
    row = conn.execute(
        """
            SELECT MIN(observed_at) FROM sale_statuses
            WHERE sale_state = 'on_sale'
              AND observed_at >= ? AND observed_at < ?
        """,
        (start.isoformat(timespec="seconds"), end.isoformat(timespec="seconds")),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def sale_window_anchor_for(conn: sqlite3.Connection, at: str) -> str | None:
    """At 时刻所属北京日的开售锚（had-quote 单点判定用）。"""
    return sale_window_anchor(conn, beijing_day(at))


def on_sale_kickoffs(conn: sqlite3.Connection) -> list[str]:
    """Return distinct ``kickoff_utc`` values for currently on-sale fixtures."""
    rows = conn.execute(
        """
        SELECT DISTINCT f.kickoff_utc
        FROM fixtures f
        JOIN sale_statuses s ON s.fixture_id = f.id
        WHERE s.sale_state = 'on_sale'
          AND s.observed_at = (
              SELECT MAX(s2.observed_at) FROM sale_statuses s2
              WHERE s2.fixture_id = f.id
          )
        """
    ).fetchall()
    return [str(r[0]) for r in rows]


def sale_window_phase(at: str, *, anchor: str | None = None) -> str:
    """
    时刻的每日销售窗相位：``pre_open | in_window | post_close``。

    锚存在用锚的开售墙钟（跨北京日的锚弃用——相位按当日窗解释），
    否则缺省 11:30；收市恒缺省 22:00。区间半开 [open, close)。
    sellStatus 窗外=未开售是相位事实，消费方据此归因
    （sale-window-derivation 票 01）。
    """
    wall = beijing_naive(at).time()
    open_wall = SALE_WINDOW_DEFAULT_OPEN
    if anchor and beijing_day(anchor) == beijing_day(at):
        open_wall = beijing_naive(anchor).time()
    if wall >= SALE_WINDOW_DEFAULT_CLOSE:
        return "post_close"
    if wall >= open_wall:
        return "in_window"
    return "pre_open"


def not_on_sale_reject_reason(phase: str) -> str:
    """未开售拒绝理由（两消费方单一出处）：窗内=场次级，窗外=相位事实。"""
    return "sale_not_on_sale" if phase == "in_window" else "sale_window_closed"


def latest_sale_status_asof(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    as_of: str,
) -> sqlite3.Row | None:
    """
    Latest known sale status for a fixture/market at a decision time.

    市场级行（market_code 精确匹配）优先于比赛级行（market_code IS NULL）；
    只取 observed_at 不晚于 as_of 的观测——之后的观测不能证明当时状态。
    """
    return conn.execute(
        """
            SELECT * FROM sale_statuses
            WHERE fixture_id = ? AND observed_at <= ?
              AND (market_code = ? OR market_code IS NULL)
            ORDER BY (market_code = ?) DESC, observed_at DESC, id DESC
            LIMIT 1
        """,
        (fixture_id, as_of, market_code, market_code),
    ).fetchone()


def latest_market_status_asof(
    conn: sqlite3.Connection, fixture_id: int, market_code: str, as_of: str
) -> sqlite3.Row | None:
    """
    as_of 前最近一条**玩法级**销售状态行，且必须有观测行作证据身份。

    与 ``latest_sale_status_asof`` 的区别：不回落到比赛级行——复审的
    「名义停售前有玩法状态」按玩法级行单独计（quant-data-repair 票 03）；
    ``observation_id`` 为空的行（手工追加、无原文可回）不算证据。
    """
    return conn.execute(
        """
            SELECT * FROM sale_statuses
            WHERE fixture_id = ? AND market_code = ? AND observed_at <= ?
              AND observation_id IN (SELECT id FROM quote_observations)
            ORDER BY observed_at DESC, id DESC
            LIMIT 1
        """,
        (fixture_id, market_code, as_of),
    ).fetchone()


def latest_match_sale_state_asof(
    conn: sqlite3.Connection, fixture_id: int, as_of: str
) -> sqlite3.Row | None:
    """
    as_of 前最近一条**比赛级**销售状态行（market_code IS NULL）。

    采集逐拍落的比赛级行与探针的「消失即停售」行同属这一族。
    ``latest_sale_status_asof`` 让市场级行优先，晚于玩法行的比赛级停售
    行不被读为停售；同锚菜单回放需单独看这一族，免得显式停售证据被
    较旧的玩法行盖住。
    """
    return conn.execute(
        """
            SELECT * FROM sale_statuses
            WHERE fixture_id = ? AND market_code IS NULL AND observed_at <= ?
            ORDER BY observed_at DESC, id DESC
            LIMIT 1
        """,
        (fixture_id, as_of),
    ).fetchone()


def sale_statuses_asof(
    conn: sqlite3.Connection, fixture_ids: Sequence[int], as_of: str
) -> dict[tuple[int, str | None], sqlite3.Row]:
    """Latest status per market and for the whole event, all on the same cut."""
    if not fixture_ids:
        return {}
    rows = conn.execute(
        """
        SELECT * FROM (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY fixture_id,market_code
                ORDER BY observed_at DESC,id DESC
            ) AS rn
            FROM sale_statuses
            WHERE fixture_id IN (SELECT value FROM json_each(?)) AND observed_at <= ?
        ) WHERE rn=1
    """,
        (json.dumps(list(fixture_ids)), as_of),
    )
    return {(int(row["fixture_id"]), row["market_code"]): row for row in rows}


def latest_sale_status_asof_bulk(
    conn: sqlite3.Connection,
    fixture_ids: list[int],
    market_code: str,
    as_of: str,
) -> dict[int, sqlite3.Row]:
    """Use the same market-first fallback as latest_sale_status_asof."""
    rows = sale_statuses_asof(conn, fixture_ids, as_of)
    return {
        fid: row
        for fid in fixture_ids
        if (row := rows.get((fid, market_code), rows.get((fid, None)))) is not None
    }


def insert_odds_snapshot(conn: sqlite3.Connection, snap: SnapshotInput) -> int | None:
    """
    Append an odds snapshot; returns new id, None when an identical row exists.

    Append-only（ADR 0001）：同自然键的重复采集以 ``INSERT OR IGNORE`` 吸收，
    永不修改既有行。observed_at/source_updated_at/observation_id 是票 35
    证据列；旧行为 NULL（时间语义按源解释，未知不倒填）。
    """
    cur = conn.execute(
        """
            INSERT OR IGNORE INTO odds_snapshots
            (fixture_id, market_code, selection_code, source, purpose, odds,
             captured_at, observed_at, source_updated_at, observation_id,
             meta, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snap.fixture_id,
            snap.market_code,
            snap.selection_code,
            snap.source,
            snap.purpose.value,
            snap.odds,
            snap.captured_at,
            snap.observed_at,
            snap.source_updated_at,
            snap.observation_id,
            json.dumps(snap.meta, ensure_ascii=False) if snap.meta else None,
            utc_now_iso(),
        ),
    )
    if cur.rowcount > 0 and cur.lastrowid:
        return int(cur.lastrowid)
    return None


def _latest_from_rows(
    rows: list[sqlite3.Row],
    time_key: str = "captured_at",
) -> dict[str, tuple[float, str]]:
    """时间序行 → 每选项最新 (odds, time_key)（后行覆盖前行）。"""
    latest: dict[str, tuple[float, str]] = {}
    for row in rows:
        latest[str(row["selection_code"])] = (
            float(row["odds"]),
            str(row[time_key]),
        )
    return latest


def latest_odds_by_selection(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    source: str,
) -> dict[str, tuple[float, str]]:
    """Latest snapshot per selection for one (fixture, market, source)."""
    rows = conn.execute(
        """
            SELECT selection_code, odds, captured_at FROM odds_snapshots
WHERE fixture_id
            = ? AND market_code = ? AND source = ?
ORDER BY captured_at, odds
        """,
        (fixture_id, market_code, source),
    ).fetchall()
    return _latest_from_rows(rows)


def jingcai_roster(conn: sqlite3.Connection, business_date: str) -> list[sqlite3.Row]:
    """某业务日的竞彩在售场次名册（auto-paper 票 03 决策面原料）。"""
    return conn.execute(
        """
        SELECT mc.code AS match_code, f.id AS fixture_id, f.kickoff_utc
        FROM match_codes mc
        JOIN fixtures f ON f.id = mc.fixture_id
        WHERE mc.kind = 'jingcai' AND mc.business_date = ?
        ORDER BY mc.code
        """,
        (business_date,),
    ).fetchall()


# 有效观测时刻表达式（票 01 准入语义单源）：observed_at 缺失时仅 odds_api
# 旧行兜底 captured_at；sporttery 旧行观测未知=不可证明可见，不进锚
_EFFECTIVE_SEEN_AT = (
    "COALESCE(observed_at, CASE WHEN source LIKE 'odds_api:%' THEN captured_at END)"
)


def latest_odds_evidence_asof(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    as_of: str,
    *,
    source: str = "sporttery",
) -> dict[str, sqlite3.Row]:
    """
    as-of 有效观测价 + 行身份（auto-paper 票 03 官方性通道）。

    与 latest_odds_by_selection_asof 同准入语义（有效观测时刻 <= as_of，
    观测时刻未知不进锚），但保留整行（id/meta）供腿级证据身份与
    goal_line 提取——返回 selection -> Row(id, odds, meta, seen_at)。
    """
    rows = conn.execute(
        f"""
        SELECT id, selection_code, odds, meta, {_EFFECTIVE_SEEN_AT} AS seen_at
        FROM odds_snapshots
        WHERE fixture_id = ? AND market_code = ? AND source = ?
          AND {_EFFECTIVE_SEEN_AT} <= ?
        ORDER BY seen_at, odds
        """,  # noqa: S608 — seen 为常量表达式，值全参数化
        (fixture_id, market_code, source, as_of),
    ).fetchall()
    latest: dict[str, sqlite3.Row] = {}
    for row in rows:
        latest[str(row["selection_code"])] = row
    return latest


def latest_odds_evidence_asof_bulk(
    conn: sqlite3.Connection,
    fixture_ids: Sequence[int],
    market_codes: Sequence[str],
    as_of: str,
    *,
    source: str = "sporttery",
) -> dict[tuple[int, str], dict[str, sqlite3.Row]]:
    """Batch ``latest_odds_evidence_asof`` keyed by ``(fixture_id, market)``."""
    ids = sorted({int(fid) for fid in fixture_ids})
    mkts = sorted({str(m) for m in market_codes})
    if not ids or not mkts:
        return {}
    fixture_ph = ", ".join("?" for _ in ids)
    market_ph = ", ".join("?" for _ in mkts)
    rows = conn.execute(
        f"""
        SELECT id, fixture_id, market_code, selection_code, odds, meta, seen_at FROM (
            SELECT id, fixture_id, market_code, selection_code, odds, meta,
                {_EFFECTIVE_SEEN_AT} AS seen_at,
                ROW_NUMBER() OVER (
                    PARTITION BY fixture_id, market_code, selection_code
                    ORDER BY {_EFFECTIVE_SEEN_AT} DESC, odds DESC
                ) AS rn
            FROM odds_snapshots
            WHERE fixture_id IN ({fixture_ph})
              AND market_code IN ({market_ph})
              AND source = ?
              AND {_EFFECTIVE_SEEN_AT} <= ?
        ) WHERE rn = 1
        """,  # noqa: S608 — seen 为常量表达式，占位符定宽构造，值全参数化
        [*ids, *mkts, source, as_of],
    ).fetchall()
    out: dict[tuple[int, str], dict[str, sqlite3.Row]] = {}
    for row in rows:
        out.setdefault((int(row["fixture_id"]), str(row["market_code"])), {})[
            str(row["selection_code"])
        ] = row
    return out


def odds_history_bulk(
    conn: sqlite3.Connection,
    fixture_ids: Sequence[int],
    market_codes: Sequence[str],
    *,
    source: str | None = None,
) -> dict[tuple[int, str], list[sqlite3.Row]]:
    """Batch append-only odds timeline keyed by ``(fixture_id, market_code)``."""
    ids = sorted({int(fid) for fid in fixture_ids})
    mkts = sorted({str(m) for m in market_codes})
    if not ids or not mkts:
        return {}
    fixture_ph = ", ".join("?" for _ in ids)
    market_ph = ", ".join("?" for _ in mkts)
    if source is not None:
        rows = conn.execute(
            f"""
            SELECT * FROM odds_snapshots
            WHERE fixture_id IN ({fixture_ph})
              AND market_code IN ({market_ph})
              AND source = ?
            ORDER BY fixture_id, market_code, captured_at, id
            """,  # noqa: S608 — 占位符定宽构造，值全参数化
            [*ids, *mkts, source],
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT * FROM odds_snapshots
            WHERE fixture_id IN ({fixture_ph})
              AND market_code IN ({market_ph})
            ORDER BY fixture_id, market_code, captured_at, id
            """,  # noqa: S608 — 占位符定宽构造，值全参数化
            [*ids, *mkts],
        ).fetchall()
    out: dict[tuple[int, str], list[sqlite3.Row]] = {}
    for row in rows:
        out.setdefault((int(row["fixture_id"]), str(row["market_code"])), []).append(
            row
        )
    return out


def latest_odds_by_selection_bulk(
    conn: sqlite3.Connection,
    fixture_ids: list[int],
    market_codes: list[str],
    source: str,
    *,
    as_of: str | None = None,
) -> dict[tuple[int, str], dict[str, tuple[float, str]]]:
    """
    (fixture, market) → 每选项最新 (odds, captured_at) 批量窗口查（票 04 D12）。

    与 latest_odds_by_selection 同语义（(captured_at, odds) 后行胜出）；
    传入 ``as_of`` 时改按有效观测时刻 ``<= as_of`` 严守 PIT。
    """
    if not fixture_ids or not market_codes:
        return {}
    fixture_ph = ", ".join("?" for _ in fixture_ids)
    market_ph = ", ".join("?" for _ in market_codes)
    if as_of is not None:
        rows = conn.execute(
            f"""
                SELECT fixture_id, market_code, selection_code, odds,
                    seen_at AS captured_at FROM (
                    SELECT fixture_id, market_code, selection_code, odds,
                        {_EFFECTIVE_SEEN_AT} AS seen_at,
                        ROW_NUMBER() OVER (
                            PARTITION BY fixture_id, market_code, selection_code
                            ORDER BY {_EFFECTIVE_SEEN_AT} DESC, odds DESC
                        ) AS rn
                    FROM odds_snapshots
                    WHERE fixture_id IN ({fixture_ph})
                      AND market_code IN ({market_ph}) AND source = ?
                      AND {_EFFECTIVE_SEEN_AT} <= ?
                ) WHERE rn = 1
            """,  # noqa: S608 占位符拼接
            [*fixture_ids, *market_codes, source, as_of],
        ).fetchall()
    else:
        rows = conn.execute(
            f"""
                SELECT fixture_id, market_code, selection_code, odds, captured_at FROM (
                    SELECT fixture_id, market_code, selection_code, odds, captured_at,
                        ROW_NUMBER() OVER (
                            PARTITION BY fixture_id, market_code, selection_code
                            ORDER BY captured_at DESC, odds DESC
                        ) AS rn
                    FROM odds_snapshots
                    WHERE fixture_id IN ({fixture_ph})
                      AND market_code IN ({market_ph}) AND source = ?
                ) WHERE rn = 1
            """,  # noqa: S608 占位符拼接
            [*fixture_ids, *market_codes, source],
        ).fetchall()
    latest: dict[tuple[int, str], dict[str, tuple[float, str]]] = {}
    for row in rows:
        latest.setdefault((int(row["fixture_id"]), str(row["market_code"])), {})[
            str(row["selection_code"])
        ] = (float(row["odds"]), str(row["captured_at"]))
    return latest


def latest_odds_by_selection_asof(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    source: str,
    as_of: str,
) -> dict[str, tuple[float, str]]:
    """
    Latest snapshot per selection for one (fixture, market, source) at as_of.

    准入按有效观测时刻（quote_evidence.effective_observed_at 同语义）：
    observed_at ≤ as_of；旧行 odds_api 兜底 captured_at；sporttery 旧行
    observed_at 缺失=观测时刻未知，不可证明该时点可见 → 不进锚（未知不
    伪造，auto-paper 票 01 correctness 修——sporttery 的 captured_at 是
    源调盘时间，晚收的价不得凭倒填的调盘时刻混进锚）。返回 tuple 的
    时间位=有效观测时刻。
    """
    # 有效观测时刻两用（过滤+排序+返回），未知(NULL)行在 <= 比较下自然出局
    seen = (
        "COALESCE(observed_at, CASE WHEN source LIKE 'odds_api:%' THEN captured_at END)"
    )
    rows = conn.execute(
        f"""
        SELECT selection_code, odds, {seen} AS seen_at FROM odds_snapshots
        WHERE fixture_id = ? AND market_code = ? AND source = ?
          AND {seen} <= ?
        ORDER BY seen_at, odds
        """,  # noqa: S608 — seen 为常量表达式，值全参数化
        (fixture_id, market_code, source, as_of),
    ).fetchall()
    return _latest_from_rows(rows, time_key="seen_at")


def odds_history(
    conn: sqlite3.Connection,
    fixture_id: int,
    market_code: str,
    *,
    source: str | None = None,
) -> list[sqlite3.Row]:
    """Full append-only odds timeline for a fixture/market (票 19 验收)."""
    if source is not None:
        return conn.execute(
            """
                SELECT * FROM odds_snapshots WHERE fixture_id = ? AND market_code = ?
AND
                source = ? ORDER BY captured_at, id
            """,
            (fixture_id, market_code, source),
        ).fetchall()
    return conn.execute(
        """
            SELECT * FROM odds_snapshots WHERE fixture_id = ? AND market_code = ?
ORDER
            BY captured_at, id
        """,
        (fixture_id, market_code),
    ).fetchall()


def fixtures_for_business_date(
    conn: sqlite3.Connection, business_date: str
) -> list[sqlite3.Row]:
    """All jingcai fixtures carrying a sales code on a business date."""
    return fixtures_for_business_dates(conn, [business_date])


def find_compatible_fixture_for_teams(
    conn: sqlite3.Connection,
    home_team_id: int,
    away_team_id: int,
    kickoff_utc: str,
    *,
    tolerance_hours: float = 12.0,
) -> sqlite3.Row | None:
    """
    Find an existing fixture matching ``(home_team_id, away_team_id)``.

    Uses a ``±tolerance_hours`` window (MD-04 / Ex-2: late Sporttery MatchCode
    attaches cleanly to a pre-existing CorpusScope/Polymarket fixture).
    """
    target_dt = kickoff_to_utc(kickoff_utc)
    if target_dt is None:
        return None
    rows = conn.execute(
        """
        SELECT * FROM fixtures
        WHERE home_team_id = ? AND away_team_id = ?
        ORDER BY id ASC
        """,
        (home_team_id, away_team_id),
    ).fetchall()
    best: tuple[float, sqlite3.Row] | None = None
    max_seconds = tolerance_hours * 3600.0
    for row in rows:
        cand_dt = kickoff_to_utc(str(row["kickoff_utc"]))
        if cand_dt is None:
            continue
        diff = abs((cand_dt - target_dt).total_seconds())
        if diff <= max_seconds and (best is None or diff < best[0]):
            best = (diff, row)
    return best[1] if best is not None else None


def fixture_detail(conn: sqlite3.Connection, fixture_id: int) -> sqlite3.Row | None:
    """
    One fixture left-joined with sales code/competition/team names (研究页输入).

    MD-04: 解除对 ``match_codes`` 硬内连接，非国彩 ``CorpusScope`` 或 Polymarket
    关联场次也可正常打开单场五联深研（无竞彩编号时 ``match_code`` 为 ``None``）。
    """
    return conn.execute(
        """
        SELECT f.*, mc.code AS match_code, mc.is_single, mc.business_date,
               c.name AS competition_name, c.tier AS competition_tier,
               ht.canonical_name AS home_team, at2.canonical_name AS away_team,
               dr.home_goals AS result_home_goals,
               dr.away_goals AS result_away_goals,
               dr.half_home_goals AS result_half_home_goals,
               dr.half_away_goals AS result_half_away_goals,
               dr.void AS result_void,
               COALESCE(dr.first_seen_at, dr.created_at) AS result_seen_at
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams at2 ON at2.id = f.away_team_id
        LEFT JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
        LEFT JOIN draw_results dr ON dr.fixture_id = f.id
        WHERE f.id = ?
        ORDER BY mc.business_date DESC, mc.code
        LIMIT 1
        """,
        (fixture_id,),
    ).fetchone()


def previous_team_kickoff_utc(
    conn: sqlite3.Connection,
    team_id: int,
    before_kickoff_utc: str,
) -> str | None:
    """查询该队严格早于 ``before_kickoff_utc`` 的最近一场比赛开球时刻（无则 None）。"""
    row = conn.execute(
        """
        SELECT MAX(kickoff_utc) AS prev_ko
        FROM fixtures
        WHERE (home_team_id = ? OR away_team_id = ?)
          AND kickoff_utc < ?
        """,
        (team_id, team_id, before_kickoff_utc),
    ).fetchone()
    if row is None or row["prev_ko"] is None:
        return None
    return str(row["prev_ko"])


def fixtures_for_board_window(  # noqa: C901
    conn: sqlite3.Connection,
    *,
    business_dates: Sequence[str],
    utc_start: str | None = None,
    utc_end: str | None = None,
    competitions: Sequence[str] | None = None,
    sporttery_only: bool = False,
) -> list[sqlite3.Row]:
    """
    Query controlled canonical ``fixtures`` for the desk board (MD-04 / Ex-2).

    - ``sporttery_only=True``: strict Sporttery denominator (matches
      ``fixtures_for_business_dates`` / attribution parity).
    - ``sporttery_only=False``: drives ``FROM fixtures`` with ``LEFT JOIN match_codes``
      so non-Sporttery ``CorpusScope`` / Polymarket fixtures appear with
      ``match_code = None`` (never fabricated sentinels).
    """
    if sporttery_only:
        return fixtures_for_business_dates(conn, business_dates)
    if not business_dates and (utc_start is None or utc_end is None):
        return []
    date_set = set(business_dates)
    comp_set = {c.strip() for c in competitions if c.strip()} if competitions else None
    start_dt = kickoff_to_utc(utc_start) if utc_start else None
    end_dt = kickoff_to_utc(utc_end) if utc_end else None

    where_clauses: list[str] = []
    params: list[object] = []
    if start_dt is not None and end_dt is not None:
        where_clauses.append("f.kickoff_utc >= ? AND f.kickoff_utc <= ?")
        params.extend(
            [
                (start_dt - timedelta(minutes=1)).isoformat(),
                (end_dt + timedelta(minutes=1)).isoformat(),
            ]
        )
    elif business_dates:
        min_d = date.fromisoformat(min(business_dates))
        max_d = date.fromisoformat(max(business_dates))
        pad_start = datetime(
            min_d.year, min_d.month, min_d.day, tzinfo=UTC
        ) - timedelta(days=1)
        pad_end = datetime(max_d.year, max_d.month, max_d.day, tzinfo=UTC) + timedelta(
            days=2
        )
        placeholders = ", ".join("?" for _ in business_dates)
        where_clauses.append(
            f"(mc.business_date IN ({placeholders}) "
            "OR (f.kickoff_utc >= ? AND f.kickoff_utc <= ?))"
        )
        params.extend(business_dates)
        params.extend([pad_start.isoformat(), pad_end.isoformat()])

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    rows = conn.execute(
        f"""
        SELECT f.*, mc.code AS match_code, mc.is_single, mc.source_match_id,
               mc.business_date AS business_date,
               c.name AS competition_name, c.tier AS competition_tier,
               ht.canonical_name AS home_team, at2.canonical_name AS away_team,
               dr.home_goals AS result_home_goals,
               dr.away_goals AS result_away_goals,
               dr.half_home_goals AS result_half_home_goals,
               dr.half_away_goals AS result_half_away_goals,
               dr.void AS result_void,
               COALESCE(dr.first_seen_at, dr.created_at) AS result_seen_at
        FROM fixtures f
        JOIN competitions c ON c.id = f.competition_id
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams at2 ON at2.id = f.away_team_id
        LEFT JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
        LEFT JOIN draw_results dr ON dr.fixture_id = f.id
        {where_sql}
        ORDER BY f.kickoff_utc, mc.code
        """,  # noqa: S608
        tuple(params),
    ).fetchall()
    seen_fids: set[int] = set()
    selected: list[sqlite3.Row] = []
    for row in rows:
        fid = int(row["id"])
        if comp_set is not None and str(row["competition_name"]) not in comp_set:
            continue
        ko_str = str(row["kickoff_utc"])
        ko_dt = kickoff_to_utc(ko_str)
        if start_dt is not None and end_dt is not None:
            if ko_dt is None or not (start_dt <= ko_dt <= end_dt):
                continue
        else:
            bdate = (
                str(row["business_date"])
                if row["business_date"] is not None
                else beijing_day(ko_str)
            )
            if bdate not in date_set:
                continue
        if fid in seen_fids:
            continue
        seen_fids.add(fid)
        selected.append(row)
    return selected


def fixtures_for_business_dates(
    conn: sqlite3.Connection, business_dates: Sequence[str]
) -> list[sqlite3.Row]:
    """
    All jingcai fixtures carrying a sales code on any of the given dates.

    工作台 v2 票 01：场次列表多业务日查询；行内携带 ``mc.business_date`` 供调用方
    按日分组，并左连官方 ``draw_results`` 供 PIT 守门后展示完场比分。
    """
    if not business_dates:
        return []
    placeholders = ", ".join("?" for _ in business_dates)
    return conn.execute(
        f"""
        SELECT f.*, mc.code AS match_code, mc.is_single, mc.source_match_id,
               mc.business_date AS business_date,
               c.name AS competition_name, c.tier AS competition_tier,
               ht.canonical_name AS home_team, at2.canonical_name AS away_team,
               dr.home_goals AS result_home_goals,
               dr.away_goals AS result_away_goals,
               dr.half_home_goals AS result_half_home_goals,
               dr.half_away_goals AS result_half_away_goals,
               dr.void AS result_void,
               COALESCE(dr.first_seen_at, dr.created_at) AS result_seen_at
        FROM match_codes mc
        JOIN fixtures f ON f.id = mc.fixture_id
        JOIN competitions c ON c.id = f.competition_id
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams at2 ON at2.id = f.away_team_id
        LEFT JOIN draw_results dr ON dr.fixture_id = f.id
        WHERE mc.kind = 'jingcai' AND mc.business_date IN ({placeholders})
        ORDER BY f.kickoff_utc, mc.code
        """,  # noqa: S608
        tuple(business_dates),
    ).fetchall()


def set_odds_api_join(
    conn: sqlite3.Connection,
    fixture_id: int,
    event_id: str,
    sport_key: str,
    method: str,
) -> None:
    """Persist a sporttery↔Odds API fixture join (票 20 映射表)."""
    conn.execute(
        """
            UPDATE fixtures SET odds_api_event_id = ?, odds_api_sport_key = ?,
            join_method = ?, joined_at = ? WHERE id = ?
        """,
        (event_id, sport_key, method, utc_now_iso(), fixture_id),
    )


def fixtures_for_events(
    conn: sqlite3.Connection, event_ids: list[str]
) -> list[sqlite3.Row]:
    """按 Odds API event id 批量取场次行（别名回填用）。"""
    if not event_ids:
        return []
    placeholders = ", ".join("?" for _ in event_ids)
    return conn.execute(
        f"""
        SELECT id, odds_api_event_id, home_team_id, away_team_id FROM fixtures
        WHERE odds_api_event_id IN ({placeholders})
        """,  # noqa: S608
        event_ids,
    ).fetchall()


def pending_jingcai_fixtures(
    conn: sqlite3.Connection, now_utc: str
) -> list[sqlite3.Row]:
    """Fixtures kicked off but without a draw result yet (结算扫描输入)."""
    return conn.execute(
        """
            SELECT f.* FROM fixtures f
WHERE f.kickoff_utc <= ?
AND f.id IN (SELECT
            fixture_id FROM match_codes WHERE kind = 'jingcai')
AND f.id NOT IN (SELECT
            fixture_id FROM draw_results)
ORDER BY f.kickoff_utc
        """,
        (now_utc,),
    ).fetchall()


def get_fixture(conn: sqlite3.Connection, fixture_id: int) -> sqlite3.Row | None:
    """Fetch one fixture row."""
    return conn.execute("SELECT * FROM fixtures WHERE id = ?", (fixture_id,)).fetchone()


def joined_fixtures_in_window(
    conn: sqlite3.Connection, start_utc: str, end_utc: str
) -> list[sqlite3.Row]:
    """
    已 join 且开赛时间落在 [start, end] 的场次（closing 前置检查，票 37）。

    join 判定仍是 odds_api 原口径（本查询的消费者 oddsapi 锚拉/closing
    前置都是 odds_api 原生面）；广义 joined（odds_api ∪ srct 链）候选面
    用 fixtures_in_window + mapping 判定。
    """
    return conn.execute(
        """
        SELECT * FROM fixtures
        WHERE odds_api_event_id IS NOT NULL
          AND kickoff_utc >= ? AND kickoff_utc <= ?
        ORDER BY kickoff_utc
        """,
        (start_utc, end_utc),
    ).fetchall()


def fixtures_in_window(
    conn: sqlite3.Connection, start_utc: str, end_utc: str
) -> list[sqlite3.Row]:
    """开赛时间落在 [start, end] 的全部场次（join 判定归调用方）。"""
    return conn.execute(
        """
        SELECT * FROM fixtures
        WHERE kickoff_utc >= ? AND kickoff_utc <= ?
        ORDER BY kickoff_utc
        """,
        (start_utc, end_utc),
    ).fetchall()


def kickoffs_for_fixtures(
    conn: sqlite3.Connection, fixture_ids: list[int]
) -> dict[int, str]:
    """Bulk fetch kickoff_utc keyed by fixture id（复盘前瞻资格用，票 36）。"""
    if not fixture_ids:
        return {}
    placeholders = ", ".join("?" for _ in fixture_ids)
    rows = conn.execute(
        f"SELECT id, kickoff_utc FROM fixtures WHERE id IN ({placeholders})",  # noqa: S608
        fixture_ids,
    ).fetchall()
    return {int(row["id"]): str(row["kickoff_utc"]) for row in rows}


def fixture_id_for_match_code(conn: sqlite3.Connection, code: str) -> int | None:
    """竞彩编号（周日002）→ 最新 fixture_id（无该编号 None；票 09 新浪源映射）。"""
    row = conn.execute(
        """
        SELECT fixture_id FROM match_codes
        WHERE kind = 'jingcai' AND code = ?
        ORDER BY id DESC LIMIT 1
        """,
        (code,),
    ).fetchone()
    return int(row["fixture_id"]) if row else None


def jingcai_business_dates(
    conn: sqlite3.Connection, fixture_ids: Sequence[int]
) -> dict[int, str]:
    """
    批量竞彩编号业务日：fixture → 最晚编号业务日。

    无码场缺席；多码取 MAX，同 fixtures_with_teams 口径——改期重挂以
    末次销售日为准。计税期次归集消费（edge-audit 票 13：竞彩期=票内
    最晚比赛编号日期）。
    """
    ids = sorted(set(fixture_ids))
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT fixture_id, MAX(business_date) AS business_date
        FROM match_codes
        WHERE kind = 'jingcai' AND fixture_id IN ({placeholders})
        GROUP BY fixture_id
        """,  # noqa: S608 — placeholder 拼接为定长 ? 列表
        ids,
    ).fetchall()
    return {int(row["fixture_id"]): str(row["business_date"]) for row in rows}


def fixtures_with_teams(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    全部场次 + 主客队 id/名称 + 联赛（票 77 映射同步的左侧面）。

    ``business_date`` = 最新竞彩业务日（无码场 NULL；多码取 MAX——改期
    重挂以末次销售日为准）。live 映射范围门消费（odds-read-switch 票 01）。
    """
    return conn.execute(
        """
        SELECT f.id AS fixture_id, f.kickoff_utc,
               f.home_team_id, f.away_team_id,
               th.canonical_name AS home_name,
               ta.canonical_name AS away_name,
               c.name AS competition_name, c.tier AS competition_tier,
               (SELECT MAX(mc.business_date) FROM match_codes mc
                WHERE mc.fixture_id = f.id AND mc.kind = 'jingcai'
               ) AS business_date
        FROM fixtures f
        JOIN teams th ON th.id = f.home_team_id
        JOIN teams ta ON ta.id = f.away_team_id
        JOIN competitions c ON c.id = f.competition_id
        ORDER BY f.id
        """
    ).fetchall()


def fixture_id_by_key(
    conn: sqlite3.Connection, home: str, away: str, kickoff_utc: str
) -> int | None:
    """
    运行面自然键（主客 canonical 名 + 开球）→ fixture_id（多解/零解=None）。

    本库 fixtures 行定位，不做跨源匹配——收盘提供方注入缝（只携队名与
    开球）取已确认链 sid 的适配口。
    """
    rows = conn.execute(
        """
        SELECT f.id FROM fixtures f
        JOIN teams ht ON ht.id = f.home_team_id
        JOIN teams ta ON ta.id = f.away_team_id
        WHERE ht.canonical_name = ? AND ta.canonical_name = ? AND f.kickoff_utc = ?
        """,
        (home, away, kickoff_utc),
    ).fetchall()
    return int(rows[0][0]) if len(rows) == 1 else None


def fixture_team_info(conn: sqlite3.Connection, fixture_id: int) -> sqlite3.Row | None:
    """Fixture → 主客队 id/名称与联赛标识（票 09 情报采集桥接用）。"""
    return conn.execute(
        """
        SELECT f.id AS fixture_id, f.kickoff_utc,
               f.home_team_id, f.away_team_id,
               th.canonical_name AS home_name,
               ta.canonical_name AS away_name,
               c.name AS competition_name, c.tier AS competition_tier,
               c.odds_api_sport_key AS sport_key
        FROM fixtures f
        JOIN teams th ON th.id = f.home_team_id
        JOIN teams ta ON ta.id = f.away_team_id
        JOIN competitions c ON c.id = f.competition_id
        WHERE f.id = ?
        """,
        (fixture_id,),
    ).fetchone()


def sale_stop_probe_candidates(
    conn: sqlite3.Connection,
    now_utc: str,
    horizon_utc: str,
    *,
    linked_fixture_ids: Collection[int],
) -> list[sqlite3.Row]:
    """
    停售探测候选（票 47 双锚；feed-cutover 票 01 广义已链）。

    未来开球、最新销售态非 stopped、已链判定完全交给调用方注入的 id 集
    （mapping.joined_fixture_ids 单一出处——odds_api 链 ∪ 源T 链，勿内联
    复写谓词）；未链场不进候选（防误判停售）。粗筛交给 SQL（kickoff ∈ (now,
    horizon]），已链判定在 Python 侧（窗口面小，免动态 IN 拼接）；
    「临场 3h 内 或 北京 ≥19 点的次日内场次」细分在调用方（探测两
    形态：晚间场临场停售 / 凌晨场前夜墙钟停售）。返回行带
    latest_state 供调用方过滤。
    """
    linked = {int(fid) for fid in linked_fixture_ids}
    out: list[sqlite3.Row] = []
    for row in conn.execute(
        """
        SELECT f.id, f.kickoff_utc, f.odds_api_event_id, f.odds_api_sport_key,
               COALESCE(
                   (SELECT ss.sale_state FROM sale_statuses ss
                    WHERE ss.fixture_id = f.id
                    ORDER BY ss.observed_at DESC, ss.id DESC LIMIT 1),
                   'unknown') AS latest_state
        FROM fixtures f
        WHERE f.kickoff_utc > ? AND f.kickoff_utc <= ?
        ORDER BY f.kickoff_utc
        """,
        (now_utc, horizon_utc),
    ).fetchall():
        if int(row["id"]) in linked:
            out.append(row)
    return out


def jingcai_fixture_teams_by_jc_id(
    conn: sqlite3.Connection,
) -> dict[str, tuple[str, str]]:
    """Return run-face Jingcai `{source_match_id: (home_name, away_name)}`."""
    if not (
        table_exists(conn, "match_codes")
        and table_exists(conn, "fixtures")
        and table_exists(conn, "teams")
    ):
        return {}
    rows = conn.execute(
        """
        SELECT m.source_match_id,
               th.canonical_name AS home_name,
               ta.canonical_name AS away_name
        FROM match_codes m
        JOIN fixtures f ON f.id = m.fixture_id
        JOIN teams th ON th.id = f.home_team_id
        JOIN teams ta ON ta.id = f.away_team_id
        WHERE m.kind = 'jingcai' AND m.source_match_id IS NOT NULL
        ORDER BY m.id
        """
    ).fetchall()
    return {
        str(row["source_match_id"]): (str(row["home_name"]), str(row["away_name"]))
        for row in rows
    }


def _tail_watermark(
    conn: sqlite3.Connection,
    table: str,
    sql: str,
    prefix: str,
    empty: str,
) -> str | None:
    if not table_exists(conn, table):
        return None
    row = conn.execute(sql).fetchone()
    if row is None:
        return f"{prefix}:{empty}"
    return f"{prefix}:" + ":".join(str(col) for col in row)


def sporttery_snapshot_watermark(conn: sqlite3.Connection) -> str:
    """Return a compact watermark string across fixture/quote/result tables."""
    parts: list[str] = []
    for table, sql, prefix, empty in (
        (
            "odds_snapshots",
            "SELECT id, COALESCE(observed_at, ''), COALESCE(captured_at, '') "
            "FROM odds_snapshots ORDER BY id DESC LIMIT 1",
            "os",
            "0::",
        ),
        (
            "sale_statuses",
            "SELECT id, COALESCE(observed_at, ''), COALESCE(sale_state, '') "
            "FROM sale_statuses ORDER BY id DESC LIMIT 1",
            "ss",
            "0::",
        ),
        (
            "quote_observations",
            "SELECT id, COALESCE(observed_at, '') "
            "FROM quote_observations ORDER BY id DESC LIMIT 1",
            "qo",
            "0:",
        ),
    ):
        wm = _tail_watermark(conn, table, sql, prefix, empty)
        if wm is not None:
            parts.append(wm)
    if table_exists(conn, "fixtures"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(kickoff_utc), ''), "
            "COALESCE(MAX(joined_at), ''), "
            "COALESCE(SUM(CASE WHEN odds_api_event_id IS NOT NULL "
            "THEN 1 ELSE 0 END), 0), "
            "COALESCE(SUM(COALESCE(length(odds_api_event_id), 0) + "
            "COALESCE(length(join_method), 0) + "
            "COALESCE(length(propline_event_id), 0)), 0) "
            "FROM fixtures"
        ).fetchone()
        parts.append(f"fx:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}")
    if table_exists(conn, "match_codes"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), "
            "COALESCE(SUM(COALESCE(is_single, 0)), 0) FROM match_codes"
        ).fetchone()
        parts.append(f"mc:{r[0]}:{r[1]}:{r[2]}")
    if table_exists(conn, "draw_results"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(created_at), ''), "
            "COALESCE(MAX(first_seen_at), ''), "
            "COALESCE(SUM(home_goals + away_goals), 0), "
            "COALESCE(SUM(void), 0) FROM draw_results"
        ).fetchone()
        parts.append(f"dr:{r[0]}:{r[1]}:{r[2]}:{r[3]}:{r[4]}:{r[5]}")
    if table_exists(conn, "draw_result_revisions"):
        r = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(recorded_at), '') "
            "FROM draw_result_revisions"
        ).fetchone()
        parts.append(f"drr:{r[0]}:{r[1]}:{r[2]}")
    return "|".join(parts)
