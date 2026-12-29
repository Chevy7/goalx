"""事实域仓储：DrawResult、历史回测底座（hist_matches）与 CostLedger。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from goalx_backend.db import atomic, table_exists, utc_now_iso
from goalx_backend.migrations import HIST_EXTENDED_COLUMNS, HIST_PERBOOK_AH_COLUMNS
from goalx_backend.models import DrawResultInput


def with_kept_halves(
    result: DrawResultInput, previous: sqlite3.Row | None
) -> DrawResultInput:
    """
    更正载荷 null 半场 → 保持库内现值（票 09 人裁决 2026-11-07）。

    web 更正表单无半场字段，null=未触及而非未知（空≠无）；previous=None
    （首写）原样返回，null 仍=真未知。预览与导入共用本语义，防两面分叉。
    """
    if previous is None or (
        result.half_home_goals is not None and result.half_away_goals is not None
    ):
        return result
    return result.model_copy(
        update={
            "half_home_goals": (
                result.half_home_goals
                if result.half_home_goals is not None
                else previous["half_home_goals"]
            ),
            "half_away_goals": (
                result.half_away_goals
                if result.half_away_goals is not None
                else previous["half_away_goals"]
            ),
        }
    )


def upsert_draw_result(conn: sqlite3.Connection, result: DrawResultInput) -> int:
    """
    Import an official draw result (唯一事实源，ADR 0001；修正可覆盖)。

    ``first_seen_at``（本机首见）只在首写落下，更正不改——``created_at`` 会被
    更正改写成更正时刻，标签按时点选「当时已知版本」靠的是首见。

    发布时刻元数据（票 05）：``published_precision`` 未带（None）则保留库内现值；
    ``publish_evidence`` 属于被写入的那个版本——更正时置空（旧版本的证据引用
    不能留给新版本），待 ``draw-results-publish-time --apply`` 重放重取。
    """
    previous = get_draw_result(conn, result.fixture_id)
    kept = with_kept_halves(result, previous)
    replacement = kept.model_dump(exclude={"correction_reason"})
    if previous is not None:
        old = {key: previous[key] for key in replacement}
        if old == replacement:
            return int(previous["id"])
        if not result.correction_reason or not result.correction_reason.strip():
            raise ValueError("更正已有开奖结果必须提供 correction_reason")
        conn.execute(
            """INSERT INTO draw_result_revisions
               (fixture_id, previous, replacement, reason, recorded_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                result.fixture_id,
                json.dumps(dict(previous)),
                json.dumps(replacement),
                result.correction_reason.strip(),
                utc_now_iso(),
            ),
        )
    now = utc_now_iso()
    conn.execute(
        """
            INSERT INTO draw_results
(fixture_id, home_goals, away_goals,
            half_home_goals, half_away_goals,
            void, void_reason, source, published_at,
            created_at, first_seen_at, published_precision)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(fixture_id) DO
            UPDATE SET home_goals=excluded.home_goals,
away_goals=excluded.away_goals,
half_home_goals=excluded.half_home_goals,
half_away_goals=excluded.half_away_goals, void=excluded.void,
void_reason=excluded.void_reason, source=excluded.source,
published_at=excluded.published_at, created_at=excluded.created_at,
published_precision=CASE
    WHEN draw_results.home_goals IS excluded.home_goals
     AND draw_results.away_goals IS excluded.away_goals
     AND draw_results.half_home_goals IS excluded.half_home_goals
     AND draw_results.half_away_goals IS excluded.half_away_goals
     AND draw_results.void IS excluded.void
    THEN coalesce(excluded.published_precision, draw_results.published_precision)
    ELSE excluded.published_precision
END,
publish_evidence=CASE
    WHEN draw_results.home_goals IS excluded.home_goals
     AND draw_results.away_goals IS excluded.away_goals
     AND draw_results.half_home_goals IS excluded.half_home_goals
     AND draw_results.half_away_goals IS excluded.half_away_goals
     AND draw_results.void IS excluded.void
    THEN draw_results.publish_evidence
    ELSE NULL
END
        """,
        (
            kept.fixture_id,
            kept.home_goals,
            kept.away_goals,
            kept.half_home_goals,
            kept.half_away_goals,
            int(kept.void),
            kept.void_reason,
            kept.source,
            kept.published_at,
            now,
            now,
            kept.published_precision,
        ),
    )
    row = conn.execute(
        "SELECT id FROM draw_results WHERE fixture_id = ?", (kept.fixture_id,)
    ).fetchone()
    if row is None:
        raise RuntimeError("draw_result upsert 后未找到行")
    return int(row["id"])


def backfill_publish_time(
    conn: sqlite3.Connection,
    rows: Sequence[tuple[int, int, int, bool, str | None, str, str]],
) -> tuple[int, int]:
    """
    回填发布时刻元数据（票 05；只动元数据列，不写修订）。

    逐行为 (fixture_id, 主/客进球, void, 发布时刻, 精度, 证据 JSON)。只动
    ``published_at``/``published_precision``/``publish_evidence`` 三列——事实列、
    ``created_at``/``first_seen_at`` 与修订表都不碰（核定发布时刻不是对开奖的
    更正）。``WHERE`` 带事实列做乐观核对：提取（读）与回填（写）之间被更正或
    改动的场次不落旧版本的证据，留给下一次重放。返回（尝试行数, 实际更新行数）。
    """
    if not rows:
        return 0, 0
    with atomic(conn):
        cursor = conn.executemany(
            """
            UPDATE draw_results
            SET published_at = ?, published_precision = ?, publish_evidence = ?
            WHERE fixture_id = ? AND home_goals = ? AND away_goals = ? AND void = ?
            """,
            [
                (at, precision, evidence, fixture_id, home, away, int(void))
                for fixture_id, home, away, void, at, precision, evidence in rows
            ],
        )
    return len(rows), max(cursor.rowcount, 0)


def get_draw_result(conn: sqlite3.Connection, fixture_id: int) -> sqlite3.Row | None:
    """Fetch the draw result for one fixture, if imported."""
    return conn.execute(
        "SELECT * FROM draw_results WHERE fixture_id = ?", (fixture_id,)
    ).fetchone()


def draw_result_revisions_history(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """全部开奖结果修正史（按 id；betting/ledger_audit 跨域读取入口）。"""
    return conn.execute("SELECT * FROM draw_result_revisions ORDER BY id").fetchall()


def list_draw_results(
    conn: sqlite3.Connection, *, limit: int | None = None
) -> list[sqlite3.Row]:
    """
    全部已导入的开奖结果（按场次稳定排序）。

    票 04 D11：API 列表端点传 limit 上限（created_at 新→旧，同批以场次
    决胜）；llm/review 等内部调用方缺省全量。
    """
    if limit is None:
        return conn.execute("SELECT * FROM draw_results ORDER BY fixture_id").fetchall()
    return conn.execute(
        "SELECT * FROM draw_results ORDER BY created_at DESC, fixture_id DESC LIMIT ?",
        (limit,),
    ).fetchall()


def draw_results_for_fixtures(
    conn: sqlite3.Connection, fixture_ids: list[int]
) -> dict[int, sqlite3.Row]:
    """Bulk fetch draw results keyed by fixture id."""
    if not fixture_ids:
        return {}
    placeholders = ", ".join("?" for _ in fixture_ids)
    rows = conn.execute(
        f"SELECT * FROM draw_results WHERE fixture_id IN ({placeholders})",  # noqa: S608
        fixture_ids,
    ).fetchall()
    return {int(row["fixture_id"]): row for row in rows}


@dataclass(frozen=True)
class LabelFacts:
    """
    一场经**已确认**链挂到源T sid 的正式赛果事实（运行面侧的标签证据）。

    比分之外带来源、作废、源发布时刻、本机首见与修订数——训练折逐场记标签
    版本用（quant-data-repair 票 01）：光有比分看不出这条标签是哪一版、当时
    本机是否已经拿到。
    """

    fixture_id: int
    home_goals: int
    away_goals: int
    source: str
    void: int
    published_at: str | None
    first_seen_at: str | None
    created_at: str
    revisions: int


# IN 绑定分块（SQLite 变量帽之下留余量）
_SID_CHUNK = 800


def draw_result_facts_for_sids(
    conn: sqlite3.Connection, sids: Sequence[str]
) -> dict[str, LabelFacts]:
    """
    这些源T sid 的正式赛果事实（sid → 事实；取不到的不入）。

    只认运行面**已确认**的链（``status='linked'`` 且有 ``confirmed_at``）——候选、
    待核的链不给标签作证。同一个 sid 被多场已确认链认领（改期双挂等形态）时
    不猜是哪一场：该 sid 不入结果。运行库里没有这两张表（研究库连接、空库）
    =空表，不抛。
    """
    wanted = sorted(set(sids))
    if not wanted:
        return {}
    if not (
        table_exists(conn, "draw_results")
        and table_exists(conn, "source_match_links")
        and table_exists(conn, "draw_result_revisions")
    ):
        return {}
    out: dict[str, LabelFacts] = {}
    claimed: set[str] = set()
    for start in range(0, len(wanted), _SID_CHUNK):
        chunk = wanted[start : start + _SID_CHUNK]
        marks = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT l.source_match_id AS sid, d.fixture_id, d.home_goals, d.away_goals,
                   d.source, d.void, d.published_at, d.first_seen_at, d.created_at,
                   (SELECT count(*) FROM draw_result_revisions r
                    WHERE r.fixture_id = d.fixture_id) AS revisions
            FROM source_match_links l
            JOIN draw_results d ON d.fixture_id = l.fixture_id
            WHERE l.source = 'srct' AND l.status = 'linked'
              AND l.confirmed_at IS NOT NULL
              AND l.source_match_id IN ({marks})
            ORDER BY l.source_match_id, d.fixture_id
            """,  # noqa: S608 marks=定长占位，sid 全参数绑定
            chunk,
        ).fetchall()
        for row in rows:
            sid = str(row["sid"])
            if sid in claimed:
                out.pop(sid, None)  # 多场认领同一 sid：不猜
                continue
            claimed.add(sid)
            out[sid] = LabelFacts(
                fixture_id=int(row["fixture_id"]),
                home_goals=int(row["home_goals"]),
                away_goals=int(row["away_goals"]),
                source=str(row["source"]),
                void=int(row["void"] or 0),
                published_at=(
                    str(row["published_at"]) if row["published_at"] else None
                ),
                first_seen_at=(
                    str(row["first_seen_at"]) if row["first_seen_at"] else None
                ),
                created_at=str(row["created_at"]),
                revisions=int(row["revisions"]),
            )
    return out


def upsert_hist_matches(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> int:
    """
    Upsert football-data.co.uk history rows（幂等重跑；票 21/73+I-02 扩列）.

    扩列清单单一事实源 = migrations.HIST_EXTENDED_COLUMNS（v20 DDL 同源，
    防漂移）+ HIST_PERBOOK_AH_COLUMNS（v64 同源）；老季/旧测试行缺键 → None。
    """
    required = (
        "competition",
        "season",
        "match_date",
        "home_team",
        "away_team",
        "fthg",
        "ftag",
        "ftr",
        "psc_home",
        "psc_draw",
        "psc_away",
        "avgc_home",
        "avgc_draw",
        "avgc_away",
    )
    optional = ("psh_home", "psh_draw", "psh_away")  # v19 早期列（老文件可缺）
    conflict_keys = ("competition", "season", "match_date", "home_team", "away_team")
    columns = (
        required
        + optional
        + tuple(name for name, _ in HIST_EXTENDED_COLUMNS)
        + tuple(name for name, _ in HIST_PERBOOK_AH_COLUMNS)
    )
    marks = ", ".join("?" for _ in columns)
    updates = ", ".join(f"{c}=excluded.{c}" for c in columns if c not in conflict_keys)
    sql = (
        # 列名/占位符来自模块常量，非用户输入
        f"INSERT INTO hist_matches ({', '.join(columns)}) VALUES ({marks}) "  # noqa: S608
        + f"ON CONFLICT({', '.join(conflict_keys)}) DO UPDATE SET {updates}"
    )
    count = 0
    for row in rows:
        params = tuple(row[c] if c in required else row.get(c) for c in columns)
        cur = conn.execute(sql, params)
        if cur.rowcount > 0:
            count += 1
    return count


def latest_hist_date(conn: sqlite3.Connection, competition: str) -> str | None:
    """某联赛历史底座的最新比赛日（训练 as-of 上界的缺省值）。"""
    row = conn.execute(
        "SELECT MAX(match_date) AS d FROM hist_matches WHERE competition = ?",
        (competition,),
    ).fetchone()
    return str(row["d"]) if row and row["d"] is not None else None


def hist_rows_through(
    conn: sqlite3.Connection, competition: str, as_of: str
) -> list[sqlite3.Row]:
    """
    某联赛 as_of（含）之前的全部历史行（防前视：上界由调用方给出）。

    带 competition 列（票 14：训练面卫生过滤按联赛精确匹配排除窗）。
    """
    return conn.execute(
        """
        SELECT competition, match_date, home_team, away_team, fthg, ftag
        FROM hist_matches
        WHERE competition = ? AND match_date <= ?
        ORDER BY match_date
        """,
        (competition, as_of),
    ).fetchall()


def hist_fingerprint(conn: sqlite3.Connection) -> str:
    """
    联赛历史赛果表的输入指纹（"行数:最晚比赛日"）。

    表只增（fdhist 回填），这一对足以发现追加；自算 Elo 的保鲜判据用它——
    热身行变了而完赛语料没变时也得重算。
    """
    row = conn.execute("SELECT count(*), max(match_date) FROM hist_matches").fetchone()
    return f"{row[0]}:{row[1] or ''}"


def hist_result_rows(
    conn: sqlite3.Connection, *, as_of: str | None = None
) -> list[sqlite3.Row]:
    """全部联赛赛果行（票 78 Elo 热身输入；as_of 上界可选）。"""
    base = """
        SELECT competition, match_date, home_team, away_team, fthg, ftag
        FROM hist_matches
    """
    order = " ORDER BY match_date, competition, home_team"
    if as_of is None:
        return conn.execute(base + order).fetchall()
    return conn.execute(base + " WHERE match_date <= ?" + order, (as_of,)).fetchall()


def hist_rows_in_season_window(
    conn: sqlite3.Connection,
    *,
    season_from: str,
    season_to: str,
    competitions: tuple[str, ...],
) -> list[sqlite3.Row]:
    """
    季窗×联赛域的联结读缝行（mining-loop 票 06：六轴 S7 消费）。

    带 id/进球/裁判/psc 收盘——特征联结全列一次取齐；match_date 升序
    （裁判生涯先验单遍累计依赖此序）。包外读口（ADR-0008）。空联赛域
    fail-loud——SQLite 对 ``IN ()`` 合法解析为恒假，静默零行会顶掉好观测。
    """
    if not competitions:
        msg = "hist_rows_in_season_window: 空联赛域（静默零行=读缝静默归零）"
        raise ValueError(msg)
    comps_sql = ", ".join("?" * len(competitions))
    return conn.execute(
        f"""
        SELECT id, season, competition, match_date, home_team, away_team,
               fthg, ftag, referee, psc_home, psc_away
        FROM hist_matches
        WHERE season BETWEEN ? AND ? AND competition IN ({comps_sql})
        ORDER BY match_date, id
        """,  # noqa: S608 — 表/列名常量，占位符=联赛域
        (season_from, season_to, *competitions),
    ).fetchall()


def voided_fixture_ids(conn: sqlite3.Connection) -> set[int]:
    """
    当前 void 的场次集合（票 02 报告侧剔除用）。

    评分行 append-only 不删；报告真值对齐 draw_results 单源（ADR-0001）。
    """
    return {
        int(row["fixture_id"])
        for row in conn.execute(
            "SELECT fixture_id FROM draw_results WHERE void != 0"
        ).fetchall()
    }


def settled_jingcai_fixtures(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    已结算（非无效）的竞彩场次：前瞻评分集合的底盘（票 34）。

    半场比分随行带出（auto-paper 票 02：hafu 评分需要；源T 物化无半场
    → NULL，评分侧按 skip_reason 诚实排除）。business_date 同行带出
    （期次月键与覆盖账同钟面——kickoff 月在月界会与业务日月错位）。
    """
    return conn.execute(
        """
        SELECT f.id AS fixture_id, f.kickoff_utc, c.name AS competition,
               mc.business_date,
               d.home_goals, d.away_goals,
               d.half_home_goals, d.half_away_goals
        FROM fixtures f
        JOIN match_codes mc ON mc.fixture_id = f.id AND mc.kind = 'jingcai'
        JOIN competitions c ON c.id = f.competition_id
        JOIN draw_results d ON d.fixture_id = f.id AND d.void = 0
        ORDER BY f.kickoff_utc
        """
    ).fetchall()


def hist_team_names(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """历史底座的逐联赛队名清单（对齐覆盖率报告用）。"""
    return conn.execute(
        """
        SELECT competition, home_team AS team FROM hist_matches
        UNION
        SELECT competition, away_team AS team FROM hist_matches
        ORDER BY competition, team
        """
    ).fetchall()


def hist_close_odds_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """全量历史行的收盘基准列（PSC/AvgC，基准分期质检用）。"""
    return conn.execute(
        """
        SELECT competition, season, match_date, psc_home, psc_draw, psc_away,
               avgc_home, avgc_draw, avgc_away FROM hist_matches
        ORDER BY season, match_date, competition, home_team
        """
    ).fetchall()


def hist_pool_replay_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """彩池 v2 复验回放列（票 51）：赛果 + PSC/PSH/AvgC 三组三向收盘基准。"""
    return conn.execute(
        """
        SELECT competition, season, match_date, home_team, away_team, ftr,
               psc_home, psc_draw, psc_away,
               psh_home, psh_draw, psh_away,
               avgc_home, avgc_draw, avgc_away
        FROM hist_matches
        ORDER BY season, match_date, competition, home_team
        """
    ).fetchall()


def hist_match_stats(
    conn: sqlite3.Connection, season: str | None = None
) -> dict[str, int]:
    """Row counts and Pinnacle-close coverage for the backtest base."""
    if season:
        sql = """
            SELECT COUNT(*) AS total,
            SUM(CASE WHEN psc_home IS NOT NULL AND psc_draw IS NOT NULL
                AND psc_away IS NOT NULL THEN 1 ELSE 0 END) AS psc_ok,
            SUM(CASE WHEN avgc_home IS NOT NULL AND avgc_draw IS NOT NULL
                AND avgc_away IS NOT NULL THEN 1 ELSE 0 END) AS avgc_ok
            FROM hist_matches WHERE season = ?
        """
        params: tuple[str, ...] = (season,)
    else:
        sql = """
            SELECT COUNT(*) AS total,
            SUM(CASE WHEN psc_home IS NOT NULL AND psc_draw IS NOT NULL
                AND psc_away IS NOT NULL THEN 1 ELSE 0 END) AS psc_ok,
            SUM(CASE WHEN avgc_home IS NOT NULL AND avgc_draw IS NOT NULL
                AND avgc_away IS NOT NULL THEN 1 ELSE 0 END) AS avgc_ok
            FROM hist_matches
        """
        params = ()
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise RuntimeError("hist_match_stats 查询失败")
    return {
        "total": int(row["total"]),
        "psc_present": int(row["psc_ok"] or 0),
        "avgc_present": int(row["avgc_ok"] or 0),
    }


def record_cost(
    conn: sqlite3.Connection,
    category: str,
    *,
    units: float = 1.0,
    amount_cny: float = 0.0,
    note: str | None = None,
    meta: dict[str, object] | None = None,
    occurred_at: str | None = None,
) -> int:
    """Append a CostLedger entry (数据订阅/LLM 调用/API credit)。"""
    cur = conn.execute(
        """
            INSERT INTO cost_ledger
(occurred_at, category, units, amount_cny, note,
            meta)
VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            occurred_at or utc_now_iso(),
            category,
            units,
            amount_cny,
            note,
            json.dumps(meta, ensure_ascii=False) if meta else None,
        ),
    )
    if not cur.lastrowid:
        raise RuntimeError("cost_ledger INSERT 未产生 rowid")
    return int(cur.lastrowid)


def credit_usage(conn: sqlite3.Connection, since_utc: str) -> float:
    """Sum recorded odds_api credit usage since a timestamp."""
    row = conn.execute(
        """
            SELECT COALESCE(SUM(units), 0) AS used FROM cost_ledger
WHERE category =
            'odds_api_credit' AND occurred_at >= ?
        """,
        (since_utc,),
    ).fetchone()
    if row is None:
        raise RuntimeError("credit_usage 查询失败")
    return float(row["used"])


def category_note_count(
    conn: sqlite3.Connection, category: str, note: str, since_utc: str
) -> int:
    """某类别某 note 自时点起的行数（M3 控制事件去重入口）。"""
    row = conn.execute(
        """
            SELECT COUNT(*) AS n FROM cost_ledger
            WHERE category = ? AND note = ? AND occurred_at >= ?
        """,
        (category, note, since_utc),
    ).fetchone()
    if row is None:
        raise RuntimeError("category_note_count 查询失败")
    return int(row["n"])


def category_spend_cny(
    conn: sqlite3.Connection, category: str, since_utc: str
) -> float:
    """指定类别自某时点起的金额合计（LLM 月预算熔断等跨域读取入口）。"""
    row = conn.execute(
        """
            SELECT COALESCE(SUM(amount_cny), 0) AS s FROM cost_ledger
            WHERE category = ? AND occurred_at >= ?
        """,
        (category, since_utc),
    ).fetchone()
    if row is None:
        raise RuntimeError("category_spend_cny 查询失败")
    return float(row["s"])


def cost_summary(
    conn: sqlite3.Connection, since_utc: str | None = None
) -> list[sqlite3.Row]:
    """已记账成本按类别聚合（金额与 units 分列；票 36 期间成本摘要）。"""
    sql = """
            SELECT category, SUM(units) AS units, SUM(amount_cny) AS amount_cny,
                   COUNT(*) AS entries
            FROM cost_ledger
        """
    params: tuple[str, ...] = ()
    if since_utc is not None:
        sql += " WHERE occurred_at >= ?"
        params = (since_utc,)
    sql += " GROUP BY category ORDER BY category"
    return conn.execute(sql, params).fetchall()


def get_cost_entry(conn: sqlite3.Connection, entry_id: int) -> sqlite3.Row | None:
    """按主键读取单条 CostLedger 记录（支持补录历史日期而不受最近条数截断影响）。"""
    return conn.execute(
        """
        SELECT id, occurred_at, category, units, amount_cny, note
        FROM cost_ledger
        WHERE id = ?
        """,
        (entry_id,),
    ).fetchone()


def list_cost_entries(
    conn: sqlite3.Connection,
    *,
    since_utc: str | None = None,
    limit: int = 50,
) -> list[sqlite3.Row]:
    """按发生时间倒序读取最近成本明细（CostLedger 独立账，WC-07）。"""
    sql = """
        SELECT id, occurred_at, category, units, amount_cny, note
        FROM cost_ledger
    """
    params: list[object] = []
    if since_utc is not None:
        sql += " WHERE occurred_at >= ?"
        params.append(since_utc)
    sql += " ORDER BY occurred_at DESC, id DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


# --- Understat xG 特征读取（票 45；表归 data 域，ingest 写 / 各层读经本模块）---

# fd 历史底座代码 → understat slug（票面覆盖=五大；俄超 rfpl 按需追加）
UNDERSTAT_LEAGUES: dict[str, str] = {
    "E0": "epl",
    "SP1": "la_liga",
    "I1": "serie_a",
    "D1": "bundesliga",
    "F1": "ligue_1",
}
UNDERSTAT_DEFAULT_LEAGUES: tuple[str, ...] = tuple(UNDERSTAT_LEAGUES.values())


def understat_compare_rows(
    conn: sqlite3.Connection, league: str, seasons: tuple[str, ...]
) -> list[sqlite3.Row]:
    """某联赛多季场次行，按开球时刻排序（对比语料读取；season 过滤在内存）。"""
    wanted = set(seasons)
    return [
        row
        for row in conn.execute(
            """
            SELECT match_id, season, datetime_utc, home_team_id, away_team_id,
                   goals_home, goals_away, npxg_home, npxg_away,
                   forecast_w, forecast_d, forecast_l
            FROM understat_matches
            WHERE league = ?
            ORDER BY datetime_utc
            """,
            (league,),
        ).fetchall()
        if str(row["season"]) in wanted
    ]


def hist_season_coverage(
    conn: sqlite3.Connection, competitions: tuple[str, ...]
) -> list[sqlite3.Row]:
    """逐联赛×赛季语料量与收盘赔率缺口（票 46 完整性报表的取数层）。"""
    comp_ph = ", ".join("?" for _ in competitions)
    return conn.execute(
        f"""
        SELECT competition, season, COUNT(*) AS rows,
               SUM(psc_home IS NULL OR psc_draw IS NULL OR psc_away IS NULL)
                   AS psc_missing,
               SUM(avgc_home IS NULL OR avgc_draw IS NULL OR avgc_away IS NULL)
                   AS avgc_missing
        FROM hist_matches
        WHERE competition IN ({comp_ph})
        GROUP BY competition, season
        ORDER BY competition, season
        """,  # noqa: S608
        competitions,
    ).fetchall()


def understat_training_rows(
    conn: sqlite3.Connection, league: str, *, through_iso: str
) -> list[sqlite3.Row]:
    """
    某联赛已完场且 npxG 齐备的 understat 行（票 45 blend 训练取数）。

    through_iso：datetime_utc 严格早于该时刻（防前视，调用方传决策时点）。
    队名键 = 源 title（跨季稳定），供需与 fixture 侧别名解析对齐。
    """
    return conn.execute(
        """
        SELECT datetime_utc, home_team, away_team, npxg_home, npxg_away
        FROM understat_matches
        WHERE league = ? AND is_result = 1
          AND npxg_home IS NOT NULL AND npxg_away IS NOT NULL
          AND julianday(datetime_utc) < julianday(?)
          AND julianday(observed_at) <= julianday(?)
          AND julianday(first_seen_at) <= julianday(?)
        ORDER BY datetime_utc
        """,
        (league, through_iso, through_iso, through_iso),
    ).fetchall()


_UNIFORM_HAD_LETTER: dict[str, str] = {"h": "H", "d": "D", "a": "A"}


@dataclass
class UniformObservation:
    """一条官方赛果观测（解析后的形状；信任边界单一判定谓词）。"""

    match_id: int
    match_num_str: str
    match_date: str
    league_id: int | None
    league_name: str
    result_status: str
    pool_status: str
    full_raw: str
    half_raw: str
    home_goals: int | None
    away_goals: int | None
    half_home_goals: int | None
    half_away_goals: int | None
    win_flag: str
    odds_h: str
    odds_d: str
    odds_a: str
    goal_line: str
    betting_single: int | None
    fixture_id: int | None = None
    business_date: str | None = None

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> UniformObservation:
        """库内观测行 → 观测对象（对账复用拒因/终态判定，逻辑单源）。"""
        return cls(
            match_id=int(row["match_id"]),
            match_num_str=str(row["match_num_str"]),
            match_date=str(row["match_date"]),
            league_id=int(row["league_id"]) if row["league_id"] is not None else None,
            league_name=str(row["league_name"] or ""),
            result_status=str(row["result_status"]),
            pool_status=str(row["pool_status"] or ""),
            full_raw=str(row["full_score_raw"] or ""),
            half_raw=str(row["half_score_raw"] or ""),
            home_goals=(
                int(row["home_goals"]) if row["home_goals"] is not None else None
            ),
            away_goals=(
                int(row["away_goals"]) if row["away_goals"] is not None else None
            ),
            half_home_goals=(
                int(row["half_home_goals"])
                if row["half_home_goals"] is not None
                else None
            ),
            half_away_goals=(
                int(row["half_away_goals"])
                if row["half_away_goals"] is not None
                else None
            ),
            win_flag=str(row["win_flag"] or ""),
            odds_h=str(row["odds_h"] or ""),
            odds_d=str(row["odds_d"] or ""),
            odds_a=str(row["odds_a"] or ""),
            goal_line=str(row["goal_line"] or ""),
            betting_single=(
                int(row["betting_single"])
                if row["betting_single"] is not None
                else None
            ),
            fixture_id=(
                int(row["fixture_id"]) if row["fixture_id"] is not None else None
            ),
            business_date=str(row["business_date"]) if row["business_date"] else None,
        )

    @property
    def void(self) -> bool:
        """官方取消/无效场次（投注退款口径 → DrawResult.void 同义）。"""
        return self.pool_status == "Refund" or self.result_status == "0"

    @property
    def void_reason(self) -> str | None:
        """官方 void 判定的人读理由（进对账清单 detail）。"""
        if self.pool_status == "Refund":
            return "官方无效场次(Refund)"
        if self.result_status == "0":
            return "官方取消"
        return None

    @property
    def final(self) -> bool:
        """完场且全场比分为数字（可作对账参照）。"""
        return self.result_status == "2" and self.home_goals is not None

    @property
    def reject_reason(self) -> str | None:
        """fail-closed 拒因（有拒因的行不进对账，直接待人工）。"""
        if self.result_status not in {"0", "1", "2"}:
            return f"unknown_result_status:{self.result_status}"
        if self.final and self.win_flag in _UNIFORM_HAD_LETTER.values():
            home, away = self.home_goals or 0, self.away_goals or 0
            expected = _UNIFORM_HAD_LETTER[
                "h" if home > away else "a" if home < away else "d"
            ]
            if expected != self.win_flag:
                return "win_flag_inconsistent"
        if self.result_status == "2" and not self.void and self.home_goals is None:
            return f"unparseable_score:{self.full_raw}"
        return None


def uniform_final_scores(conn: sqlite3.Connection) -> dict[int, tuple[int, int]]:
    """
    官方 uniform 完场比分映射（match_id → 主客，信任边界单源解析）。

    隔离行（winFlag 不自洽）、后续或同场 Refund/取消 void 行以及重复观测
    比分冲突一律 fail-closed 整场剔除。
    """
    if not table_exists(conn, "uniform_result_observations"):
        return {}
    rows = conn.execute(
        "SELECT * FROM uniform_result_observations ORDER BY id"
    ).fetchall()
    seen: dict[int, tuple[int, int]] = {}
    excluded: set[int] = set()
    for row in rows:
        obs = UniformObservation.from_row(row)
        mid = obs.match_id
        if obs.void or obs.reject_reason is not None:
            excluded.add(mid)
            continue
        if not obs.final or obs.home_goals is None or obs.away_goals is None:
            continue
        score = (obs.home_goals, obs.away_goals)
        if mid in seen and seen[mid] != score:
            excluded.add(mid)
        seen[mid] = score
    return {mid: score for mid, score in seen.items() if mid not in excluded}


def uniform_score_strings_by_jc_id(conn: sqlite3.Connection) -> dict[str, str]:
    """Return validated non-void uniform Jingcai-frame `{match_id: 'H:A'}` scores."""
    return {
        str(mid): f"{hg}:{ag}" for mid, (hg, ag) in uniform_final_scores(conn).items()
    }


def draw_result_scores_by_jc_id(conn: sqlite3.Connection) -> dict[str, str]:
    """Return official non-void `draw_results` scores keyed by Jingcai match ID."""
    if not (table_exists(conn, "match_codes") and table_exists(conn, "draw_results")):
        return {}
    rows = conn.execute(
        """
        SELECT m.source_match_id, d.home_goals, d.away_goals
        FROM match_codes m
        JOIN draw_results d ON d.fixture_id = m.fixture_id
        WHERE m.kind = 'jingcai'
          AND m.source_match_id IS NOT NULL
          AND d.void = 0
        """
    ).fetchall()
    return {
        str(
            row["source_match_id"]
        ): f"{int(row['home_goals'])}:{int(row['away_goals'])}"
        for row in rows
    }
