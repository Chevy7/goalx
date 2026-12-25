"""SQLite schema 迁移：v1 建 CONTEXT.md 六域全部实体表并播种参考数据。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast

from goalx_backend.markets import CRS_EXACT_SCORES

MigrationFn = Callable[[sqlite3.Connection], None]

_V1_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS competitions (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        tier TEXT NOT NULL DEFAULT 'tier2'
            CHECK (tier IN ('tier1', 'tier2', 'excluded')),
        odds_api_sport_key TEXT,
        api_football_league_id INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS teams (
        id INTEGER PRIMARY KEY,
        canonical_name TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS team_aliases (
        id INTEGER PRIMARY KEY,
        team_id INTEGER NOT NULL REFERENCES teams(id),
        source TEXT NOT NULL,
        alias TEXT NOT NULL,
        UNIQUE (source, alias)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fixtures (
        id INTEGER PRIMARY KEY,
        competition_id INTEGER NOT NULL REFERENCES competitions(id),
        kickoff_utc TEXT NOT NULL,
        home_team_id INTEGER NOT NULL REFERENCES teams(id),
        away_team_id INTEGER NOT NULL REFERENCES teams(id),
        stage TEXT,
        odds_api_event_id TEXT,
        odds_api_sport_key TEXT,
        join_method TEXT
            CHECK (join_method IN ('time_window', 'manual') OR join_method IS NULL),
        joined_at TEXT,
        UNIQUE (competition_id, kickoff_utc, home_team_id, away_team_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_fixtures_kickoff ON fixtures(kickoff_utc)",
    """
    CREATE TABLE IF NOT EXISTS match_codes (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        kind TEXT NOT NULL CHECK (kind IN ('jingcai', 'pool')),
        business_date TEXT NOT NULL,
        code TEXT NOT NULL,
        source_match_id TEXT,
        is_single INTEGER,
        UNIQUE (kind, business_date, code)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_match_codes_fixture ON match_codes(fixture_id)",
    """
    CREATE TABLE IF NOT EXISTS markets (
        code TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('fixed', 'pool'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS selections (
        id INTEGER PRIMARY KEY,
        market_code TEXT NOT NULL REFERENCES markets(code),
        code TEXT NOT NULL,
        label TEXT NOT NULL,
        UNIQUE (market_code, code)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS odds_snapshots (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        market_code TEXT NOT NULL,
        selection_code TEXT NOT NULL,
        source TEXT NOT NULL,
        purpose TEXT NOT NULL DEFAULT 'live_capture'
            CHECK (purpose IN ('live_capture', 'closing', 'backtest')),
        odds REAL NOT NULL CHECK (odds > 0),
        captured_at TEXT NOT NULL,
        meta TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (fixture_id, market_code, selection_code, source, captured_at, odds),
        FOREIGN KEY (market_code, selection_code)
            REFERENCES selections(market_code, code)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_snapshots_lookup
        ON odds_snapshots(fixture_id, market_code, source, captured_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS pool_periods (
        id INTEGER PRIMARY KEY,
        market_code TEXT NOT NULL REFERENCES markets(code),
        period_no TEXT NOT NULL,
        sales_deadline TEXT,
        UNIQUE (market_code, period_no)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pool_states (
        pool_period_id INTEGER PRIMARY KEY REFERENCES pool_periods(id),
        sales_amount REAL,
        rollover_in REAL,
        prize_tiers TEXT,
        published_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS public_shares (
        id INTEGER PRIMARY KEY,
        pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),
        match_seq INTEGER NOT NULL,
        selection_code TEXT NOT NULL,
        share REAL NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('estimated', 'published')),
        source TEXT NOT NULL,
        captured_at TEXT NOT NULL,
        UNIQUE (pool_period_id, match_seq, selection_code, origin, source, captured_at)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS forecasts (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        track TEXT NOT NULL CHECK (track IN ('ml', 'llm', 'fused')),
        model_version TEXT NOT NULL,
        issued_at TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        payload TEXT NOT NULL,
        UNIQUE (fixture_id, content_hash)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS match_intels (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        agent TEXT NOT NULL,
        created_at TEXT NOT NULL,
        payload TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS divergences (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        metric TEXT NOT NULL,
        reference TEXT NOT NULL,
        value REAL NOT NULL,
        computed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ev_assessments (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER REFERENCES fixtures(id),
        pool_period_id INTEGER REFERENCES pool_periods(id),
        market_code TEXT NOT NULL,
        selection_code TEXT NOT NULL,
        ev REAL NOT NULL,
        ci_low REAL,
        ci_high REAL,
        cost_adjusted_ev REAL,
        kelly_fraction REAL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bet_slips (
        id INTEGER PRIMARY KEY,
        mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
        source TEXT NOT NULL DEFAULT 'manual',
        pool_period_id INTEGER REFERENCES pool_periods(id),
        placed_at TEXT,
        note TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bets (
        id INTEGER PRIMARY KEY,
        slip_id INTEGER REFERENCES bet_slips(id),
        mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),
        market_kind TEXT NOT NULL CHECK (market_kind IN ('fixed', 'pool')),
        purchased INTEGER NOT NULL DEFAULT 0,
        stake REAL NOT NULL CHECK (stake >= 0),
        placed_at TEXT,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open'
            CHECK (status IN ('open', 'won', 'lost', 'void', 'partial')),
        payout REAL,
        profit REAL,
        settled_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bet_legs (
        id INTEGER PRIMARY KEY,
        bet_id INTEGER NOT NULL REFERENCES bets(id),
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        market_code TEXT NOT NULL,
        selection_code TEXT NOT NULL,
        locked_odds REAL NOT NULL CHECK (locked_odds > 0),
        snapshot_id INTEGER REFERENCES odds_snapshots(id),
        meta TEXT,
        FOREIGN KEY (market_code, selection_code)
            REFERENCES selections(market_code, code)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pool_picks (
        id INTEGER PRIMARY KEY,
        slip_id INTEGER NOT NULL REFERENCES bet_slips(id),
        match_seq INTEGER NOT NULL,
        fixture_id INTEGER REFERENCES fixtures(id),
        selection_code TEXT NOT NULL,
        UNIQUE (slip_id, match_seq, selection_code)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS combinations (
        id INTEGER PRIMARY KEY,
        slip_id INTEGER NOT NULL REFERENCES bet_slips(id),
        seq INTEGER NOT NULL,
        stake REAL NOT NULL,
        selections TEXT NOT NULL,
        hit INTEGER,
        payout REAL,
        UNIQUE (slip_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cost_ledger (
        id INTEGER PRIMARY KEY,
        occurred_at TEXT NOT NULL,
        category TEXT NOT NULL,
        units REAL NOT NULL DEFAULT 1,
        amount_cny REAL NOT NULL DEFAULT 0,
        note TEXT,
        meta TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS draw_results (
        id INTEGER PRIMARY KEY,
        fixture_id INTEGER NOT NULL UNIQUE REFERENCES fixtures(id),
        home_goals INTEGER NOT NULL CHECK (home_goals >= 0),
        away_goals INTEGER NOT NULL CHECK (away_goals >= 0),
        half_home_goals INTEGER,
        half_away_goals INTEGER,
        void INTEGER NOT NULL DEFAULT 0,
        void_reason TEXT,
        source TEXT NOT NULL,
        published_at TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS settlements (
        id INTEGER PRIMARY KEY,
        bet_id INTEGER UNIQUE REFERENCES bets(id),
        slip_id INTEGER UNIQUE REFERENCES bet_slips(id),
        status TEXT NOT NULL CHECK (status IN ('won', 'lost', 'void', 'partial')),
        stake REAL NOT NULL,
        payout REAL NOT NULL,
        profit REAL NOT NULL,
        detail TEXT NOT NULL,
        computed_at TEXT NOT NULL,
        CHECK ((bet_id IS NULL) <> (slip_id IS NULL))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bankroll_events (
        id INTEGER PRIMARY KEY,
        occurred_at TEXT NOT NULL,
        kind TEXT NOT NULL
            CHECK (kind IN ('deposit', 'withdraw', 'bet_stake', 'bet_payout', 'cost')),
        amount_cny REAL NOT NULL,
        balance_after REAL NOT NULL,
        bet_id INTEGER REFERENCES bets(id),
        slip_id INTEGER REFERENCES bet_slips(id),
        note TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS hist_matches (
        id INTEGER PRIMARY KEY,
        competition TEXT NOT NULL,
        season TEXT NOT NULL,
        match_date TEXT NOT NULL,
        home_team TEXT NOT NULL,
        away_team TEXT NOT NULL,
        fthg INTEGER NOT NULL,
        ftag INTEGER NOT NULL,
        ftr TEXT NOT NULL CHECK (ftr IN ('H', 'D', 'A')),
        psc_home REAL,
        psc_draw REAL,
        psc_away REAL,
        avgc_home REAL,
        avgc_draw REAL,
        avgc_away REAL,
        UNIQUE (competition, season, match_date, home_team, away_team)
    )
    """,
)


def _selection_rows() -> list[tuple[str, str, str]]:
    """Build the reference selection seed (market_code, code, label)."""
    rows: list[tuple[str, str, str]] = [
        ("had", "h", "主胜"),
        ("had", "d", "平"),
        ("had", "a", "客胜"),
        ("hhad", "h", "让球主胜"),
        ("hhad", "d", "让球平"),
        ("hhad", "a", "让球客胜"),
    ]
    crs_rows: list[tuple[str, str, str]] = [
        ("crs", f"{home}:{away}", f"比分 {home}:{away}")
        for home, away in CRS_EXACT_SCORES
    ] + [
        ("crs", "h_other", "胜其他"),
        ("crs", "d_other", "平其他"),
        ("crs", "a_other", "负其他"),
    ]
    rows += crs_rows
    ttg_labels = ["0 球", "1 球", "2 球", "3 球", "4 球", "5 球", "6 球", "7+ 球"]
    rows += [("ttg", str(n), label) for n, label in enumerate(ttg_labels)]
    hafu_rows = [
        ("hafu", code, label)
        for code, label in {
            "hh": "胜胜",
            "hd": "胜平",
            "ha": "胜负",
            "dh": "平胜",
            "dd": "平平",
            "da": "平负",
            "ah": "负胜",
            "ad": "负平",
            "aa": "负负",
        }.items()
    ]
    rows += hafu_rows
    for market in ("ttt14", "pick9"):
        rows += [
            (market, "3", "胜"),
            (market, "1", "平"),
            (market, "0", "负"),
        ]
    rows += [("goals4", code, label) for _, code, label in crs_rows]
    rows += [("htft6", code, label) for _, code, label in hafu_rows]
    return rows


def _apply_v1(conn: sqlite3.Connection) -> None:
    """Create the v1 domain schema and seed reference data."""
    for statement in _V1_STATEMENTS:
        conn.execute(statement)
    conn.executemany(
        "INSERT OR IGNORE INTO markets (code, name, kind) VALUES (?, ?, ?)",
        [
            ("had", "胜平负", "fixed"),
            ("hhad", "让球胜平负", "fixed"),
            ("crs", "比分", "fixed"),
            ("ttg", "总进球", "fixed"),
            ("hafu", "半全场", "fixed"),
            ("ttt14", "胜负彩十四场", "pool"),
            ("pick9", "任选九", "pool"),
            ("goals4", "四场进球", "pool"),
            ("htft6", "六场半全场", "pool"),
        ],
    )
    conn.executemany(
        "INSERT OR IGNORE INTO selections (market_code, code, label) VALUES (?, ?, ?)",
        _selection_rows(),
    )


_APPEND_ONLY_TABLES = ("odds_snapshots", "forecasts")


def _apply_v2(conn: sqlite3.Connection) -> None:
    """v2：append-only 触发器（ADR 0001）——禁止修改/删除时点快照。"""
    for table in _APPEND_ONLY_TABLES:
        for action in ("UPDATE", "DELETE"):
            sql = (
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} "
                f"BEFORE {action} ON {table} "
                f"BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END"
            )
            conn.execute(sql)


_V3_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS backtest_runs (
        id INTEGER PRIMARY KEY,
        label TEXT NOT NULL,
        params TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'running'
            CHECK (status IN ('running', 'done', 'failed')),
        created_at TEXT NOT NULL,
        finished_at TEXT,
        summary TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_predictions (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
        hist_match_id INTEGER NOT NULL REFERENCES hist_matches(id),
        competition TEXT NOT NULL,
        season TEXT NOT NULL,
        match_date TEXT NOT NULL,
        home_team TEXT NOT NULL,
        away_team TEXT NOT NULL,
        had_probs TEXT NOT NULL,
        fair_probs TEXT NOT NULL,
        fair_source TEXT NOT NULL CHECK (fair_source IN ('psc', 'avgc')),
        model_fingerprint TEXT NOT NULL,
        train_window_end TEXT NOT NULL,
        UNIQUE (run_id, hist_match_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS backtest_bets (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
        kind TEXT NOT NULL CHECK (kind IN ('single', 'parlay2')),
        competition TEXT NOT NULL,
        placed_week TEXT NOT NULL,
        stake REAL NOT NULL,
        legs TEXT NOT NULL,
        ev REAL NOT NULL,
        kelly REAL,
        status TEXT NOT NULL CHECK (status IN ('won', 'lost', 'void')),
        payout REAL NOT NULL,
        profit REAL NOT NULL,
        detail TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_backtest_bets_run ON backtest_bets(run_id)",
    """
    CREATE TABLE IF NOT EXISTS backtest_metrics (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
        scope TEXT NOT NULL,
        metrics TEXT NOT NULL,
        UNIQUE (run_id, scope)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS haircut_calibrations (
        id INTEGER PRIMARY KEY,
        scope TEXT NOT NULL,
        market_code TEXT NOT NULL,
        source_era TEXT NOT NULL DEFAULT 'odds_api'
            CHECK (source_era IN ('odds_api', 'srct', 'jc_sp')),
        haircut REAL NOT NULL,
        n_samples INTEGER NOT NULL,
        quartiles TEXT NOT NULL,
        source TEXT NOT NULL CHECK (source IN ('calibrated', 'default')),
        computed_at TEXT NOT NULL,
        UNIQUE (scope, market_code, source_era)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS clv_records (
        id INTEGER PRIMARY KEY,
        bet_id INTEGER NOT NULL REFERENCES bets(id),
        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
        market_code TEXT NOT NULL,
        selection_code TEXT NOT NULL,
        taken_odds REAL NOT NULL,
        close_prob REAL NOT NULL,
        clv_prob REAL NOT NULL,
        close_source TEXT NOT NULL
            CHECK (close_source IN ('odds_api_closing', 'fd_psc')),
        minutes_to_kickoff REAL,
        computed_at TEXT NOT NULL,
        UNIQUE (bet_id, fixture_id)
    )
    """,
)


def _apply_v3(conn: sqlite3.Connection) -> None:
    """v3：M2 回测/指标/haircut 校准/CLV 表（票 28-32）。"""
    for statement in _V3_STATEMENTS:
        conn.execute(statement)


def _apply_v4(conn: sqlite3.Connection) -> None:
    """Append-only correction evidence; existing results and ledger stay unchanged."""
    conn.execute("""
        CREATE TABLE draw_result_revisions (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            previous TEXT NOT NULL,
            replacement TEXT NOT NULL,
            reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),
            recorded_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE settlement_revisions (
            id INTEGER PRIMARY KEY,
            settlement_id INTEGER NOT NULL REFERENCES settlements(id),
            previous TEXT,
            replacement TEXT NOT NULL,
            reason TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )
    """)
    for table in ("draw_result_revisions", "settlement_revisions"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, 'revision history is append-only'); END
            """)


def _apply_v5(conn: sqlite3.Connection) -> None:
    """
    v5（票 35）：报价观测证据层——时间语义、原始证据与销售状态。

    - quote_observations：一次 HTTP 观测的脱敏原始证据（哈希/文件引用、
      解析版本、observed_at 本机收到时间、可空的源更新/历史快照时间）。
    - odds_snapshots 增列 observed_at/source_updated_at/observation_id；
      旧行保持 NULL（时间语义按源解释，未知不倒填）。
    - sale_statuses：国内销售状态与 had 单固资格（append-only 时序）。
    """
    conn.execute(
        """
        CREATE TABLE quote_observations (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            purpose TEXT NOT NULL DEFAULT 'live'
                CHECK (purpose IN ('live', 'historical')),
            observed_at TEXT NOT NULL,
            source_updated_at TEXT,
            snapshot_at TEXT,
            endpoint TEXT,
            parse_version TEXT NOT NULL,
            raw_sha256 TEXT NOT NULL,
            raw_ref TEXT,
            summary TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_observations_source_time
            ON quote_observations(source, observed_at)
        """
    )
    conn.execute("ALTER TABLE odds_snapshots ADD COLUMN observed_at TEXT")
    conn.execute("ALTER TABLE odds_snapshots ADD COLUMN source_updated_at TEXT")
    conn.execute(
        """
        ALTER TABLE odds_snapshots ADD COLUMN observation_id INTEGER
            REFERENCES quote_observations(id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_snapshots_observation
            ON odds_snapshots(observation_id)
        """
    )
    conn.execute(
        """
        CREATE TABLE sale_statuses (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            market_code TEXT,
            sale_state TEXT NOT NULL
                CHECK (sale_state IN ('on_sale', 'stopped', 'unknown')),
            single_eligible INTEGER,
            observed_at TEXT NOT NULL,
            source_updated_at TEXT,
            observation_id INTEGER REFERENCES quote_observations(id),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_sale_statuses_lookup
            ON sale_statuses(fixture_id, market_code, observed_at)
        """
    )
    for table in ("quote_observations", "sale_statuses"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END
            """)
    conn.execute(
        """
        ALTER TABLE haircut_calibrations ADD COLUMN n_fixtures INTEGER
            NOT NULL DEFAULT 0
        """
    )
    conn.execute(
        """
        ALTER TABLE haircut_calibrations ADD COLUMN method_version TEXT
            NOT NULL DEFAULT 'shin_mean_v0'
        """
    )


def _apply_v6(conn: sqlite3.Connection) -> None:
    """
    v6（票 36）：建议与实际执行条款分离——结算用实际条款，原建议不覆盖。

    - bets.strategy_version：建注时声明的策略/方法版本（paper 锁定语义）。
    - bets.actual_stake / bet_legs.actual_odds：真实回录的实际金额/赔率；
      NULL 表示按建议条款（paper 锁定即建议条款）。
    """
    conn.execute("ALTER TABLE bets ADD COLUMN strategy_version TEXT")
    conn.execute("ALTER TABLE bets ADD COLUMN actual_stake REAL")
    conn.execute("ALTER TABLE bet_legs ADD COLUMN actual_odds REAL")


def _apply_v7(conn: sqlite3.Connection) -> None:
    """
    v7（票 40）：CLV 基准分层——clv_records 增 close_basis 标注。

    新行写 'pinnacle' | 'betfair_ex' | 'consensus'（分层取锚级别，见
    evaluation/clv.py）；存量行保持 NULL，报表层解释为 'legacy'（分层前
    共识口径，历史行不重算——新旧口径窗口期并行呈现）。
    """
    conn.execute("ALTER TABLE clv_records ADD COLUMN close_basis TEXT")


def _apply_v8(conn: sqlite3.Connection) -> None:
    """
    v8（票 41）：注级 EV 概率快照——建注锁定时刻双口径概率与 EV。

    bets.snap_prob_consensus / snap_ev_consensus：欧共识口径（多 book 完整
    三向共识 Shin）；snap_prob_model / snap_ev_model：模型口径（锁定时点
    已发出的最新赛前 Forecast 的 DC 概率）。任一口径不可得存 NULL；
    存量注与 v1 可映射口径之外的腿（非 had）无快照（NULL）。
    """
    conn.execute("ALTER TABLE bets ADD COLUMN snap_prob_consensus REAL")
    conn.execute("ALTER TABLE bets ADD COLUMN snap_prob_model REAL")
    conn.execute("ALTER TABLE bets ADD COLUMN snap_ev_consensus REAL")
    conn.execute("ALTER TABLE bets ADD COLUMN snap_ev_model REAL")


def _apply_v9(conn: sqlite3.Connection) -> None:
    """
    v9（票 42）：赛果自动同步元信息——draw_sync_runs。

    一次同步一行（append-only）：来源/时点（observed_at=收到页面响应的
    本机时间）/业务日集合/页面与场次计数/待人工清单（JSON：无效场次、对不上、
    与库内不一致等 fail-closed 场次）。最新行即"上次同步"状态；同步结果
    本体仍在 draw_results（source 用 caiguo.SOURCE 常量标记）。
    """
    conn.execute(
        """
        CREATE TABLE draw_sync_runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            business_dates TEXT NOT NULL,
            pages INTEGER NOT NULL,
            fetched INTEGER NOT NULL,
            imported INTEGER NOT NULL,
            unchanged INTEGER NOT NULL,
            unmatched INTEGER NOT NULL,
            pending_manual TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_draw_sync_runs_time
            ON draw_sync_runs(observed_at)
        """
    )
    conn.execute(
        """
        CREATE TRIGGER draw_sync_runs_no_update
            BEFORE UPDATE ON draw_sync_runs
            BEGIN SELECT RAISE(ABORT, 'draw_sync_runs is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER draw_sync_runs_no_delete
            BEFORE DELETE ON draw_sync_runs
            BEGIN SELECT RAISE(ABORT, 'draw_sync_runs is append-only'); END
        """
    )


def _apply_v10(conn: sqlite3.Connection) -> None:
    """
    v10（票 43）：传统足彩彩池数据——pool_matches + pool_sync_runs。

    - pool_matches：一个期次一行的 14 场对阵（场序/联赛/开赛时间/主客队/
      期次页三向"99 家平均欧指"/源内部场次 id），随同步刷新当前态；
      历史欧赔时序不在本表（欧赔时序归 odds_snapshots 域）。
    - pool_sync_runs：一次同步一行（append-only）：来源/时点/期次集合/
      计数/分布缺失场次。最新行即"上次同步"状态。
      v9 留给并行的 feat/draw-sync 分支（draw_sync_runs）——两分支独立
      建表互不依赖，先后合并皆可（迁移按号跳过已应用版本，空洞无害）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_matches (
            id INTEGER PRIMARY KEY,
            pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),
            match_seq INTEGER NOT NULL,
            source_match_id TEXT,
            league TEXT,
            kickoff_utc TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            euro_odds_h REAL,
            euro_odds_d REAL,
            euro_odds_a REAL,
            UNIQUE (pool_period_id, match_seq)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pool_matches ON pool_matches(pool_period_id)"
    )
    # 份额快照附票数等量级参考（v1 建表无此列，源B number 口径实证可得）
    conn.execute("ALTER TABLE public_shares ADD COLUMN meta TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_sync_runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            period_nos TEXT NOT NULL,
            pages INTEGER NOT NULL,
            matches INTEGER NOT NULL,
            share_rows INTEGER NOT NULL,
            missing_shares INTEGER NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_pool_sync_runs_time
            ON pool_sync_runs(observed_at)
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER pool_sync_runs_no_{operation.lower()}
            BEFORE {operation} ON pool_sync_runs
            BEGIN SELECT RAISE(ABORT, 'pool_sync_runs is append-only'); END
        """)


def _apply_v11(conn: sqlite3.Connection) -> None:
    """
    v11（票 09）：LLM 线情报存证——intel_observations；废弃 match_intels。

    - intel_observations：情报证据层工件（append-only + 哈希）：一场一条
      采集记录，携带来源/采集时点/采集器/原始素材 JSON 与其 sha256。
      唯一键 (fixture_id, collector, raw_hash) 天然幂等——重复采集同内容
      零新行。SQL 归 llm 域（ADR-0008，OWNERS 登记）。
    - match_intels：v1 空脚手架（无来源/哈希列，无业务代码引用）——
      票 03 废弃定案，DROP。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS intel_observations (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            kind TEXT NOT NULL,
            text TEXT NOT NULL,
            source TEXT NOT NULL,
            collected_at TEXT NOT NULL,
            collector TEXT NOT NULL,
            raw_payload TEXT NOT NULL,
            raw_hash TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (fixture_id, collector, raw_hash)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_intel_fixture ON intel_observations(fixture_id)"
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER intel_observations_no_{operation.lower()}
            BEFORE {operation} ON intel_observations
            BEGIN SELECT RAISE(ABORT, 'intel_observations is append-only'); END
        """)
    conn.execute("DROP TABLE IF EXISTS match_intels")


def _apply_v12(conn: sqlite3.Connection) -> None:
    """
    v12（票 11）：复核队列 review_items（llm 域）。

    赛前（gate JS>0.06 Tier1）与赛后（结算一对一错，票 13）双路入队；
    结论三分类（情报关键贡献/无关/误导）只进评测集，不改预测工件
    （票 05 冻结）。UNIQUE(fixture_id, route) 幂等入队。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS review_items (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            route TEXT NOT NULL CHECK (route IN ('pre_match', 'post_settle')),
            js_value REAL,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),
            verdict TEXT
                CHECK (verdict IN ('key_contribution', 'irrelevant', 'misleading')
                       OR verdict IS NULL),
            note TEXT,
            created_at TEXT NOT NULL,
            decided_at TEXT,
            UNIQUE (fixture_id, route)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_review_open ON review_items(status, route)"
    )


def _apply_v13(conn: sqlite3.Connection) -> None:
    """
    v13（票 13）：盲评记录 blind_reviews（llm 域）。

    双周匿名二选一（ML 摘要 vs 证据卡）结果落评测集——参考列，
    不作任何档证明支柱（票 05 冻结）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS blind_reviews (
            id INTEGER PRIMARY KEY,
            cycle TEXT NOT NULL,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            choice TEXT NOT NULL CHECK (choice IN ('ml', 'llm')),
            note TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (cycle, fixture_id)
        )
        """
    )


def _apply_v14(conn: sqlite3.Connection) -> None:
    """
    v14（票 44）：官方赛果事实源观测 + 对账 + 覆盖维表（data 域，ADR-0008）。

    - uniform_result_observations：源A uniform 族赛果观测（append-only +
      UNIQUE(match_id, observed_at) 幂等）。观测是事实导入的依据与证据；
      同 match 多次观测自然留痕（poolStatus 空 → Payout 的状态迁移）。
      2026-09-20 用户裁决直接切换：官方终态观测经 ingest/uniform 落
      draw_results 事实（源D 降审计源）。
    - draw_reconciliation_runs：每次对账一行（append-only）：参照源
      （sporttery.cn / openfootball）vs draw_results 的一致率与待人工清单。
    - source_coverage（定则 4）：每源每覆盖日"看到了什么"的现态维表
      （UPSERT，非证据表——证据在观测/run 表）。coverage_date 语义随源
      而定（uniform=matchDate、源D=业务日、openfootball=赛季键）；
      absent 断言仅当 coverage_status='covered' 且采集成功——空≠无
      （fetched_empty=采集成功无场次；fetch_failed=暂时失败可重试；
      not_covered=源声明无此覆盖，如 openfootball 无 2026-27 文件）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS uniform_result_observations (
            id INTEGER PRIMARY KEY,
            match_id INTEGER NOT NULL,
            match_num_str TEXT NOT NULL,
            match_date TEXT NOT NULL,
            business_date TEXT,
            fixture_id INTEGER REFERENCES fixtures(id),
            league_id INTEGER,
            league_name TEXT,
            result_status TEXT NOT NULL,
            pool_status TEXT,
            full_score_raw TEXT,
            half_score_raw TEXT,
            home_goals INTEGER,
            away_goals INTEGER,
            half_home_goals INTEGER,
            half_away_goals INTEGER,
            win_flag TEXT,
            odds_h TEXT,
            odds_d TEXT,
            odds_a TEXT,
            goal_line TEXT,
            betting_single INTEGER,
            void_flag INTEGER NOT NULL DEFAULT 0,
            void_reason TEXT,
            observed_at TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (match_id, observed_at)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_uniform_obs_fixture
            ON uniform_result_observations(fixture_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_uniform_obs_match_date
            ON uniform_result_observations(match_date)
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER uniform_result_observations_no_{operation.lower()}
            BEFORE {operation} ON uniform_result_observations
            BEGIN SELECT RAISE(ABORT, 'uniform_result_observations is append-only'); END
        """)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS draw_reconciliation_runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            business_dates TEXT NOT NULL,
            compared INTEGER NOT NULL DEFAULT 0,
            consistent INTEGER NOT NULL DEFAULT 0,
            score_mismatch INTEGER NOT NULL DEFAULT 0,
            void_mismatch INTEGER NOT NULL DEFAULT 0,
            missing_result INTEGER NOT NULL DEFAULT 0,
            unmatched INTEGER NOT NULL DEFAULT 0,
            pending_manual TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER draw_reconciliation_runs_no_{operation.lower()}
            BEFORE {operation} ON draw_reconciliation_runs
            BEGIN SELECT RAISE(ABORT, 'draw_reconciliation_runs is append-only'); END
        """)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_coverage (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            coverage_date TEXT NOT NULL,
            league_key TEXT NOT NULL DEFAULT '',
            league_name TEXT,
            match_count INTEGER NOT NULL DEFAULT 0,
            coverage_status TEXT NOT NULL
                CHECK (
                    coverage_status IN
                        ('covered', 'fetched_empty', 'fetch_failed', 'not_covered')
                ),
            observed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (source, coverage_date, league_key)
        )
        """
    )


def _apply_v15(conn: sqlite3.Connection) -> None:
    """
    v15（票 45）：Understat xG 特征层（data 域，SQL 归 data/ingest/understat.py）。

    - understat_matches：一个 understat 场次一行的特征现态表（按源 match_id
      UPSERT，非证据表——证据在 sync run 行与 coverage）。三时间口径（定则 2）：
      event_time=datetime_utc（开球）、published_at=源不提供（无列，不伪造）、
      observed_at=本机收到该状态的时间（first_seen_at 保留首次观测）。
      防前视红线（定则 2）：prior_* 列为本季**开球日严格早于本场**的已完场
      累计 npxG/npxGA——getLeagueData 赛后滚动更新，同日场次互不可见
      （同日错峰早场的最终 npxG 不得泄入晚场，保守按日截断）。
      fixture_id 为竞彩场次确定性 join（开球日 ±1 + 双方队名解析唯一命中才落，
      否则 NULL，禁模糊合并）。
    - understat_sync_runs：一次同步一行（append-only）：拉取的联赛×赛季、
      计数与 join 计数。最新行即"上次同步"状态。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS understat_matches (
            id INTEGER PRIMARY KEY,
            match_id TEXT NOT NULL UNIQUE,
            league TEXT NOT NULL,
            season TEXT NOT NULL,
            datetime_utc TEXT NOT NULL,
            home_team_id TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team_id TEXT NOT NULL,
            away_team TEXT NOT NULL,
            is_result INTEGER NOT NULL DEFAULT 0,
            goals_home INTEGER,
            goals_away INTEGER,
            xg_home REAL,
            xg_away REAL,
            npxg_home REAL,
            npxg_away REAL,
            prior_npxg_home REAL,
            prior_npxga_home REAL,
            prior_matches_home INTEGER,
            prior_npxg_away REAL,
            prior_npxga_away REAL,
            prior_matches_away INTEGER,
            forecast_w REAL,
            forecast_d REAL,
            forecast_l REAL,
            fixture_id INTEGER REFERENCES fixtures(id),
            first_seen_at TEXT NOT NULL,
            observed_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_understat_matches_lookup
            ON understat_matches(league, season, datetime_utc)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS understat_sync_runs (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            seasons TEXT NOT NULL,
            matches INTEGER NOT NULL,
            results INTEGER NOT NULL,
            joined INTEGER NOT NULL,
            unmatched INTEGER NOT NULL,
            failed INTEGER NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_understat_sync_runs_time
            ON understat_sync_runs(observed_at)
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER understat_sync_runs_no_{operation.lower()}
            BEFORE {operation} ON understat_sync_runs
            BEGIN SELECT RAISE(ABORT, 'understat_sync_runs is append-only'); END
        """)


def _apply_v16(conn: sqlite3.Connection) -> None:
    """
    v16（票 48）：DROP ev_assessments——自建库起无写入方的脚手架表。

    陈盘信号等派生读模型不落表：append-only 原料（odds_snapshots）+
    as-of 纯函数重放即决策存证（五定则：程序计算、重放确定）。
    EVAssessment 实际口径在视图与 betting 包函数（表 03 预留时已注记）。
    """
    conn.execute("DROP TABLE IF EXISTS ev_assessments")


def _apply_v17(conn: sqlite3.Connection) -> None:
    """
    v17（票 50）：fixtures 加 PropLine join 列——第二欧赔源的独立映射。

    PropLine event id 与 The Odds API 不同命名空间，互备/交叉验证要求
    两列各自独立可空（一场竞彩可同时 join 两个源）。
    """
    conn.execute("ALTER TABLE fixtures ADD COLUMN propline_event_id TEXT")
    conn.execute("ALTER TABLE fixtures ADD COLUMN propline_sport_key TEXT")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_fixtures_propline_event
        ON fixtures(propline_event_id)
        """
    )


def _apply_v18(conn: sqlite3.Connection) -> None:
    """
    v18（票 49 采集先行）：源B欧指变化时序——append-only 语料表。

    - srcb_change_rows：一变化行（mid×pid×三向十进制价 + 距开赛分钟 +
      源页 time 标签）。UNIQUE(mid,pid,minutes_before,三向) 幂等——回溯式
      重复拉取吸收旧值、新变化自然追加；无 fixture_id（mid↔fixture 身份
      绑定属消费侧，须数值交叉验证钉死后才落，票 49 后半程）。
    - srcb_change_runs：一次采集一行（append-only），请求/新增/吸收/失败。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS srcb_change_rows (
            id INTEGER PRIMARY KEY,
            mid TEXT NOT NULL,
            pid TEXT NOT NULL,
            odds_h REAL NOT NULL CHECK (odds_h > 1),
            odds_d REAL NOT NULL CHECK (odds_d > 1),
            odds_a REAL NOT NULL CHECK (odds_a > 1),
            minutes_before INTEGER NOT NULL CHECK (minutes_before >= 0),
            time_label TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            UNIQUE (mid, pid, minutes_before, odds_h, odds_d, odds_a)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_srcb_change_rows_lookup
            ON srcb_change_rows(mid, pid, minutes_before)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS srcb_change_runs (
            id INTEGER PRIMARY KEY,
            observed_at TEXT NOT NULL,
            mids TEXT NOT NULL,
            pids TEXT NOT NULL,
            requests INTEGER NOT NULL,
            rows_added INTEGER NOT NULL,
            rows_absorbed INTEGER NOT NULL,
            failed TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER srcb_change_runs_no_{operation.lower()}
            BEFORE {operation} ON srcb_change_runs
            BEGIN SELECT RAISE(ABORT, 'srcb_change_runs is append-only'); END
        """)


def _apply_v19(conn: sqlite3.Connection) -> None:
    """
    v19（票 46 增补裁决补落）：hist_matches 增 Pinnacle 早期价 PSH/PSD/PSA。

    与收盘 PSC 同书同口径，开→收漂移（research/18）与彩池复验"消失速度"
    镜的数据面。追加列不改既有行（重导幂等回填）。
    """
    for column in ("psh_home", "psh_draw", "psh_away"):
        conn.execute(f"ALTER TABLE hist_matches ADD COLUMN {column} REAL")


def _apply_v20(conn: sqlite3.Connection) -> None:
    """
    v20（票 73 扩列）：hist_matches 增大小球/亚盘开收均值 + 比赛统计列。

    research/27 缺口矩阵 P0/P1：fdhist O/U（Avg>2.5 族，线固按 2.5）与 AH
    （多书均值，AHh/AHCh 为均值盘口线）与源T 单书全程轨迹互补；半场/射门/
    角球/牌/裁判为判别层特征与 HT 拆分验证面。追加列不改既有行（重导幂等
    回填，v19 同型）；老季文件缺列解析为 NULL。列清单单一事实源 =
    HIST_EXTENDED_COLUMNS（data/results 的 upsert 同源消费，防漂移）。
    """
    for column, kind in HIST_EXTENDED_COLUMNS:
        conn.execute(f"ALTER TABLE hist_matches ADD COLUMN {column} {kind}")


def _apply_v21(conn: sqlite3.Connection) -> None:
    """
    v21（票 74）：clubelo Elo 评级层（判别层特征 ②⑦）。

    clubelo 原生区间粒度：一行 = 一队一段连续同 Elo 的 [valid_from, valid_to]，
    点时查询 From<=date<=To 与逐日快照等价且行数压缩（全历史约 600 队 ×
    数百区间）。日拍/回填同一 upsert：冲突即延长 valid_to/更新评级。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS elo_ratings (
            club TEXT NOT NULL,
            country TEXT NOT NULL,
            level INTEGER,
            elo REAL NOT NULL,
            valid_from TEXT NOT NULL,
            valid_to TEXT,
            UNIQUE (club, valid_from)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_elo_ratings_point_in_time
        ON elo_ratings (club, valid_from)
        """
    )


def _apply_v22(conn: sqlite3.Connection) -> None:
    """
    v22（票 75）：clv_records.close_source 枚举扩 'srct_1x2_closing'。

    原枚举（odds_api_closing/fd_psc）挡住 srct 收盘锚接管——INSERT OR
    IGNORE 对 CHECK 违规同样静默忽略（实测：行不落、无异常）。SQLite 不能
    ALTER CHECK，重建表拷贝（clv_records 为对账派生面，可由 reconcile
    重算，重建无损语义）。
    """
    conn.execute(
        """
        CREATE TABLE clv_records_v22 (
            id INTEGER PRIMARY KEY,
            bet_id INTEGER NOT NULL REFERENCES bets(id),
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            market_code TEXT NOT NULL,
            selection_code TEXT NOT NULL,
            taken_odds REAL NOT NULL,
            close_prob REAL NOT NULL,
            clv_prob REAL NOT NULL,
            close_source TEXT NOT NULL
                CHECK (close_source IN ('odds_api_closing', 'fd_psc',
                                        'srct_1x2_closing')),
            minutes_to_kickoff REAL,
            computed_at TEXT NOT NULL,
            close_basis TEXT,
            UNIQUE (bet_id, fixture_id)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO clv_records_v22
        (id, bet_id, fixture_id, market_code, selection_code, taken_odds,
         close_prob, clv_prob, close_source, minutes_to_kickoff, computed_at,
         close_basis)
        SELECT id, bet_id, fixture_id, market_code, selection_code, taken_odds,
               close_prob, clv_prob, close_source, minutes_to_kickoff,
               computed_at, close_basis
        FROM clv_records
        """
    )
    conn.execute("DROP TABLE clv_records")
    conn.execute("ALTER TABLE clv_records_v22 RENAME TO clv_records")


def _apply_v23(conn: sqlite3.Connection) -> None:
    """
    v23（票 77）：跨源场次映射物化 source_match_links（定则 1 转正）。

    一行 = fixture × 源 一条链：linked 行带 source_match_id 与命中方法
    （两步确定性键的哪一步 / manual 人工覆写）；ambiguous 行多候选不硬配
    （候选进 meta JSON，人工裁决后 manual 覆写）。manual 行永不被自动
    同步覆写；同步未解析的历史链会撤除（镜像真值，见 data/mapping.py）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_match_links (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            source TEXT NOT NULL,
            source_match_id TEXT,
            method TEXT
                CHECK (method IN ('primary_key', 'kickoff_exact', 'manual')),
            status TEXT NOT NULL CHECK (status IN ('linked', 'ambiguous')),
            meta TEXT,
            mapped_at TEXT NOT NULL,
            UNIQUE (fixture_id, source),
            CHECK (
                (status = 'linked')
                = (source_match_id IS NOT NULL AND method IS NOT NULL)
            )
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_source_match_links_source_id
        ON source_match_links (source, source_match_id)
        """
    )


def _apply_v24(conn: sqlite3.Connection) -> None:
    """
    v24（backtest-decade A4）：行政判赛排除表 admin_match_exclusions。

    一行 = 联赛×队×日期窗：窗内该队任一侧出场的 fdhist 场次"比分是真的、
    比赛是假的"（行政判 3-0，从未真踢）。判门①对账集已剔除；gold 训练行/
    引擎训练集（B 相/票 14）经 data/hygiene.py 单一取数口同规则。续添只
    INSERT（append-only 触发器兜底，同 draw_sync_runs 惯例）；seed 行=
    四刀盘点钉死的三处土超行政判赛（2023 地震两队赛季尾 + 2025 阿达纳
    单场弃赛，队名与日期窗=真库 hist_matches 实测拼写）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_match_exclusions (
            id INTEGER PRIMARY KEY,
            competition TEXT NOT NULL,
            team TEXT NOT NULL,
            date_start TEXT NOT NULL,
            date_end TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (competition, team, date_start, date_end)
        )
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO admin_match_exclusions
            (competition, team, date_start, date_end, reason, created_at)
        VALUES
            ('T1', 'Hatayspor', '2023-02-06', '2023-06-30',
             '2023 地震退赛——赛季余下场次行政判 3-0',
             strftime('%Y-%m-%dT%H:%M:%S', 'now')),
            ('T1', 'Gaziantep', '2023-02-06', '2023-06-30',
             '2023 地震退赛——赛季余下场次行政判 3-0',
             strftime('%Y-%m-%dT%H:%M:%S', 'now')),
            ('T1', 'Ad. Demirspor', '2025-02-09', '2025-02-09',
             '中途离场弃赛——单场判 3-0',
             strftime('%Y-%m-%dT%H:%M:%S', 'now'))
        """
    )
    conn.execute(
        """
        CREATE TRIGGER admin_match_exclusions_no_update
            BEFORE UPDATE ON admin_match_exclusions
            BEGIN SELECT RAISE(ABORT, 'admin_match_exclusions is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER admin_match_exclusions_no_delete
            BEFORE DELETE ON admin_match_exclusions
            BEGIN SELECT RAISE(ABORT, 'admin_match_exclusions is append-only'); END
        """
    )


def _apply_v25(conn: sqlite3.Connection) -> None:
    """
    v25（backtest-decade 票 13）：backtest_predictions 换键 gold sid。

    引擎 v2 数据面切 gold match_features（ADR-0011 只读桥），预测行键从
    hist_match_id（INTEGER FK hist_matches）改为 match_key（TEXT，gold
    sid）；新增 era（时代分层正典声明）与 ftr（随行落库，指标计算不再
    回查 hist_matches）；fair_source CHECK 扩 traj_anchor/traj_cons
    （era2 轨迹派生收盘两档）。旧 M2 五联赛 run 行保留迁移（hist id 转
    text，era/ftr 留空），审计不丢；旧行 ftr 为空=指标重算时如实跳过。
    """
    conn.execute("ALTER TABLE backtest_predictions RENAME TO backtest_predictions_v3")
    conn.execute(
        """
        CREATE TABLE backtest_predictions (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
            match_key TEXT NOT NULL,
            competition TEXT NOT NULL,
            season TEXT NOT NULL,
            match_date TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            era TEXT,
            ftr TEXT CHECK (ftr IN ('H', 'D', 'A') OR ftr IS NULL),
            had_probs TEXT NOT NULL,
            fair_probs TEXT NOT NULL,
            fair_source TEXT NOT NULL
                CHECK (fair_source IN ('psc', 'avgc', 'traj_anchor', 'traj_cons')),
            model_fingerprint TEXT NOT NULL,
            train_window_end TEXT NOT NULL,
            UNIQUE (run_id, match_key)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO backtest_predictions
            (id, run_id, match_key, competition, season, match_date, home_team,
             away_team, had_probs, fair_probs, fair_source,
             model_fingerprint, train_window_end)
        SELECT id, run_id, CAST(hist_match_id AS TEXT), competition, season,
               match_date, home_team, away_team, had_probs, fair_probs,
               fair_source, model_fingerprint, train_window_end
        FROM backtest_predictions_v3
        """
    )
    conn.execute("DROP TABLE backtest_predictions_v3")
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_backtest_predictions_run
            ON backtest_predictions(run_id)
        """
    )


# 票 73：hist_matches 扩列清单单一事实源（(列名, SQLite 类型)）——
# data/results.upsert_hist_matches 同源消费（v20 DDL ↔ upsert 列防漂移）。
HIST_EXTENDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("avg_ou_over", "REAL"),
    ("avg_ou_under", "REAL"),
    ("avgc_ou_over", "REAL"),
    ("avgc_ou_under", "REAL"),
    ("ah_line", "REAL"),
    ("avg_ah_home", "REAL"),
    ("avg_ah_away", "REAL"),
    ("ahc_line", "REAL"),
    ("avgc_ah_home", "REAL"),
    ("avgc_ah_away", "REAL"),
    ("hthg", "INTEGER"),
    ("htag", "INTEGER"),
    ("htr", "TEXT"),
    ("referee", "TEXT"),
    ("shots_home", "INTEGER"),
    ("shots_away", "INTEGER"),
    ("shots_on_target_home", "INTEGER"),
    ("shots_on_target_away", "INTEGER"),
    ("corners_home", "INTEGER"),
    ("corners_away", "INTEGER"),
    ("fouls_home", "INTEGER"),
    ("fouls_away", "INTEGER"),
    ("yellow_home", "INTEGER"),
    ("yellow_away", "INTEGER"),
    ("red_home", "INTEGER"),
    ("red_away", "INTEGER"),
)

#: 每商亚盘开/收列（hhad-model 实施板 I-02，v60 DDL 同源；data/results
#: upsert 同源消费防漂移）。**降级标注**：fd 站方自述 2025-07 起上游
#: Pinnacle API 故障、当季（2526+）pinn_* 列已过期被剔出均值——sharp
#: 锚消费以 2425 及以前为可信面，当季以 max/b365/bfe 兜底
#: （docs/plans/hhad-model-20261115/spec.md §3 注意）。
HIST_PERBOOK_AH_COLUMNS: tuple[tuple[str, str], ...] = (
    ("pinn_ah_home", "REAL"),  # PAHH（Pinnacle 亚盘开盘 主队水位）
    ("pinn_ah_away", "REAL"),  # PAHA
    ("pinn_ahc_home", "REAL"),  # PCAHH（Pinnacle 亚盘收盘——sharp 锚首选）
    ("pinn_ahc_away", "REAL"),  # PCAHA
    ("b365_ah_home", "REAL"),  # B365AHH
    ("b365_ah_away", "REAL"),  # B365AHA
    ("b365_ahc_home", "REAL"),  # B365CAHH
    ("b365_ahc_away", "REAL"),  # B365CAHA
    ("max_ah_home", "REAL"),  # MaxAHH
    ("max_ah_away", "REAL"),  # MaxAHA
    ("max_ahc_home", "REAL"),  # MaxCAHH
    ("max_ahc_away", "REAL"),  # MaxCAHA
    ("bfe_ah_home", "REAL"),  # BFEAHH（Betfair 交易所）
    ("bfe_ah_away", "REAL"),  # BFEAHA
    ("bfe_ahc_home", "REAL"),  # BFECAHH
    ("bfe_ahc_away", "REAL"),  # BFECAHA
)


def _apply_v26(conn: sqlite3.Connection) -> None:
    """
    v26（caliber-loop 票 04）：机会漏斗观测表（只读观测，不写 bets）。

    funnel_days：每业务日一行逐级计数+流失原因 JSON+轨一估值聚合+轨二
    预留列；判活口径=max(business_date)（栈停摆教训：对运行面时间戳）。
    funnel_fixture_days：每场每日明细（逐级 level_reached+loss_reason+
    三向 jc/锚报价与价值代理；收盘对账列与轨二列可空，票 05/06 回填）。
    同业务日重跑=事务内先删后插（幂等日行，重放确定性）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS funnel_days (
            id INTEGER PRIMARY KEY,
            business_date TEXT NOT NULL UNIQUE,
            as_of TEXT NOT NULL,
            n_on_sale INTEGER NOT NULL,
            n_quote_matched INTEGER NOT NULL,
            n_fresh INTEGER NOT NULL,
            n_valuation INTEGER NOT NULL,
            n_eligible INTEGER NOT NULL,
            loss_reasons TEXT NOT NULL DEFAULT '{}',
            value_proxy_stats TEXT NOT NULL DEFAULT '{}',
            track2_json TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS funnel_fixture_days (
            id INTEGER PRIMARY KEY,
            business_date TEXT NOT NULL,
            fixture_id INTEGER NOT NULL,
            as_of TEXT NOT NULL,
            level_reached INTEGER NOT NULL CHECK (level_reached BETWEEN 1 AND 5),
            loss_reason TEXT,
            kickoff_utc TEXT,
            jc_odds_h REAL, jc_odds_d REAL, jc_odds_a REAL,
            jc_age_seconds REAL,
            anchor_ref TEXT,
            p_sharp_h REAL, p_sharp_d REAL, p_sharp_a REAL,
            value_proxy_h REAL, value_proxy_d REAL, value_proxy_a REAL,
            p_sharp_close_h REAL, p_sharp_close_d REAL, p_sharp_close_a REAL,
            close_backfilled_at TEXT,
            track2_json TEXT,
            UNIQUE (business_date, fixture_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_funnel_fixture_days_date"
        + " ON funnel_fixture_days (business_date)"
    )


def _apply_v27(conn: sqlite3.Connection) -> None:
    """
    v27（caliber-loop 票 05）：轨二拍点快照表（开球前 24h/12h 固定提前量）。

    每场每拍点一行（UNIQUE fixture+snap_type，重拍=覆盖，幂等有界）；
    purchasable=拍点时竞彩停售边界（停售=0）；迟到拍点 late_flag=1
    （captured_at 与 target_instant 如实分开记）。日终漏斗合并进
    funnel_fixture_days.track2_json（双轨对照/衰减面）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS track2_snapshots (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL,
            snap_type TEXT NOT NULL CHECK (snap_type IN ('24h', '12h')),
            target_instant TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            late_flag INTEGER NOT NULL DEFAULT 0,
            purchasable INTEGER NOT NULL,
            purchasable_reason TEXT,
            jc_odds_h REAL, jc_odds_d REAL, jc_odds_a REAL,
            jc_age_seconds REAL,
            anchor_ref TEXT,
            p_sharp_h REAL, p_sharp_d REAL, p_sharp_a REAL,
            value_proxy_h REAL, value_proxy_d REAL, value_proxy_a REAL,
            UNIQUE (fixture_id, snap_type)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_track2_snapshots_fixture"
        + " ON track2_snapshots (fixture_id)"
    )


def _apply_v28(conn: sqlite3.Connection) -> None:
    """
    v28（caliber-loop 票 06）：冻结决策快照与执行对账。

    每漏斗合格卡（fixture×selection）每日一条冻结记录：决策
    would_bet/not+原因码（no_edge/stale_quote/ineligible/below_
    threshold/would_bet）+当时价值代理；规则版本号进记录（前瞻样本
    规则冻结可审计）。执行对账列（锁后漂移/收盘 p_sharp/结算）可空
    回填。**不写 bets 表**（人裁决：冻结记录先行观测 2-4 周）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS frozen_decisions (
            id INTEGER PRIMARY KEY,
            business_date TEXT NOT NULL,
            fixture_id INTEGER NOT NULL,
            selection_code TEXT NOT NULL,
            decision TEXT NOT NULL CHECK (decision IN ('would_bet', 'not')),
            reason_code TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            as_of TEXT NOT NULL,
            odds REAL,
            p_sharp REAL,
            value_proxy REAL,
            drift_after_lock REAL,
            p_sharp_close REAL,
            settled_outcome TEXT,
            settled_profit REAL,
            reconciled_at TEXT,
            UNIQUE (business_date, fixture_id, selection_code)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_frozen_decisions_date"
        + " ON frozen_decisions (business_date)"
    )


def _apply_v29(conn: sqlite3.Connection) -> None:
    """
    v29（measure-integrity 票 02）：冻结决策 write-once 分歧账。

    冻结记录改写一次语义（同业务日重跑不覆盖，含对账回填列）后，
    would_bet↔not 的重算分歧单独落账：追加表 + 复合唯一键幂等，
    供日终报告人工裁决——重跑不改历史，分歧可审计。带双侧规则版本
    与 append-only 触发器（与 draw_sync_runs 等证据表同款防线）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS frozen_decision_divergences (
            id INTEGER PRIMARY KEY,
            business_date TEXT NOT NULL,
            fixture_id INTEGER NOT NULL,
            selection_code TEXT NOT NULL,
            stored_decision TEXT NOT NULL,
            stored_reason TEXT NOT NULL,
            stored_rule_version TEXT NOT NULL,
            recomputed_decision TEXT NOT NULL,
            recomputed_reason TEXT NOT NULL,
            rule_version TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            UNIQUE (business_date, fixture_id, selection_code,
                    stored_decision, recomputed_decision)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_frozen_divergences_date"
        + " ON frozen_decision_divergences (business_date)"
    )
    for trigger in ("delete", "update"):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_frozen_div_no_{trigger}"
            + f" BEFORE {trigger} ON frozen_decision_divergences"
            + " BEGIN SELECT RAISE(ABORT, '分歧账追加不可改写'); END"
        )


def _apply_v30(conn: sqlite3.Connection) -> None:
    """
    v30（measure-integrity 票 07）：同步报价账本（主线 A 仪器）。

    JC 新观测（odds_snapshots 新行）同刻配对参考锚（源T Pinnacle
    as-of observed_at）与销售态/单关资格——只记录不判定；参考缺=
    诚实 NULL 由日终 sweep 回填（as-of 语义保证事后计算无前视）。
    append-only（触发器防线，同证据表惯例）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS price_deviation_ledger (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL,
            market_code TEXT NOT NULL,
            selection_code TEXT NOT NULL,
            jc_odds REAL NOT NULL,
            observed_at TEXT NOT NULL,
            source_updated_at TEXT,
            snapshot_id INTEGER NOT NULL UNIQUE,
            p_sharp_h REAL,
            p_sharp_d REAL,
            p_sharp_a REAL,
            anchor_ref TEXT,
            sale_state TEXT,
            single_eligible INTEGER,
            reference_backfilled_at TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_price_ledger_fixture"
        + " ON price_deviation_ledger (fixture_id, market_code)"
    )
    # append-only 防线：行不可删；结构列不可改（UPDATE OF 白名单外的
    # 参考回填列 p_sharp_*/anchor_ref/reference_backfilled_at 放行 sweep）
    conn.execute(
        "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_delete"
        + " BEFORE DELETE ON price_deviation_ledger"
        + " BEGIN SELECT RAISE(ABORT, '账本追加不可删'); END"
    )
    conn.execute(
        " ".join(
            (
                "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_struct_update",
                "BEFORE UPDATE OF fixture_id, market_code, selection_code,",
                "jc_odds, observed_at, source_updated_at, snapshot_id,",
                "sale_state, single_eligible, created_at",
                "ON price_deviation_ledger",
                "BEGIN SELECT RAISE(ABORT, '账本结构列不可改'); END",
            )
        )
    )
    # 已填参考写一次：回填放行（OLD.p_sharp_h IS NULL），覆写已填拦截
    conn.execute(
        " ".join(
            (
                "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_ref_overwrite",
                "BEFORE UPDATE OF p_sharp_h, p_sharp_d, p_sharp_a, anchor_ref",
                "ON price_deviation_ledger",
                "WHEN OLD.p_sharp_h IS NOT NULL",
                "BEGIN SELECT RAISE(ABORT, '账本参考列写一次'); END",
            )
        )
    )


def _column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """
    列存在检查（ALTER 幂等守卫）。

    DDL 与版本戳分两次提交，中间态崩溃后重跑不得 duplicate column
    卡死全栈（v29/v30 教训同类）。
    """
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(row[1]) == column for row in rows)


def _apply_v31(conn: sqlite3.Connection) -> None:
    """
    v31（report-audit-20261027 票 03）：冻结决策参考身份。

    frozen_decisions 增 anchor_ref（入账时参考取法身份，源自漏斗行）与
    close_ref（收盘基准标签）两列——锁后漂移只在两端参考身份同类时
    计算，参考切换（欧共识入账 × 主锚收盘）不再伪装成市场漂移。旧行
    两列 NULL=身份未知（漂移诚实置空，不回填猜测）。列存在守卫=重入
    幂等（DDL 已落而版本戳未落的中断窗，correctness W1）。
    """
    for column in ("anchor_ref", "close_ref"):
        if not _column_exists(conn, "frozen_decisions", column):
            conn.execute(f"ALTER TABLE frozen_decisions ADD COLUMN {column} TEXT")


def _sale_statuses_check_has_not_on_sale(conn: sqlite3.Connection) -> bool:
    """现表 CHECK 是否已含 not_on_sale（v32 重入幂等守卫，同 W1 教训）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sale_statuses'"
    ).fetchone()
    return row is not None and "not_on_sale" in str(row[0])


def _apply_v32(conn: sqlite3.Connection) -> None:
    """
    v32（report-audit-20261027 票 09）：销售态值域加 not_on_sale。

    sellStatus 语义考据（49 份计算器端点 raw，845 场次行 matchStatus 全
    ='Selling'）实证现行映射反转：原值 1=在售（非停售）、2=未开售、
    0 从未出现——"未开售"须有独立值与"停售/在售"三分。SQLite 不能
    ALTER CHECK → 标准表重建（拷行→换名→索引/append-only 触发器照原
    样重建）。历史错行修正走 sporttery.repair_sale_status_semantics
    （显式审计脚本，不在迁移里夹数据修正）。
    """
    if _sale_statuses_check_has_not_on_sale(conn):
        return
    # 崩溃残迹清扫（correctness F1）：legacy 模式下 CREATE TABLE 即时落盘，
    # INSERT 前死进程会留孤儿表卡死后续 migrate；成功路径必换名走，残留
    # 只能是残迹——先 DROP IF EXISTS（W1 同族教训）
    conn.execute("DROP TABLE IF EXISTS sale_statuses_v32")
    conn.execute(
        """
        CREATE TABLE sale_statuses_v32 (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            market_code TEXT,
            sale_state TEXT NOT NULL
                CHECK (sale_state IN ('on_sale', 'not_on_sale', 'stopped', 'unknown')),
            single_eligible INTEGER,
            observed_at TEXT NOT NULL,
            source_updated_at TEXT,
            observation_id INTEGER REFERENCES quote_observations(id),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO sale_statuses_v32
        SELECT id, fixture_id, market_code, sale_state, single_eligible,
               observed_at, source_updated_at, observation_id, created_at
        FROM sale_statuses
        """
    )
    conn.execute("DROP TABLE sale_statuses")  # 随表删触发器
    conn.execute("ALTER TABLE sale_statuses_v32 RENAME TO sale_statuses")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_sale_statuses_lookup"
        + " ON sale_statuses(fixture_id, market_code, observed_at)"
    )
    conn.execute(
        """
        CREATE TRIGGER sale_statuses_no_update BEFORE UPDATE ON sale_statuses
        BEGIN SELECT RAISE(ABORT, 'sale_statuses is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER sale_statuses_no_delete BEFORE DELETE ON sale_statuses
        BEGIN SELECT RAISE(ABORT, 'sale_statuses is append-only'); END
        """
    )


def _apply_v33(conn: sqlite3.Connection) -> None:
    """
    v33（odds-read-switch 票 05 留账）：haircut_calibrations 证据源代维度。

    校准行落库加 source_era（odds_api=历史 EU 读源口径 / srct=源T corpus
    切换后 / jc_sp=sp-close 十年官方口径），UNIQUE 键扩为
    (scope, market_code, source_era)——两代中位数不再混算进同一行。
    旧行标注：sp-close:* 行= jc_sp，其余= odds_api（历史 EU 配对面全部
    产自切换前）。SQLite 不能 ALTER UNIQUE → 标准表重建（v32 同法；列
    存在守卫=重入幂等，W1 教训）。
    """
    if _column_exists(conn, "haircut_calibrations", "source_era"):
        return
    conn.execute("DROP TABLE IF EXISTS haircut_calibrations_v33")
    conn.execute(
        """
        CREATE TABLE haircut_calibrations_v33 (
            id INTEGER PRIMARY KEY,
            scope TEXT NOT NULL,
            market_code TEXT NOT NULL,
            source_era TEXT NOT NULL DEFAULT 'odds_api'
                CHECK (source_era IN ('odds_api', 'srct', 'jc_sp')),
            haircut REAL NOT NULL,
            n_samples INTEGER NOT NULL,
            n_fixtures INTEGER NOT NULL DEFAULT 0,
            method_version TEXT NOT NULL DEFAULT 'shin_mean_v0',
            quartiles TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('calibrated', 'default')),
            computed_at TEXT NOT NULL,
            UNIQUE (scope, market_code, source_era)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO haircut_calibrations_v33
        SELECT id, scope, market_code,
               CASE WHEN scope LIKE 'sp-close:%' THEN 'jc_sp' ELSE 'odds_api' END,
               haircut, n_samples, n_fixtures, method_version,
               quartiles, source, computed_at
        FROM haircut_calibrations
        """
    )
    conn.execute("DROP TABLE haircut_calibrations")
    conn.execute("ALTER TABLE haircut_calibrations_v33 RENAME TO haircut_calibrations")


def _apply_v34(conn: sqlite3.Connection) -> None:
    """
    v34（ingest-orchestration 票 02）：pool_sync_runs 增 empty_markets。

    当期同步预期面空的缺账（goals4 断供 4 个月教训：空 if-skip 无痕）。
    JSON 数组文本；旧行 NULL=无记录（该字段引入前不回填）。列存在守卫=
    重入幂等（同 v31 W1 教训）。
    """
    if not _column_exists(conn, "pool_sync_runs", "empty_markets"):
        conn.execute("ALTER TABLE pool_sync_runs ADD COLUMN empty_markets TEXT")


def _apply_v35(conn: sqlite3.Connection) -> None:
    """
    v35（boundary-hardening 票 04）：bets 增 price_source。

    价格来源三分类标签：system_paper（系统纸面决策，服务器验证——唯一
    进正式纸面成绩面）/ live_backfill（真实票据回录，按实际条款结算，
    不要求等于系统报价）/ manual_research（手工研究假设，不进正式
    可执行性验证）。旧行 NULL=未分类（人裁决 2026-11-02：历史不回溯
    打标，仅新记录生效；消费侧 NULL 按"非 system_paper"排除）。
    腿级证据身份沿用既有 bet_legs.snapshot_id（服务器报价快照行 id）。
    """
    if not _column_exists(conn, "bets", "price_source"):
        conn.execute("ALTER TABLE bets ADD COLUMN price_source TEXT")


def _apply_v36(conn: sqlite3.Connection) -> None:
    """
    v36（票 01）：任9 旧笛卡尔积史行标记隔离。

    combinations 增 quarantine_reason；人裁决（2026-11-03）：历史错误
    组合行 = 标记隔离 + 对账注记——原行保留、不改写不迁移；消费侧
    （票聚合/评估分母）按 quarantine_reason IS NULL 过滤，隔离行计数
    由 SlipView 单列呈现。

    判定规则：腿数 ≠9 的组合行 = 旧笛卡尔积口径产物（新口径任9 恒 9
    腿）。不按期次 market 分叉——任9 页是唯一池票来源，史行一律按任9
    归因；挂 ttt14/goals4 期次的 14 腿史行存在"真整体票"的理论歧义，
    但该票型从无创建路径，主库 2026-11-03 普查 = 0 行组合/0 张票，本
    迁移为规则性防御。一次性应用（schema_migrations 钉版本）：其后
    pick9 新口径不再产 ≠9 腿行，ttt14 票会产 14 腿行——戳被人工抹除
    的病态重放会把这类行误标（同 v31 W1 教训场景），常规重入不发生。
    """
    if not _column_exists(conn, "combinations", "quarantine_reason"):
        conn.execute("ALTER TABLE combinations ADD COLUMN quarantine_reason TEXT")
    conn.execute(
        """
        UPDATE combinations
        SET quarantine_reason = 'legacy_cartesian_pick9_20261103'
        WHERE quarantine_reason IS NULL
          AND json_array_length(selections) != 9
        """
    )


def _apply_v37(conn: sqlite3.Connection) -> None:
    """
    v37（report-audit-20261103 票 06）：bets 增 client_request_id。

    客户端建注幂等键（人裁决 2026-11-03：bets 表加列、永久保留——对账
    需要）。部分唯一索引：同键重复提交不落双行（API 层撞索引返回既有
    注）；NULL=未带键（池票/内部调用/存量行），不受约束。
    """
    if not _column_exists(conn, "bets", "client_request_id"):
        conn.execute("ALTER TABLE bets ADD COLUMN client_request_id TEXT")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_bets_client_request_id
        ON bets(client_request_id) WHERE client_request_id IS NOT NULL
        """
    )


def _apply_v38(conn: sqlite3.Connection) -> None:
    """
    v38（report-audit-20261103 票 08）：新鲜度影子测量表。

    300s 规则（调盘龄）与观测口径（观测龄，同 300s 窗宽=最尖对照）双结论
    并行落库——仅记录供读数（读数时点与票 09 预注册检查点对齐，11-13
    首读），不改 stale_source 判定。独立表不污染正式判决字段；日拍
    INSERT OR REPLACE（同场同日最新一拍生效）。clock_gap_seconds=
    观测龄−价格龄（负=观测比调盘新，即"价久未变刚确认"类）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS freshness_shadow (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL,
            business_date TEXT NOT NULL,
            as_of TEXT NOT NULL,
            rule_stale_source INTEGER NOT NULL,
            observed_stale INTEGER NOT NULL,
            price_age_seconds REAL,
            observed_age_seconds REAL,
            clock_gap_seconds REAL,
            sale_age_seconds REAL,
            eu_age_seconds REAL,
            pair_gap_seconds REAL,
            UNIQUE(fixture_id, business_date)
        )
        """
    )


def _apply_v39(conn: sqlite3.Connection) -> None:
    """
    v39（report-audit-20261103 票 09）：五价时点记录表。

    纸面决策的价格存活仪器（预注册 prereg-price-edge）：每次建注/锁定/
    回录事件自动落阶段价行——发现/决策/确认/票面四实时阶段，收盘参考
    读数时按 PIT 从 odds_snapshots 派生（不建第二套快照）。odds NULL=
    事件发生但价缺（诚实记缺）；UNIQUE(bet,fixture,stage) 吸收重跑与
    幂等重放，不产生重复时间线。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS bet_price_timeline (
            id INTEGER PRIMARY KEY,
            bet_id INTEGER NOT NULL REFERENCES bets(id),
            fixture_id INTEGER NOT NULL,
            selection_code TEXT NOT NULL,
            stage TEXT NOT NULL
                CHECK (stage IN ('discovery', 'decision', 'confirm', 'ticket')),
            odds REAL,
            snapshot_id INTEGER REFERENCES odds_snapshots(id),
            recorded_at TEXT NOT NULL,
            UNIQUE (bet_id, fixture_id, stage)
        )
        """
    )


def _apply_v40(conn: sqlite3.Connection) -> None:
    """
    v40（report-audit-20261104 票 03）：had 报价确认观测关联表。

    快照自然键去重吸收同价重采（首见时刻留在快照行），本表按
    (observation_id, fixture) 追加保留每次成功观测与所确认报价的关联
    ——观测钟（jc_observed_at）读最近一次成功确认，"首次看到此价"与
    "最近确认此价"分家。UNIQUE 吸收同证据重解析；不改快照自然键、
    不覆写旧快照 observed_at（as-of 重放红线）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS had_quote_confirmations (
            id INTEGER PRIMARY KEY,
            observation_id INTEGER NOT NULL REFERENCES quote_observations(id),
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            observed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (observation_id, fixture_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_had_confirmations_lookup
        ON had_quote_confirmations(fixture_id, observed_at)
        """
    )
    for action in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS had_quote_confirmations_no_{action.lower()}
            BEFORE {action} ON had_quote_confirmations
            BEGIN SELECT RAISE(ABORT, 'had_quote_confirmations is append-only'); END
            """
        )


def _apply_v41(conn: sqlite3.Connection) -> None:
    """
    v41（report-audit-20261104 票 09）：bets 增 intent_fingerprint。

    提交意图规范化指纹（mode/stake/fixture/selection/market 哈希，人裁决
    2026-11-04）——同 client_request_id 重放时比对：同意图回带既有注，
    异意图 409 不静默吞改。NULL=未带键/存量行（v37 期旧行），重放走
    旧回带（无指纹可比对的降级）。建注时一次写入，锁票重绑不改值。
    """
    if not _column_exists(conn, "bets", "intent_fingerprint"):
        conn.execute("ALTER TABLE bets ADD COLUMN intent_fingerprint TEXT")


def _apply_v42(conn: sqlite3.Connection) -> None:
    """
    v42（auto-paper-20261106 票 01）：市场基准同窗冻结 + 预测覆盖账。

    market_baseline_snapshots：决策锚拍点 write-once 基准快照（jc_official
    SP 原始赔率 / eu_consensus Shin 概率，prices JSON 按 source 解释）。
    UNIQUE (business_date, fixture_id, anchor_label, source, market) 吸收
    同锚重跑；cutoff_at=真实 as-of 截止（任务层封顶锚+30min 窗），防泄漏
    由读侧有效观测时刻（observed_at，odds_api 旧行兜底 captured_at）
    <=cutoff 保证；observed_at 列=JC 逐选项有效观测时刻 JSON 证据（eu
    共识为派生态，NULL 不伪造）。表查询归 evaluation（ADR-0008）。
    forecast_coverage：每日 ML 覆盖普查（covered/skip 三因 reason），
    主键 (business_date, fixture_id)；日重跑 REPLACE 重建（派生态非证据，
    与快照的 write-once 语义不同）。表查询归 modelling。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_baseline_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_date TEXT NOT NULL,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            anchor_label TEXT NOT NULL,
            cutoff_at TEXT NOT NULL,
            source TEXT NOT NULL,
            market TEXT NOT NULL,
            prices TEXT NOT NULL,
            observed_at TEXT,
            sale_state TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (business_date, fixture_id, anchor_label, source, market)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS forecast_coverage (
            business_date TEXT NOT NULL,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            covered INTEGER NOT NULL,
            reason TEXT,
            detail TEXT,
            recorded_at TEXT NOT NULL,
            PRIMARY KEY (business_date, fixture_id)
        )
        """
    )


def _apply_v43(conn: sqlite3.Connection) -> None:
    """
    v43（auto-paper-20261106 票 03）：auto-v1 锚执行台账。

    auto_paper_runs：每锚一行 upsert（行存在=跑过；zero_note 区分
    no_candidates/no_positive_ev/price_drift/gate_rejected——"没跑"与
    "没得买"可分）。detail_json 存完整统计（排除账含）。表查询归
    betting（ADR-0008）。CREATE IF NOT EXISTS 幂等（correctness W1 同款
    守卫语义：同版本重跑零效果）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS auto_paper_runs (
            business_date TEXT NOT NULL,
            anchor_label TEXT NOT NULL,
            ran_at TEXT NOT NULL,
            candidates INTEGER NOT NULL DEFAULT 0,
            bets INTEGER NOT NULL DEFAULT 0,
            slips INTEGER NOT NULL DEFAULT 0,
            zero_note TEXT,
            detail_json TEXT,
            PRIMARY KEY (business_date, anchor_label)
        )
        """
    )


def _apply_v44(conn: sqlite3.Connection) -> None:
    """
    v44（auto-paper-20261106 票 02）：前瞻准确率评分行。

    forecast_scores：逐场逐玩法评分（acc-v1，prereg A 节冻结口径）。
    UNIQUE(fixture_id, market, score_version) 吸收同结果重跑；结果更正
    通道重评走 result_fingerprint 变化后的覆盖（幂等覆盖评分行）。
    hhad 非整数线/无让球线、hafu 无半场比分 → skip_reason 行（覆盖账可
    见，不删行）。表查询归 evaluation（ADR-0008）。派生概率分布不落库
    （ADR-0006），只落指标值与 pred_prob_outcome 标量诊断（模型赋给实现
    结果的概率）；校准分箱由报告侧自 payload 即时派生。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS forecast_scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            market TEXT NOT NULL CHECK (market IN ('had','hhad','ttg','crs','hafu')),
            month_key TEXT NOT NULL,
            kickoff_utc TEXT NOT NULL,
            competition TEXT NOT NULL,
            score_version TEXT NOT NULL,
            forecast_id INTEGER NOT NULL,
            model_metric REAL,
            model_logloss REAL,
            jc_baseline_metric REAL,
            eu_baseline_metric REAL,
            diff_jc REAL,
            diff_eu REAL,
            pred_prob_outcome REAL,
            outcome TEXT NOT NULL,
            hhad_goal_line REAL,
            skip_reason TEXT,
            result_fingerprint TEXT NOT NULL,
            scored_at TEXT NOT NULL,
            UNIQUE (fixture_id, market, score_version)
        )
        """
    )


def _apply_v45(conn: sqlite3.Connection) -> None:
    """
    v45（autoresearch-20261107 票 01/04）：探索轨扫描器阵列两表。

    edge_findings：发现台账（append-only，唯一事实源）。越门发现一行，
    UNIQUE(scanner, segment_key, window) 吸收同窗重跑；status 生命周期
    new→promoted|dead 由人裁经属主函数 UPDATE（晋升=开验证票）。
    edge_observations：扫描器运行/观测留痕（s1 逐窗统计、s4 观测日、
    s5 期次回看；s4 无信号日如实记零）。派生态非证据，同键重跑 REPLACE
    重建（forecast_coverage 同语义）。两表查询归 evaluation（ADR-0008）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS edge_findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scanner TEXT NOT NULL,
            segment_key TEXT NOT NULL,
            metric_value REAL NOT NULL,
            n INTEGER NOT NULL,
            se REAL NOT NULL,
            window TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new'
                CHECK (status IN ('new', 'promoted', 'dead')),
            found_at TEXT NOT NULL,
            notes TEXT,
            UNIQUE (scanner, segment_key, window)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS edge_observations (
            scanner TEXT NOT NULL,
            window_key TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (scanner, window_key)
        )
        """
    )


def _apply_v46(conn: sqlite3.Connection) -> None:
    """
    v46（edge-program-20261107 票 01）：bets 两列 + auto_paper_runs 引擎分账重建。

    edge_source=边缘来源五枚举标签（calibration_probe/stale_line/rollover/
    price_band/info_lag，prereg 修订⑤来源声明纪律）——auto-v2 探针注建注
    即落；NULL=未声明（auto-v1 及更早史行/人工纸面，历史不回溯打标）。
    枚举校验在代码层（models.EDGE_SOURCES），同 v35 price_source 惯例。
    clv=每注 CLV（概率域：Π源T Pinnacle 收盘概率(Shin) − Π入场隐含），
    结算后由 wrap 回填的只读派生（as-of 收盘锚），NULL=未结算/非 had 腿/
    无锚（诚实缺省，不倒填）。
    auto_paper_runs 增 strategy 进主键（correctness F2：换栈日 v1/v2 同日
    同锚重跑曾会 MAX 混账——bets 取大者、detail_json 留先写者，两引擎
    统计互相吞没）。重建拷贝（史行 strategy 一律 auto-v1——v43 上线至
    本迁移间只有 v1 在跑），列存在守卫=重入幂等（同 v31 W1 教训）。
    """
    if not _column_exists(conn, "bets", "edge_source"):
        conn.execute("ALTER TABLE bets ADD COLUMN edge_source TEXT")
    if not _column_exists(conn, "bets", "clv"):
        conn.execute("ALTER TABLE bets ADD COLUMN clv REAL")
    if not _column_exists(conn, "auto_paper_runs", "strategy"):
        conn.execute(
            """
            CREATE TABLE auto_paper_runs_v46 (
                business_date TEXT NOT NULL,
                anchor_label TEXT NOT NULL,
                strategy TEXT NOT NULL DEFAULT 'auto-v1',
                ran_at TEXT NOT NULL,
                candidates INTEGER NOT NULL DEFAULT 0,
                bets INTEGER NOT NULL DEFAULT 0,
                slips INTEGER NOT NULL DEFAULT 0,
                zero_note TEXT,
                detail_json TEXT,
                PRIMARY KEY (business_date, anchor_label, strategy)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO auto_paper_runs_v46
                (business_date, anchor_label, strategy, ran_at, candidates,
                 bets, slips, zero_note, detail_json)
            SELECT business_date, anchor_label, 'auto-v1', ran_at, candidates,
                   bets, slips, zero_note, detail_json
            FROM auto_paper_runs
            """
        )
        conn.execute("DROP TABLE auto_paper_runs")
        conn.execute("ALTER TABLE auto_paper_runs_v46 RENAME TO auto_paper_runs")


def _apply_v47(conn: sqlite3.Connection) -> None:
    """
    v47（v1-release 票 07）：freshness_shadow 补 clock_gap_seconds 列。

    v38 DDL 落库后又被 9c5b3ce review 修整原地补列而未升版本——主库表停在
    缺列形态，日拍 INSERT 自 2026-11-04 首拍起逐班降级（"no column named
    clock_gap_seconds"），影子读数恒 0 被误读为"未拍"。守卫 ALTER 补列
    （同 v37 client_request_id / v31 W1 先例）；新库 v38 DDL 已含列，本
    迁移幂等跳过。11-13 预注册首读（prereg-price-edge）前置。
    """
    if not _column_exists(conn, "freshness_shadow", "clock_gap_seconds"):
        conn.execute("ALTER TABLE freshness_shadow ADD COLUMN clock_gap_seconds REAL")


def _apply_v48(conn: sqlite3.Connection) -> None:
    """
    v48（autoresearch 票 34）：断点哨兵周级留痕表 anchor_sentinel_weekly。

    一行=一 ISO 周一轴（coverage_second/coverage_anchor/dev_odds/dev_prob）
    的判定；append-only 追加（同周重跑新增行，读取取每轴最新行胜出）。
    告警动作到此为止=留痕+晨检红面（设计稿 13-sentinel-design §五：不换
    锚/不补采/不启动付费兜底）。表查询归 evaluation（ADR-0008，v45 同款）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS anchor_sentinel_weekly (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            iso_year INTEGER NOT NULL,
            iso_week INTEGER NOT NULL,
            axis TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('ok', 'warn', 'alert', 'insufficient')),
            n_fixtures INTEGER NOT NULL,
            metrics_json TEXT NOT NULL,
            note TEXT,
            computed_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_anchor_sentinel_week
            ON anchor_sentinel_weekly (iso_year, iso_week, axis, id)
        """
    )


def _apply_v49(conn: sqlite3.Connection) -> None:
    """
    v49（autoresearch 票 18）：TM 教练任职层（换帅轴前置，账本 §4.1#12）。

    四表一面：
    - tm_coach_tenures：TM staff-history 原始面（教练-球队-起止任职，
      role 分 manager/caretaker；同键 upsert 现态，date_to 开区间=现任）；
    - tm_club_seasons：联赛×赛季成员面（覆盖报告的分母，也是派生面
      的 club→fd 联赛归属输入）；
    - coach_change_events / coach_change_samples：换帅事件派生面——由
      tenures × hist_matches 逐场派生重建（DELETE+INSERT，非事实面），
      事件=同一俱乐部相邻两段任职的主帅换手边界，样本=新帅首 1-3 场；
    - tm_coach_sync_runs：采集 run 台账（append-only，最新行即状态）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_coach_tenures (
            id INTEGER PRIMARY KEY,
            club_tm_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('manager', 'caretaker')),
            coach_tm_id INTEGER,
            coach_name TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT,
            games INTEGER,
            first_seen_at TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            UNIQUE (club_tm_id, role, coach_name, date_from)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_tm_coach_tenures_club
        ON tm_coach_tenures (club_tm_id, date_from)
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_club_seasons (
            league_tm_code TEXT NOT NULL,
            season TEXT NOT NULL,
            club_tm_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            UNIQUE (league_tm_code, season, club_tm_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS coach_change_events (
            id INTEGER PRIMARY KEY,
            club_tm_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            hist_competition TEXT NOT NULL,
            hist_season TEXT NOT NULL,
            event_date TEXT NOT NULL,
            outgoing_coach TEXT,
            outgoing_is_caretaker INTEGER,
            incoming_coach TEXT NOT NULL,
            incoming_is_caretaker INTEGER NOT NULL,
            team_id INTEGER,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (club_tm_id, event_date, incoming_coach)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS coach_change_samples (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES coach_change_events(id),
            hist_match_id INTEGER NOT NULL REFERENCES hist_matches(id),
            game_no INTEGER NOT NULL CHECK (game_no IN (1, 2, 3)),
            rebuilt_at TEXT NOT NULL,
            UNIQUE (event_id, game_no)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_coach_change_samples_match
        ON coach_change_samples (hist_match_id)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_coach_sync_runs (
            id INTEGER PRIMARY KEY,
            observed_at TEXT NOT NULL,
            leagues TEXT NOT NULL,
            clubs INTEGER NOT NULL,
            tenure_rows INTEGER NOT NULL,
            written INTEGER NOT NULL,
            failed TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER tm_coach_sync_runs_no_{operation.lower()}
            BEFORE {operation} ON tm_coach_sync_runs
            BEGIN SELECT RAISE(ABORT, 'tm_coach_sync_runs is append-only'); END
        """)


def _apply_v50(conn: sqlite3.Connection) -> None:
    """
    v50（vision-build 票 01）：策略版本状态机两表（回路心脏地基）。

    - strategy_versions：版本=三元组（estimator/calibration/params 的内容
      寻址标识——逻辑外键，来源是模块产出（dc 工件身份/校准口径/auto
      参数指纹）而非库表），UNIQUE 三元组吸收重复注册；
    - version_transitions：转移台账 append-only（trial ledger 同构，
      v29/v49 触发器先例）——from_state NULL=注册 genesis 行（初始
      registered 态），之后每行一次状态转移；现态=该版本最新行 to_state。

    SQL 读写归 betting（ADR-0008，betting/versioning.py 属主）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS strategy_versions (
            id INTEGER PRIMARY KEY,
            estimator_version TEXT NOT NULL,
            calibration_version TEXT NOT NULL,
            params_version TEXT NOT NULL,
            label TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (estimator_version, calibration_version, params_version)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS version_transitions (
            id INTEGER PRIMARY KEY,
            version_id INTEGER NOT NULL REFERENCES strategy_versions(id),
            from_state TEXT CHECK (
                from_state IN ('registered', 'shadow', 'probe', 'candidate',
                               'live-paper', 'live-real', 'demoted', 'retired')),
            to_state TEXT NOT NULL CHECK (
                to_state IN ('registered', 'shadow', 'probe', 'candidate',
                             'live-paper', 'live-real', 'demoted', 'retired')),
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            ts TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_version_transitions
            ON version_transitions (version_id, id)
        """
    )
    for table in ("strategy_versions", "version_transitions"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END
            """)


# vision-build 票 02：H1-H8 首批冻结种子（research/61 §二 L39-46 原文；
# 台账回指=edge-ledger 判决条目）。措辞自 2026-11-07（research/61 落稿日）
# 冻结；status=关联扫描器在日扫（s1/s4/s5 ∈ ACTIVE_SCANNERS）→ running，
# S3/S6 未建成（H5/H6）→ registered。改措辞=改迁移=人审 PR（prereg 纪律）。
_H1_H8_SEED: tuple[tuple[str, str, str, str, str, str, str], ...] = (
    # (h_id, statement, data_face, 门=judgement, 预期样本量, ledger_ref, status)
    (
        "H1",
        "JC 收盘价保留 FLB：JC 长赔向实现 ROI 显著低于欧收盘同向（侵蚀差>2pp）",
        "srct 收盘轨迹×JC SP×结果",
        "n≥500/向，差>2SE",
        "n≥500/向",
        "edge-ledger:E-02",
        "running",
    ),
    (
        "H2",
        "JC 池终局份额低估热门（O-S 理论）：份额校准偏差方向=热门被低估",
        "源B 849 行份额×结果",
        "n≥200",
        "n≥200",
        "edge-ledger:E-23",
        "running",
    ),
    (
        "H3",
        "平局低买：池人群平局份额 < 模型/市场公允，平局命中派彩超比例",
        "同上",
        "n≥200，偏差>2SE",
        "n≥200",
        "edge-ledger:E-24",
        "running",
    ),
    (
        "H4",
        "JC 调盘滞后窗存在：欧盘动后 JC 跟随延迟>15min 的案例率稳定>10%",
        "srct 轨迹×JC 快照",
        "滚动 30 日",
        "滚动 30 日",
        "edge-ledger:E-08",
        "running",
    ),
    (
        "H5",
        "早锁优于晚锁（我方 drift 结论形式化）：早期信号 CLV>收盘锚 CLV",
        "纸面注×收盘锚",
        "n≥200/组",
        "n≥200/组",
        "edge-ledger:E-17",
        "registered",
    ),
    (
        "H6",
        "LLM 情报先行：情报事件时点先于 JC 调盘案例率>0 且方向一致>55%",
        "情报层×调盘账",
        "n≥100",
        "n≥100",
        "edge-ledger:E-12",
        "registered",
    ),
    (
        "H7",
        "滚存期 EV 结构：滚存期期望返奖率高于非滚存期（死钱注入）",
        "pool_periods×draw_results",
        "全量回放",
        "全量回放",
        "edge-ledger:E-25",
        "running",
    ),
    (
        "H8",
        "市场桶结构当代漂移：十年桶偏差（FLB）在 2026 样本仍成立",
        "运行面积累",
        "滚动 90 日",
        "滚动 90 日",
        "edge-ledger:E-01",
        "running",
    ),
)


def _apply_v51(conn: sqlite3.Connection) -> None:
    """
    v51（vision-build 票 02）：假设注册表两表（evaluation 域，ADR-0008）。

    - hypothesis_registry：prereg 假设账。冻结字段（h_id/family/措辞/判据/
      数据面/样本量/台账回指/两时间戳）append-only——库层触发器拒绝改写
      （v50 strategy_versions 同款 RAISE(ABORT) 先例；refuted 留痕不删，
      DELETE 全禁）。status/attempt_count/status_* 三组生命周期列是唯一
      可变面：状态机由属主函数（evaluation/hypothesis_registry.py）先验
      谓词落账，attempt_count 只许递增（monotonic 守卫进触发器 WHEN）。
      改预测=新 h_id（新行），不 UPDATE 冻结字段。
    - hypothesis_attempts：逐次统计评估留痕（append-only 全禁 UPDATE/
      DELETE，v50 同款），UNIQUE(h_id, window_key) 吸收同窗重扫——
      attempt_count 的幂等键（票 04 月读 DSR/BH 按总尝试数校正消费）。
    - H1-H8 首批种子进迁移（markets/selections 先例）：人审过的冻结措辞
      是库表身份的一部分，随迁移可复算。批前离线研究（research/61 判读
      节、edge-ledger E-xx）不翻注册表状态——注册表从 registered/running
      起步，终态自此只经人 CLI。

    SQL 读写归 evaluation（evaluation/hypothesis_registry.py 属主）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hypothesis_registry (
            id INTEGER PRIMARY KEY,
            h_id TEXT NOT NULL UNIQUE,
            family TEXT NOT NULL,
            statement TEXT NOT NULL,
            judgement TEXT NOT NULL,
            data_face TEXT NOT NULL,
            expected_n TEXT NOT NULL,
            ledger_ref TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            first_registered_at TEXT NOT NULL,
            frozen_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('registered', 'running', 'supported', 'refuted')),
            status_actor TEXT NOT NULL,
            status_reason TEXT NOT NULL,
            status_changed_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hypothesis_attempts (
            id INTEGER PRIMARY KEY,
            h_id TEXT NOT NULL REFERENCES hypothesis_registry(h_id),
            window_key TEXT NOT NULL,
            scanner TEXT,
            note TEXT,
            ts TEXT NOT NULL,
            UNIQUE (h_id, window_key)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_hypothesis_attempts
            ON hypothesis_attempts (h_id, id)
        """
    )
    # DELETE 全禁（refuted 留痕不删）；UPDATE 只放行生命周期列——冻结
    # 字段一动即 ABORT，attempt_count 回退即 ABORT（WHEN 触发面=v50
    # RAISE(ABORT) 先例的可变列扩展：status 翻转/attempt 递增是票面
    # 交付，纯全禁表承载不了）。
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS hypothesis_registry_no_delete
        BEFORE DELETE ON hypothesis_registry
        BEGIN SELECT RAISE(ABORT, 'hypothesis_registry is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS hypothesis_registry_frozen_fields
        BEFORE UPDATE ON hypothesis_registry
        WHEN old.h_id != new.h_id OR old.family != new.family
          OR old.statement != new.statement OR old.judgement != new.judgement
          OR old.data_face != new.data_face OR old.expected_n != new.expected_n
          OR old.ledger_ref != new.ledger_ref
          OR old.first_registered_at != new.first_registered_at
          OR old.frozen_at != new.frozen_at
          OR old.attempt_count > new.attempt_count
        BEGIN SELECT RAISE(
            ABORT, 'hypothesis_registry prereg fields are frozen (改预测=新 h_id)'); END
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS hypothesis_attempts_no_{operation.lower()}
            BEFORE {operation} ON hypothesis_attempts
            BEGIN SELECT RAISE(ABORT, 'hypothesis_attempts is append-only'); END
        """)
    # db.utc_now_iso 不可 import（db→migrations 既有方向，不反向成环）
    registered_at = datetime.now(UTC).isoformat(timespec="seconds")
    for (
        h_id,
        statement,
        data_face,
        judgement,
        expected_n,
        ledger_ref,
        status,
    ) in _H1_H8_SEED:
        conn.execute(
            """
            INSERT OR IGNORE INTO hypothesis_registry
                (h_id, family, statement, judgement, data_face, expected_n,
                 ledger_ref, attempt_count, first_registered_at, frozen_at,
                 status, status_actor, status_reason, status_changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, '2026-11-07', ?, 'human:seed',
                    'seed: research/61 §二 首批注册（vision-build 票 02）', ?)
            """,
            (
                h_id,
                h_id,
                statement,
                judgement,
                data_face,
                expected_n,
                ledger_ref,
                registered_at,
                status,
                registered_at,
            ),
        )


def _apply_v52(conn: sqlite3.Connection) -> None:
    """
    v52（vision-build 票 08）：收缩双钟两账（evaluation 域，ADR-0008）。

    - contraction_transitions：收缩级别 transitions 账 append-only
      （v50 version_transitions 同构）——genesis 行=L0（prereg 附录 A：
      现态=最新行；级别变更只能人 CLI，agent 无路径）。相邻一级转移
      谓词在属主函数（evaluation/contraction.py）先验落账。
    - contraction_clock_readings：双钟读数账（CLV 主钟/探索钟）append-only
      ——显式读（人 CLI contraction-read/月读）落账留痕，UNIQUE(clock,
      window_end) 吸收同窗重读（幂等，forecast_scores 吸收键先例）；
      晨检只读不写（晨检红线）。

    SQL 读写归 evaluation（evaluation/contraction.py 属主）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contraction_transitions (
            id INTEGER PRIMARY KEY,
            level TEXT NOT NULL CHECK (level IN ('L0', 'L1', 'L2', 'L3', 'L4')),
            actor TEXT NOT NULL,
            reason TEXT NOT NULL,
            ts TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contraction_clock_readings (
            id INTEGER PRIMARY KEY,
            clock TEXT NOT NULL CHECK (clock IN ('clv_main', 'exploration')),
            window_start TEXT NOT NULL,
            window_end TEXT NOT NULL,
            n INTEGER NOT NULL,
            value REAL NOT NULL,
            se REAL,
            fired INTEGER NOT NULL CHECK (fired IN (0, 1)),
            detail TEXT,
            ts TEXT NOT NULL,
            UNIQUE (clock, window_end)
        )
        """
    )
    for table in ("contraction_transitions", "contraction_clock_readings"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END
            """)
    # genesis 行=L0（db.utc_now_iso 不可 import：db→migrations 方向不反成环）
    conn.execute(
        """
        INSERT OR IGNORE INTO contraction_transitions (id, level, actor, reason, ts)
        VALUES (1, 'L0', 'human:genesis', 'prereg 附录 06 落档 genesis（票 08）', ?)
        """,
        (datetime.now(UTC).isoformat(timespec="seconds"),),
    )


def _apply_v53(conn: sqlite3.Connection) -> None:
    """
    v53（vision-build 票 09）：六轴数据 ② 阵型族条件面 + ④ 底蕴硬层四因子。

    三表（data 域，ADR-0008；SQL 属主 data/formations.py + data/pedigree.py）：

    - formation_family_facet：阵型族 × 赛季 × 教练任期条件面（派生重建面，
      DELETE+INSERT——coach_change_events 先例）。粒度=(season, club_tm_id,
      coach_name, family)，行=n_matches/n_known（该教练该季该队已知阵型场
      数/分母）+ 首末日（PIT 完结判定）。教练指派=manager-of-the-day
      （coach_changes 同语义：date_from 最晚覆盖者）。PIT 契约=读缝只取
      查询时点前已完结格子（不含当场面）。
    - club_pedigree：底蕴硬层四因子（club × season，同样派生重建）——顶级
      联赛连续年限（截至上一赛季，顶级口径=逐国顶级）/ 近 5 季积分百分位
      （前 5 季均值）/ 荣誉计数（两列均 as-of-season：tier1_titles=全史
      总数 − 窗内后置赛季冠军数；major_honours=全史总数 − 窗内决赛年
      y≥起始年+1 的欧战 major 数，减数=MAJOR_HONOURS_WINNERS 受控表，
      时点与 titles 对齐；种子未命中/互撞两列 NULL，F2/F6）/ 升降级频谱
      （观察窗内 tier1 出入计数，纯后视窗）。TM 未解析队的年限/频谱=NULL
      （诚实缺，不当 0 用）。
    - face_derive_state：两面派生现态（face 键 upsert 一行，stats JSON 存
      覆盖报告的丢弃计数——链缺失/未指派等只存在于派发时的口径）。
    """
    # 受控族清单与 data/formations.FAMILIES 同源（迁移不 import data 域，
    # 字面双写；formations 测试钉两者一致）
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS formation_family_facet (
            id INTEGER PRIMARY KEY,
            season TEXT NOT NULL,
            league_fd TEXT,
            league_zh TEXT NOT NULL,
            team_id INTEGER NOT NULL,
            club_tm_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            coach_name TEXT NOT NULL,
            coach_role TEXT NOT NULL CHECK (coach_role IN ('manager', 'caretaker')),
            family TEXT NOT NULL CHECK (family IN (
                '4-4-2', '4-2-3-1', '4-3-3', '4-5-1', '3-5-2', '3-4-3',
                'back-five', 'other')),
            n_matches INTEGER NOT NULL,
            n_known INTEGER NOT NULL,
            first_match_date TEXT NOT NULL,
            last_match_date TEXT NOT NULL,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (season, league_zh, club_tm_id, coach_name, family)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_formation_facet_coach
        ON formation_family_facet (coach_name, season)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS club_pedigree (
            id INTEGER PRIMARY KEY,
            team TEXT NOT NULL,
            season TEXT NOT NULL,
            top_flight_streak INTEGER,
            points_pct_l5 REAL,
            l5_seasons INTEGER NOT NULL,
            -- tier1_titles=as-of-season；major_honours=as-of-season（全史
            -- 总数−窗内决赛年 y≥起始年+1 的 major）；种子未命中/互撞=NULL
            -- 不写假 0
            tier1_titles INTEGER,
            major_honours INTEGER,
            promo_to_tier1 INTEGER,
            releg_from_tier1 INTEGER,
            club_tm_id INTEGER,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (team, season)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS face_derive_state (
            face TEXT PRIMARY KEY,
            rebuilt_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )


def _apply_v54(conn: sqlite3.Connection) -> None:
    """
    v54（vision-build 票 03）：周批 agent 循环三账（evaluation 域，ADR-0008）。

    - llm_proposal_costs：LLM 提案层花费账 append-only（v49/v52 触发器
      先例）——phase=generate（批次级，proposal_id=B-yyyymmdd）|
      critique（逐条提案），票 04 月读月度复核消费。
    - weekly_agent_state：空转守卫水位（face_derive_state 同款 upsert
      表，face='watermark' 一行）——对比上次周拍台账/教训库水位，无新
      发现不烧 LLM（反模式 7 的自然刹车）。
    - exploration_clock_anchor：探索钟锚点一次性钉值账（票 08 留缝：
      EXPLORATION_CLOCK_ANCHOR 常量 None 待周批首跑落值）——id=1 单行
      约束 + append-only 触发器；写口=contraction.ensure_exploration_anchor
      （一次性，幂等重跑不覆盖），周批 flow 第一次真跑时写入当天。

    SQL 读写归 evaluation（evaluation/weekly_agent.py + contraction.py 属主）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS llm_proposal_costs (
            id INTEGER PRIMARY KEY,
            proposal_id TEXT NOT NULL,
            phase TEXT NOT NULL CHECK (phase IN ('generate', 'critique')),
            model TEXT NOT NULL,
            prompt_tokens INTEGER NOT NULL,
            completion_tokens INTEGER NOT NULL,
            cost_cny REAL NOT NULL,
            ts TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_llm_proposal_costs_pid
        ON llm_proposal_costs (proposal_id)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS weekly_agent_state (
            face TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS exploration_clock_anchor (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            anchor_date TEXT NOT NULL,
            actor TEXT NOT NULL,
            ts TEXT NOT NULL
        )
        """
    )
    for table in ("llm_proposal_costs", "exploration_clock_anchor"):
        for operation in ("UPDATE", "DELETE"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END
            """)


def _apply_v55(conn: sqlite3.Connection) -> None:
    """
    v55（vision-build 票 04 缝回填）：四信号重扫唤醒触发史账（evaluation 域）。

    - rescan_signal_events：月读时点信号面评估落账（append-only，v49/v52
      触发器先例）。观测面非决策面：信号触发只告警不自动恢复（prereg
      附录 C），晨检只读红线决定写口=月读（record_rescan_signals）。
    - UNIQUE(signal, period) 吸收同月重跑（报告文件拍次递增不覆盖，但
      信号评估每月一读）；period=yyyy-mm（月读覆盖刚结束的自然月）。
    - signal CHECK 钉死四信号名——B.3 计时器是读数（transitions+本账
      派生），不落本账。

    SQL 读写归 evaluation（evaluation/contraction.py 属主：读口=B.3 到期
    读数/晨检信号面；写口=月读 record_rescan_signals）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rescan_signal_events (
            id INTEGER PRIMARY KEY,
            signal TEXT NOT NULL CHECK (
                signal IN ('odds_psi', 'jc_rules', 'league_mix', 'quarterly_sweep')),
            period TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('ok', 'fired', 'insufficient', 'unwired')),
            detail TEXT NOT NULL,
            evaluated_at TEXT NOT NULL,
            UNIQUE (signal, period)
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS rescan_signal_events_no_{operation.lower()}
            BEFORE {operation} ON rescan_signal_events
            BEGIN SELECT RAISE(ABORT, 'rescan_signal_events is append-only'); END
        """)


def _apply_v56(conn: sqlite3.Connection) -> None:
    """
    v56（vision-build 票 06）：RAG 向量表 rag_embeddings（evaluation 域）。

    通用一张表承载两索引（人裁 3 最小裁：namespace 隔离卫报语料/教训
    条目，不建两表）：embeddings 落**主库**（sqlite），vec 列存 JSON 数组
    文本——FLOAT[] 是 DuckDB 检索侧的物化形态（查询时 CAST vec AS
    FLOAT[N] 再算余弦，人裁 3「DuckDB 纯 SQL list 函数暴力扫」），sqlite
    无原生数组类型，存 JSON 即存 FLOAT[] 的忠实序列化。

    - 主键 (namespace, item_id, model_id)：item_id=卫报文章 sid / 教训
      L-NN；model_id 进主键=**换模型旧向量原地保留**，新旧口径并行可查，
      换模型=重嵌即对新 model_id 重新落行（增量管线幂等）；
    - content_hash=嵌入文本 sha256：增量幂等判据（同 hash 跳过重嵌），
      连同 model_id 落账=**回填可复算**（不变量：模型版本+输入 hash）；
    - dim 冗余落列：检索侧定长 CAST（FLOAT[N]）前的一致性自证。

    SQL 读写归 evaluation（evaluation/rag.py 属主：写口=embed_pending
      增量管线（CLI rag-embed）；读口=DuckDB 余弦检索 search + 晨检
      落后条数（只读红线））。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS rag_embeddings (
            namespace TEXT NOT NULL,
            item_id TEXT NOT NULL,
            model_id TEXT NOT NULL,
            dim INTEGER NOT NULL,
            vec TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            embedded_at TEXT NOT NULL,
            PRIMARY KEY (namespace, item_id, model_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_rag_embeddings_ns_model
            ON rag_embeddings (namespace, model_id)
        """
    )


def _apply_v57(conn: sqlite3.Connection) -> None:
    """
    v57（vision-build 票 07）：影子重训两件。

    forecasts 影子轨道/版本标签 + 触发台账。

    - forecasts 重建（v46 DROP+RENAME 先例，守卫=strategy_version_id 列已
      在即跳过=重入幂等）：
      * track CHECK 增 'shadow'——challenger 双算行专轨。消费端不变量：
        所有既有读口按 track 取数（ml=champion 生产轨），影子行对下注/评分
        面天然不可见（latest_forecast_asof 等 track='ml' 过滤）；
        model_version_counts（月读③消费缝）不限 track，两版本可数。
      * UNIQUE (fixture_id, content_hash) → (fixture_id, track, content_hash)：
        同 payload 双轨并存（challenger 与 champion 输出一致时不被吸收，
        双算可比性前提）；同轨同内容仍吸收（ml 幂等重跑语义不变）。
      * 增 strategy_version_id（逻辑外键→strategy_versions，NULL=票 07 前
        史行/生产 ml 轨，不回溯打标——champion 行不动）。
    - shadow_retrain_events：触发台账 append-only（v49/v52 触发器先例）。
      reason=触发因（drift|monthly）、outcome=处置（registered/no_change/
      no_live_champion/no_traffic/skipped_contraction）。幂等吸收两键：
      版本行 UNIQUE(period, reason, challenger_version_id)；skip 行（无
      版本）部分唯一索引 UNIQUE(period, reason, outcome)——同月同因重跑
      零新行。

    SQL 读写归 evaluation（evaluation/shadow.py 属主）；forecasts 改动归
    modelling（modelling/forecast.py 属主，重建只发生在迁移）。
    """
    if not _column_exists(conn, "forecasts", "strategy_version_id"):
        conn.execute(
            """
            CREATE TABLE forecasts_v57 (
                id INTEGER PRIMARY KEY,
                fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
                track TEXT NOT NULL CHECK (track IN ('ml', 'llm', 'fused', 'shadow')),
                model_version TEXT NOT NULL,
                issued_at TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                payload TEXT NOT NULL,
                strategy_version_id INTEGER REFERENCES strategy_versions(id),
                UNIQUE (fixture_id, track, content_hash)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO forecasts_v57
                (id, fixture_id, track, model_version, issued_at, content_hash,
                 payload, strategy_version_id)
            SELECT id, fixture_id, track, model_version, issued_at, content_hash,
                   payload, NULL
            FROM forecasts
            """
        )
        conn.execute("DROP TABLE forecasts")
        conn.execute("ALTER TABLE forecasts_v57 RENAME TO forecasts")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shadow_retrain_events (
            id INTEGER PRIMARY KEY,
            period TEXT NOT NULL,
            reason TEXT NOT NULL CHECK (reason IN ('drift', 'monthly')),
            outcome TEXT NOT NULL CHECK (outcome IN (
                'registered', 'no_change', 'no_live_champion', 'no_traffic',
                'skipped_contraction')),
            challenger_version_id INTEGER REFERENCES strategy_versions(id),
            drift_detail TEXT,
            detail TEXT NOT NULL,
            ts TEXT NOT NULL,
            UNIQUE (period, reason, challenger_version_id)
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS ix_shadow_retrain_skip_absorb
            ON shadow_retrain_events (period, reason, outcome)
            WHERE challenger_version_id IS NULL
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS shadow_retrain_events_no_{operation.lower()}
            BEFORE {operation} ON shadow_retrain_events
            BEGIN SELECT RAISE(ABORT, 'shadow_retrain_events is append-only'); END
        """)


def _apply_v58(conn: sqlite3.Connection) -> None:
    """
    v58（vision-build 票 11）：challenger 质量门两表（evaluation 域）。

    - quality_gate_specs：**prereg 冻结面**——challenger 注册时冻结门指标
      名+阈值+评估窗（人裁 7② 不变量：门指标注册时冻结不得事后改）。
      UNIQUE(challenger_version_id)+INSERT OR IGNORE=首写恒胜；append-only
      触发器拒绝改写（v49/v57 先例）。
    - quality_gate_events：门评估账 append-only——每跑一次 champion vs
      challenger 校准对比落一行（数字全入行=可复算）；UNIQUE(challenger,
      champion_run, challenger_run) 吸收同 run 对重跑。champion/challenger
      run_id 是**研究库** backtest_runs 的逻辑外键（跨库不可 FK，回放窗
      评估只读研究库——票 07② 分库先例）。

    SQL 读写归 evaluation（evaluation/quality_gate.py 属主：写口=freeze_
    gate_spec 注册拍 + evaluate_quality_gate CLI；读口=晨检 26 项连续门挂
    告警 + 月读⑤ 门挂分布 + promote 硬门查账）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quality_gate_specs (
            id INTEGER PRIMARY KEY,
            challenger_version_id INTEGER NOT NULL REFERENCES strategy_versions(id),
            metric_name TEXT NOT NULL,
            alpha REAL NOT NULL,
            min_paired INTEGER NOT NULL,
            window_era TEXT NOT NULL,
            frozen_at TEXT NOT NULL,
            UNIQUE (challenger_version_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quality_gate_events (
            id INTEGER PRIMARY KEY,
            challenger_version_id INTEGER NOT NULL REFERENCES strategy_versions(id),
            champion_version_id INTEGER REFERENCES strategy_versions(id),
            metric_name TEXT NOT NULL,
            champion_run_id INTEGER NOT NULL,
            challenger_run_id INTEGER NOT NULL,
            window_era TEXT NOT NULL,
            n_paired INTEGER NOT NULL,
            metric_champion REAL,
            metric_challenger REAL,
            diff REAL,
            dm_stat REAL,
            p_one_sided REAL,
            passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
            hang_reason TEXT NOT NULL,
            detail TEXT NOT NULL,
            ts TEXT NOT NULL,
            UNIQUE (challenger_version_id, champion_run_id, challenger_run_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_quality_gate_events_ts
            ON quality_gate_events (ts)
        """
    )
    for operation in ("UPDATE", "DELETE"):
        for table in ("quality_gate_specs", "quality_gate_events"):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                BEFORE {operation} ON {table}
                BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END
            """)


def _apply_v59(conn: sqlite3.Connection) -> None:
    """
    v59（vision-build 票 11 correctness F4）：门账补覆盖率三列。

    quality_gate_events 增 n_champion_window / n_challenger_window /
    paired_ratio（均可空：insufficient 行与 v58 存量行无值）。动机：challenger
    只覆盖 champion 窗内小切片（如重训联赛池缩水 220/5000）时，门在 4%
    切片上的判定不可外推——行数与覆盖率必须入账可见，覆盖率 < 阈值
    （GATE_MIN_PAIRED_RATIO=0.5，代码常数）挂 coverage_asymmetry。
    ALTER 幂等守卫（_column_exists 先例，v47 同款）。
    """
    for column, ddl in (
        ("n_champion_window", "INTEGER"),
        ("n_challenger_window", "INTEGER"),
        ("paired_ratio", "REAL"),
    ):
        if not _column_exists(conn, "quality_gate_events", column):
            conn.execute(f"ALTER TABLE quality_gate_events ADD COLUMN {column} {ddl}")


def _apply_v60(conn: sqlite3.Connection) -> None:
    """
    v60（mining-loop 票 05）：formation_family_facet.team_id 放开 NOT NULL。

    历史回填链（universe 中文名 → elo 桥 → hist 英文名 → TM club）不经过
    运行面 fixtures——历史行没有运行面 team 锚，team_id=NULL 是事实不是缺
    （读缝 coach_family_prior 键=coach×season，不消费 team_id）。SQLite 无
    ALTER COLUMN，走建新表→搬行→换名重建（事务内原子，id 保留）。
    """
    conn.execute(
        """
        CREATE TABLE formation_family_facet_v60 (
            id INTEGER PRIMARY KEY,
            season TEXT NOT NULL,
            league_fd TEXT,
            league_zh TEXT NOT NULL,
            team_id INTEGER,
            club_tm_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            coach_name TEXT NOT NULL,
            coach_role TEXT NOT NULL CHECK (coach_role IN ('manager', 'caretaker')),
            family TEXT NOT NULL CHECK (family IN (
                '4-4-2', '4-2-3-1', '4-3-3', '4-5-1', '3-5-2', '3-4-3',
                'back-five', 'other')),
            n_matches INTEGER NOT NULL,
            n_known INTEGER NOT NULL,
            first_match_date TEXT NOT NULL,
            last_match_date TEXT NOT NULL,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (season, league_zh, club_tm_id, coach_name, family)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO formation_family_facet_v60
            (id, season, league_fd, league_zh, team_id, club_tm_id, club_name,
             coach_name, coach_role, family, n_matches, n_known,
             first_match_date, last_match_date, rebuilt_at)
        SELECT id, season, league_fd, league_zh, team_id, club_tm_id, club_name,
               coach_name, coach_role, family, n_matches, n_known,
               first_match_date, last_match_date, rebuilt_at
        FROM formation_family_facet
        """
    )
    conn.execute("DROP TABLE formation_family_facet")
    conn.execute(
        "ALTER TABLE formation_family_facet_v60 RENAME TO formation_family_facet"
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_formation_facet_coach
        ON formation_family_facet (coach_name, season)
        """
    )


def _apply_v61(conn: sqlite3.Connection) -> None:
    """
    v61（mining-loop 票 09）：源T 任期/队籍 silver 两表（spec-srct-cutover）。

    - srct_coach_tenures：coach_career 语料解析出的教练任期行（coachCount
      竞赛分行已折总分行；coach_id=canonical playerInfo id（钉①），coach_key
      =英文名优先、缺则 id 串（钉②））。消费方=任期/队籍读缝（票 10 切换
      对象，现缝读 tm_coach_tenures）；
    - srct_club_seasons：matchResult 逐季球队枚举（队籍按构造完整——踢过
      该季联赛的队必然在枚举里，无 TM 现役名单快照缺口）。

    派生面纪律：表内容由 data/srct_tenure_silver.rebuild 全量重建
    （DELETE+INSERT 一事务，幂等），采集永不直写。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS srct_coach_tenures (
            id INTEGER PRIMARY KEY,
            coach_id INTEGER NOT NULL,
            coach_key TEXT NOT NULL,
            coach_name_cn TEXT,
            coach_name_tw TEXT,
            coach_name_en TEXT,
            team_id INTEGER NOT NULL,
            team_name_cn TEXT NOT NULL,
            team_name_en TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT,
            role TEXT,
            games INTEGER,
            wins INTEGER,
            draws INTEGER,
            losses INTEGER,
            parse_version TEXT NOT NULL,
            materialized_at TEXT NOT NULL,
            UNIQUE (coach_id, team_id, date_from)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_srct_coach_tenures_team
        ON srct_coach_tenures (team_id, date_from)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_srct_coach_tenures_key
        ON srct_coach_tenures (coach_key)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS srct_club_seasons (
            league_id INTEGER NOT NULL,
            season TEXT NOT NULL,
            team_id INTEGER NOT NULL,
            team_name_cn TEXT NOT NULL,
            team_name_tw TEXT NOT NULL,
            team_name_en TEXT NOT NULL,
            league_name_cn TEXT NOT NULL,
            league_name_en TEXT NOT NULL,
            source_key TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            materialized_at TEXT NOT NULL,
            UNIQUE (league_id, season, team_id)
        )
        """
    )


def _apply_v62(conn: sqlite3.Connection) -> None:
    """
    v62（mining-loop 票 10，spec-srct-cutover）：facet 身份键全切源T。

    formation_family_facet 换键重建（v60 先例：建新表→弃旧行→换名，SQLite
    无 ALTER COLUMN）：club_tm_id→club_srct_id（源T team_id）、coach_name→
    coach_key（源T 英文名优先键）。**单一键空间，无双键兼容列**（spec 人裁
    缝策略：不建身份兼容层）。TM 键旧行（全表）在迁移内整表弃——迁移不
    import data 域做键翻译，行由 ``six-axes-derive`` 全量重派（差分写诚实
    报 preserved=0/inserted=N；迁移前主库快照=运维步回滚锚，票面纪律）。
    team_id 列保留 v60 nullable 语义（链接链 fd 锚，历史行 NULL 是事实）。
    """
    # 受控族清单与 data/formations.FAMILIES 同源（迁移不 import data 域，
    # 字面双写；formations 测试钉两者一致——v53 纪律沿用）
    conn.execute(
        """
        CREATE TABLE formation_family_facet_v62 (
            id INTEGER PRIMARY KEY,
            season TEXT NOT NULL,
            league_fd TEXT,
            league_zh TEXT NOT NULL,
            team_id INTEGER,
            club_srct_id INTEGER NOT NULL,
            club_name TEXT NOT NULL,
            coach_key TEXT NOT NULL,
            coach_role TEXT NOT NULL CHECK (coach_role IN ('manager', 'caretaker')),
            family TEXT NOT NULL CHECK (family IN (
                '4-4-2', '4-2-3-1', '4-3-3', '4-5-1', '3-5-2', '3-4-3',
                'back-five', 'other')),
            n_matches INTEGER NOT NULL,
            n_known INTEGER NOT NULL,
            first_match_date TEXT NOT NULL,
            last_match_date TEXT NOT NULL,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (season, league_zh, club_srct_id, coach_key, family)
        )
        """
    )
    conn.execute("DROP TABLE formation_family_facet")
    conn.execute(
        "ALTER TABLE formation_family_facet_v62 RENAME TO formation_family_facet"
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_formation_facet_coach
        ON formation_family_facet (coach_key, season)
        """
    )


def _apply_v63(conn: sqlite3.Connection) -> None:
    """
    v63（edge-deep 票 12 / E-48 H13 先行）：赛前积分榜派生表。

    ``prematch_standings``（data 域归属，ADR-0008）：per (sid, team) 长表，
    dead rubber 战意轴的读数底座（票 29 设计稿）。特征值=fixture_universe
    已结算赛果的确定性重建（构造性 PIT，永不前视）；match_analysis 快照
    仅作构建期 cross-validation（逐格一致率 ≥0.90，fail→quarantine 记
    face_derive_state）；observed_at 不作准入键、快照抓取时刻随行仅作
    audit trail（snapshot_observed_at 列）。

    派生面纪律：表内容由 data/prematch_standings.rebuild 全量重建
    （DELETE+INSERT 一事务，幂等；v61 srct_tenure_silver 先例），采集
    永不直写。team_id=srct 同站折（srct_club_seasons 队籍面覆盖域，非 GB
    联赛诚实 NULL）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS prematch_standings (
            sid TEXT NOT NULL,
            league TEXT NOT NULL,
            season TEXT NOT NULL,
            kickoff TEXT NOT NULL,
            team_id INTEGER,
            team_name TEXT NOT NULL,
            pts_home_pre INTEGER NOT NULL,
            pts_away_pre INTEGER NOT NULL,
            pts_total_pre INTEGER NOT NULL,
            played_pre INTEGER NOT NULL,
            matchday_index INTEGER NOT NULL,
            rank_total_pre INTEGER NOT NULL,
            tie_flag INTEGER NOT NULL,
            snapshot_observed_at TEXT,
            rebuilt_at TEXT NOT NULL,
            UNIQUE (sid, team_name)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_prematch_standings_cell
        ON prematch_standings (league, season, matchday_index)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_prematch_standings_season_team
        ON prematch_standings (season, team_name)
        """
    )


def _apply_v64(conn: sqlite3.Connection) -> None:
    """
    v64（hhad-impl I-02）：hist_matches 每商亚盘开/收 16 列。

    spec=docs/plans/hhad-model-20261115/spec.md §3 P0 #3——Pinnacle 收盘
    （pinn_ahc_*）为 sharp supremacy 锚首选，B365/Max/BFE 顺带；覆盖
    2019/20 起约 27.7k 场（老季缺列→NULL），追加列不改既有行、重导幂等
    回填（v20 同型）。列清单单一事实源=HIST_PERBOOK_AH_COLUMNS
    （data/results upsert 同源消费防漂移）；列存在守卫=重入幂等
    （v31 W1 同款）。pinn_* 当季降级标注见常量注释。
    """
    for column, kind in HIST_PERBOOK_AH_COLUMNS:
        if not _column_exists(conn, "hist_matches", column):
            conn.execute(f"ALTER TABLE hist_matches ADD COLUMN {column} {kind}")


#: srct-identity-repair 批 0 止损种子（audit-official L91-93 坐实的错绑）：
#: 官方 2042923（fixture 722，摩纳哥 vs 欧塞尔）冷启动时间窗 join 挂上了
#: PropLine 683463（朗斯 vs 图卢兹）。正确候选 683467 待双侧重验（批 1），
#: 重验通过前不得自动重绑。
_STOPLOSS_SEEDS: tuple[tuple[str, int, str, int, str, str, str, str], ...] = (
    (
        "propline_binding",
        722,
        "683463",
        0,
        "",
        "",
        "错绑:683463=朗斯场,本场为摩纳哥vs欧塞尔(JC 2042923);683467待双侧重验",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
    ),
    (
        "quote_source",
        722,
        "",
        0,
        "",
        "propline:pinnacle",
        "683463 错绑下写入的快照整体不可消费;正确重绑后的新行须另行处置",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
    ),
    (
        "alias",
        0,
        "",
        129,
        "Racing Club de Lens",
        "propline",
        "错绑学出的污染别名(129=摩纳哥)",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
    ),
    (
        "alias",
        0,
        "",
        402,
        "Toulouse FC",
        "propline",
        "错绑学出的污染别名(402=欧塞尔)",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
    ),
    (
        "propline_binding",
        722,
        "683467",
        0,
        "",
        "",
        "正确候选(AS Monaco-AJ Auxerre):冷启动join禁自动绑,批1双侧重验后显式绑定",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
    ),
)


def _apply_v65(conn: sqlite3.Connection) -> None:
    """
    v65（srct-identity-repair 批 0）：身份不可用名单 identity_exclusions + 止损解绑。

    spec=docs/plans/srct-identity-repair-20261121/spec.md §二 批 0——已证
    错误绑定/别名经排除关系退出读取资格（行保留、append-only，v24
    admin_match_exclusions 同型）。三类 kind：``propline_binding``
    (fixture_id,event_id) 禁 join 重绑；``alias`` (team_id,alias,source)
    退出全部别名读口；``quote_source`` (fixture_id,source) 退出报价消费。
    读口守卫=modelling/team_align + data/quote_evidence + ingest/propline。

    止损 UPDATE：解绑 fixture 722 的 683463（守卫双条件=生产行原状，其它
    库 no-op；fixtures 非 append-only 表，改列即去除读取资格）。哨兵
    采集面靠解绑+join 守卫双闸停止新增错价。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS identity_exclusions (
            id INTEGER PRIMARY KEY,
            created_at TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('propline_binding', 'alias', 'quote_source')),
            fixture_id INTEGER NOT NULL DEFAULT 0,
            event_id TEXT NOT NULL DEFAULT '',
            team_id INTEGER NOT NULL DEFAULT 0,
            alias TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            UNIQUE (kind, fixture_id, event_id, team_id, alias, source)
        )
        """
    )
    conn.executemany(
        """
        INSERT OR IGNORE INTO identity_exclusions
            (kind, fixture_id, event_id, team_id, alias, source, reason,
             evidence_ref, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?,
                strftime('%Y-%m-%dT%H:%M:%S', 'now'))
        """,
        _STOPLOSS_SEEDS,
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS identity_exclusions_no_update
            BEFORE UPDATE ON identity_exclusions
            BEGIN SELECT RAISE(ABORT, 'identity_exclusions is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS identity_exclusions_no_delete
            BEFORE DELETE ON identity_exclusions
            BEGIN SELECT RAISE(ABORT, 'identity_exclusions is append-only'); END
        """
    )
    conn.execute(
        """
        UPDATE fixtures SET propline_event_id = NULL, propline_sport_key = NULL
        WHERE id = 722 AND propline_event_id = '683463'
        """
    )


def _apply_v66(conn: sqlite3.Connection) -> None:
    """
    v66（srct-identity-repair 批 1）：PropLine 显式验证绑定审计账。

    ``propline_verified_binds`` = 批 1 重验通道（``ingest/propline.py
    verify_event_pair/bind_verified``）的绑定审计行——fixture↔event 双侧
    队名+开球窗三关全过的人裁级动作落账，evidence JSON 带归档 raw 证据
    （观测数/首末观测时刻）。append-only（quote_observations 同型触发器）：
    绑定修订只追加新行。SQL 属主=data/ingest/propline.py，此处只 DDL
    （infra 例外同 v65）。注意：identity_exclusions 的
    (722,'683467') propline_binding 排除**不因显式绑定移除**——自动
    join 永久禁、显式通道单点放行（批 0 止损口径不松）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS propline_verified_binds (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            event_id TEXT NOT NULL,
            sport_key TEXT NOT NULL,
            verified_at TEXT NOT NULL,
            evidence TEXT NOT NULL,
            UNIQUE (fixture_id, event_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS propline_verified_binds_no_update
                BEFORE UPDATE ON propline_verified_binds
                BEGIN SELECT RAISE(ABORT, 'propline_verified_binds is append-only'); END
        """
    )
    conn.execute(
        """
        CREATE TRIGGER IF NOT EXISTS propline_verified_binds_no_delete
                BEFORE DELETE ON propline_verified_binds
                BEGIN SELECT RAISE(ABORT, 'propline_verified_binds is append-only'); END
        """
    )


def _apply_v67(conn: sqlite3.Connection) -> None:
    """
    v67（srct-identity-repair 批 1）：补种批 0 第五行排除（数据修复）。

    批 0 评审修复曾把 (722,'683467') propline_binding 种子**追加进已应用
    的 v65**——新鲜库全量迁移看得见、生产库 v65 早已跑过永不重跑，主库
    因此缺行（「已应用迁移永不再编辑」教训 2026-11-06 的再实证）。本批
    双侧重验通过并显式绑定 722→683467 后该对的正确姿态不变：自动 join
    永禁该对（join 冷启动时间窗对同刻两场法甲无法分辨），显式通道单点
    放行。故此处 INSERT OR IGNORE 补种（理由同步批 1 终态）。
    """
    conn.execute(
        """
        INSERT OR IGNORE INTO identity_exclusions
            (kind, fixture_id, event_id, team_id, alias, source, reason,
             evidence_ref, created_at)
        VALUES ('propline_binding', 722, '683467', 0, '', '',
                '批1双侧重验通过并显式绑定;排除行保留=join自动绑永禁该对',
                'docs/plans/srct-identity-repair-20261121/batch-1-report.md',
                strftime('%Y-%m-%dT%H:%M:%S', 'now'))
        """
    )


def _apply_v68(conn: sqlite3.Connection) -> None:
    """
    v68（srct-identity-repair 批 2）：pool_states 开奖时刻日精度诚实化。

    官方 ``lotteryDrawTime`` 只有日精度（htft6 3,629 期实测全为 10 字符
    日期），旧导入器按北京 00:00 展开 UTC——533 期的伪 published_at 严格
    早于销售截止，按字段过滤会让期后派彩混进赛前样本。本迁移：加
    ``published_date``（北京日历日）列 + 一次性治愈存量 CST 零点行
    （published_at 置 NULL、日期移入 published_date）。新增行走解析器
    ``_cst_publish_date_or_utc``（日精度不再造时刻）。
    """
    conn.execute("ALTER TABLE pool_states ADD COLUMN published_date TEXT")
    conn.execute(
        """
        UPDATE pool_states
        SET published_date = strftime('%Y-%m-%d', published_at, '+8 hours'),
            published_at = NULL
        WHERE published_at LIKE '%T16:00:00%'
        """
    )


def _apply_v69(conn: sqlite3.Connection) -> None:
    """
    v69（srct-identity-repair 批 2）：彩池状态隔离登记表。

    ``pool_state_quarantine`` = 期级"官方数值待核/不可信"登记（spec 批 2
    「无法取得原证则隔离」的机器可读落点；GOALS4 22 期错键行治愈通道
    使用）。当前态登记（UNIQUE 市场期号）：reason/detail 描述隔离因，
    ``resolved_at`` 留复核后解除的记录位（不直接关闭——取得原证治愈后
    写解除，隔离史保留）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pool_state_quarantine (
            id INTEGER PRIMARY KEY,
            market_code TEXT NOT NULL,
            period_no TEXT NOT NULL,
            reason TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            UNIQUE (market_code, period_no)
        )
        """
    )


def _apply_v70(conn: sqlite3.Connection) -> None:
    """
    v70（srct-identity-repair 批 3）：哨兵行级隔离 + fixture 级阻断的定点解除。

    批 0 把 (722, propline:pinnacle) 整对挡在哨兵读口与写口外（错绑事件
    683463 写入的 45 观测/135 价）。批 1 双侧重验通过并显式绑定正确事件
    683467 后，整对阻断会把正确重绑的新行一并挡死——本迁移把阻断收窄为
    快照行级：

    - ``quote_snapshot_exclusions``：错价行级隔离登记。种子=应用时刻
      (722, 'propline:pinnacle') 名下全部既有快照行（v65 写口闸关闭后该
      集合冻结——批 0 台账 135 价对平）。append-only 触发器与
      identity_exclusions 同款。
    - ``quote_source_rescinds``：fixture 级 quote_source 阻断的定点解除
      登记（presence = 该对改走行级隔离；identity_exclusions 原行
      append-only 保留不删——阻断史与解除史并读）。正确重绑（683467）
      的归档回填行拿新 id，天然在隔离集之外。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quote_snapshot_exclusions (
            id INTEGER PRIMARY KEY,
            snapshot_id INTEGER NOT NULL,
            fixture_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (snapshot_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quote_source_rescinds (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (fixture_id, source)
        )
        """
    )
    # 同表 append-only 触发器（identity_exclusions 同款纪律）
    for table in ("quote_snapshot_exclusions", "quote_source_rescinds"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS {table}_no_update
            BEFORE UPDATE ON {table} BEGIN SELECT RAISE(ABORT, 'append-only');
            END
            """
        )
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS {table}_no_delete
            BEFORE DELETE ON {table} BEGIN SELECT RAISE(ABORT, 'append-only');
            END
            """
        )
    # 种子：错绑时代快照行全量入隔离（幂等 INSERT OR IGNORE）；解除登记
    # （created_at=库内 strftime('now')——db.utc_now_iso 不可反向 import）
    snap_rows = conn.execute(
        """
        SELECT id FROM odds_snapshots
        WHERE fixture_id = 722 AND source = 'propline:pinnacle'
        """
    ).fetchall()
    conn.executemany(
        """
        INSERT OR IGNORE INTO quote_snapshot_exclusions
            (snapshot_id, fixture_id, source, reason, evidence_ref, created_at)
        VALUES (?, 722, 'propline:pinnacle', 'wrong_event_683463',
                'batch-0-ledger', strftime('%Y-%m-%dT%H:%M:%S', 'now'))
        """,
        [(int(r[0]),) for r in snap_rows],
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO quote_source_rescinds
            (fixture_id, source, reason, evidence_ref, created_at)
        VALUES (722, 'propline:pinnacle', 'row_scoped_isolation_683467_verified',
                'propline_verified_binds', strftime('%Y-%m-%dT%H:%M:%S', 'now'))
        """
    )


def _apply_v71(conn: sqlite3.Connection) -> None:
    """
    v71（srct-identity-repair 批 3）：v70 表形修正（行级隔离键=快照行）。

    生产库在批 3 开发中途应用过 v70 的首版形态（键=observation_id 的
    ``quote_observation_exclusions``），随后代码把键修为快照行
    （``quote_snapshot_exclusions``）——已应用迁移永不回改（V1 release
    板 v38 教训），本迁移就地补齐：新表缺席则建（fresh 库 v70 已建则
    CREATE IF NOT EXISTS 跳过）；首版表在列则把 45 观测种子映射成快照行
    种子并移除首版表（同事实登记的改名收口，非数据删除）。join 须排除
    回填行（meta 标记）——错绑观测与验证事件可能共享同一 observation
    （同拍 raw 含全场事件），correctness F2：无排除项时中间态恢复库会把
    正确回填行误扫进 append-only 隔离表（不可逆）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quote_snapshot_exclusions (
            id INTEGER PRIMARY KEY,
            snapshot_id INTEGER NOT NULL,
            fixture_id INTEGER NOT NULL,
            source TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (snapshot_id)
        )
        """
    )
    for trigger in ("no_update", "no_delete"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS quote_snapshot_exclusions_{trigger}
            BEFORE {trigger.split("_")[1].upper()} ON quote_snapshot_exclusions
            BEGIN SELECT RAISE(ABORT, 'append-only'); END
            """
        )
    first_shape = conn.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='quote_observation_exclusions'
        """
    ).fetchone()
    if first_shape is not None:
        conn.execute(
            """
            INSERT OR IGNORE INTO quote_snapshot_exclusions
                (snapshot_id, fixture_id, source, reason, evidence_ref, created_at)
            SELECT s.id, o.fixture_id, o.source, o.reason, o.evidence_ref,
                   strftime('%Y-%m-%dT%H:%M:%S', 'now')
            FROM quote_observation_exclusions o
            JOIN odds_snapshots s
              ON s.observation_id = o.observation_id
             AND s.fixture_id = o.fixture_id AND s.source = o.source
             AND (s.meta IS NULL OR s.meta NOT LIKE '%srct-identity-batch3%')
            """
        )
        conn.execute("DROP TABLE quote_observation_exclusions")


def _apply_v72(conn: sqlite3.Connection) -> None:
    """
    v72（srct-identity-repair 批 4）：source_coverage 状态词表扩 ``source_offline``。

    Understat 源站维护页（2026-11-02 起，批 4 活体诊断）是外部缺档而非
    客户端失败——与 fetch_failed 分立记账。SQLite CHECK 不可 ALTER，表
    重建搬迁（v14 原建面 DDL 不改，fresh 库 v14→v72 顺序执行到位）。
    生产库现存面是 v14 前窄形（无 ``league_name`` 列，v14 CREATE IF NOT
    EXISTS 跳过未补）——搬迁按现存列形适配（窄形 league_name 落 NULL）。
    """
    conn.execute("DROP TABLE IF EXISTS source_coverage_v72")  # 失败重试残表清场
    conn.execute(
        """
        CREATE TABLE source_coverage_v72 (
            id INTEGER PRIMARY KEY,
            source TEXT NOT NULL,
            coverage_date TEXT NOT NULL,
            league_key TEXT NOT NULL DEFAULT '',
            league_name TEXT,
            match_count INTEGER NOT NULL DEFAULT 0,
            coverage_status TEXT NOT NULL
                CHECK (
                    coverage_status IN
                        ('covered', 'fetched_empty', 'fetch_failed', 'not_covered',
                         'source_offline')
                ),
            observed_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (source, coverage_date, league_key)
        )
        """
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(source_coverage)")}
    league_name = "league_name" if "league_name" in columns else "NULL AS league_name"
    conn.execute(
        f"""
        INSERT INTO source_coverage_v72
            (id, source, coverage_date, league_key, league_name, match_count,
             coverage_status, observed_at, created_at, updated_at)
        SELECT id, source, coverage_date, league_key, {league_name}, match_count,
               coverage_status, observed_at, created_at, updated_at
        FROM source_coverage
        """  # noqa: S608 — 列名来自 PRAGMA 白名单适配（非用户输入）
    )
    conn.execute("DROP TABLE source_coverage")
    conn.execute("ALTER TABLE source_coverage_v72 RENAME TO source_coverage")


def _apply_v77(conn: sqlite3.Connection) -> None:
    """
    v77（quant-data-repair 票 03 第三批 C4）：同拍确认关联与过关公式表。

    - ``parlay_formula_tables``：过关公式表按内容哈希存一份（载荷级静态规则，
      不逐行重复）；
    - ``quote_confirmations``：每次成功观测对一场次的同拍确认（价块源自报
      时刻、玩法级开关、销售态、引用公式表哈希），append-only 证据表，
      自然键 ``(observation_id, fixture_id, match_id)``。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS parlay_formula_tables (
            formulas_sha256 TEXT PRIMARY KEY,
            formulas TEXT NOT NULL,
            first_observation_id INTEGER REFERENCES quote_observations(id),
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS quote_confirmations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            observation_id INTEGER NOT NULL REFERENCES quote_observations(id),
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            match_id TEXT NOT NULL,
            business_date TEXT NOT NULL,
            sale_state TEXT NOT NULL,
            blocks TEXT NOT NULL,
            switches TEXT,
            formulas_sha256 TEXT REFERENCES parlay_formula_tables(formulas_sha256),
            created_at TEXT NOT NULL,
            UNIQUE (observation_id, fixture_id, match_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_quote_confirmations_fixture_obs
        ON quote_confirmations (fixture_id, observation_id)
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS quote_confirmations_no_{trigger.lower()}
            BEFORE {trigger} ON quote_confirmations
            BEGIN SELECT RAISE(ABORT, 'quote_confirmations is append-only'); END
            """
        )


def _apply_v78(conn: sqlite3.Connection) -> None:
    """
    v78（quant-data-repair-20261128 票 05）：开奖源发布时刻的精度与证据引用。

    - ``draw_results.published_precision``：``published_at`` 的精度（second/minute/
      day），或 ``local_first_seen_only``=源发布时刻无法核定、只有本机首见
      （``first_seen_at``）可用。NULL=尚未核定。
    - ``draw_results.publish_evidence``：证据引用（JSON）——官方侧最早一致终态观测、
      最早派彩观测、含官方开奖的 SP 历史原件及其抓取时刻、源T 日页最早一版
      「完」。属于现行版本：更正时置空，待 ``draw-results-publish-time --apply``
      重放重取。

    只加列不回填：回填是对归档原件的只读提取（CLI ``--apply``），与迁移分开执行。
    """
    for column in ("published_precision", "publish_evidence"):
        if not _column_exists(conn, "draw_results", column):
            conn.execute(f"ALTER TABLE draw_results ADD COLUMN {column} TEXT")


def _apply_v79(conn: sqlite3.Connection) -> None:
    """
    v79（W0-2 裁决 D-1）：常开单机双通道运维告警事件账 ``ops_alert_events``。

    记录 macOS 系统通知与 SMTP 邮件的每次告警/恢复投递结果与故障指纹，
    支撑冷却去重、恢复通知及后续 `/ops` 哨兵台只读展示。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ops_alert_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('alert', 'recovery')),
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            macos_delivery TEXT NOT NULL,
            email_delivery TEXT NOT NULL,
            detail TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_ops_alert_events_fp_id
        ON ops_alert_events (fingerprint, id)
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS ops_alert_events_no_{trigger.lower()}
            BEFORE {trigger} ON ops_alert_events
            BEGIN SELECT RAISE(ABORT, 'ops_alert_events is append-only'); END
            """
        )


def _apply_v80(conn: sqlite3.Connection) -> None:
    """
    v80（W0-3 Bug 2）：``bets.decision_stage`` 解耦自动锁单纸面注与真金回录。

    - ``draft``: 未购草稿/手工建议（不进正式分母、不碰 Bankroll）；
    - ``locked_paper``: 已锁正式纸面注（含 ``auto-v2`` 自动纸面与回录纸面注），
      进入 CLV / ``/api/v1/validation`` / summary 正式分母，严守零 Bankroll 影响；
    - ``purchased_live``: 已购真金票（唯一影响 Bankroll 的阶段）。
    """
    if not _column_exists(conn, "bets", "decision_stage"):
        conn.execute(
            """
            ALTER TABLE bets ADD COLUMN decision_stage TEXT NOT NULL DEFAULT 'draft'
                CHECK (decision_stage IN ('draft', 'locked_paper', 'purchased_live'))
            """
        )
    conn.execute(
        """
        UPDATE bets SET decision_stage = 'purchased_live'
        WHERE mode = 'live' AND purchased = 1 AND decision_stage = 'draft'
        """
    )
    conn.execute(
        """
        UPDATE bets SET decision_stage = 'locked_paper'
        WHERE mode = 'paper'
          AND (
              purchased = 1
              OR (price_source = 'system_paper' AND strategy_version = 'auto-v2')
          )
          AND decision_stage = 'draft'
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_bets_decision_stage_status
        ON bets (decision_stage, status)
        """
    )


def _apply_v76(conn: sqlite3.Connection) -> None:
    """
    v76（quant-data-repair-20261128 票 06）：旧收盘行的首次写入时刻回填。

    v75 起源T 收盘首次写入时落 ``frozen_decisions.close_reconciled_at``；v75 之前
    已写入的行没有这一时刻，不进任何日账窗口——上线当日的收盘消费门有盲区
    （对抗性审查）。回填取 ``reconciled_at``：最近一次对账触碰 ≥ 首写时刻，是
    首写的**上界**。旧行从此按上界进窗受核，而不是被漏掉；此后再被结算触碰只刷
    ``reconciled_at``，不动它。
    """
    conn.execute(
        " ".join(
            (
                "UPDATE frozen_decisions SET close_reconciled_at = reconciled_at",
                "WHERE p_sharp_close IS NOT NULL AND close_reconciled_at IS NULL",
                "AND reconciled_at IS NOT NULL",
            )
        )
    )


def _apply_v75(conn: sqlite3.Connection) -> None:
    """
    v75（quant-data-repair-20261128 票 01/02）：读到的证据版本随记录落账。

    - ``draw_results.first_seen_at``：本机首见。``created_at`` 在更正时被改写成
      更正时刻，首见随之丢失——标签按训练截止选「当时已知版本」要靠它。回填只
      认有据可查的：有修订的行取首条修订 ``previous`` 里的 ``created_at``，其余
      =当前 ``created_at``。
    - ``frozen_decisions.close_reconciled_at``：源T 收盘**首次写入**时刻。
      ``reconciled_at`` 是最近一次对账触碰（结算会再刷它），收盘消费按首次写入
      归日要单列。v75 只加列；旧行由 v76 以 ``reconciled_at``（首写的上界）回填。
    - ``market_baseline_snapshots.evidence``：eu_consensus 冻结时实际读到的输入
      版本（身份版本 + 逐书报价行 + 语料层构建戳）。旧行 NULL=严格重放资格未知。
    """
    if not _column_exists(conn, "draw_results", "first_seen_at"):
        conn.execute("ALTER TABLE draw_results ADD COLUMN first_seen_at TEXT")
        first_seen: dict[int, str] = {}
        for row in conn.execute(
            "SELECT fixture_id, previous FROM draw_result_revisions ORDER BY id"
        ):
            try:
                previous = json.loads(str(row["previous"]))
            except ValueError:
                continue
            created: object = None
            if isinstance(previous, dict):
                created = cast("dict[str, object]", previous).get("created_at")
            if isinstance(created, str):
                first_seen.setdefault(int(row["fixture_id"]), created)
        conn.executemany(
            "UPDATE draw_results SET first_seen_at = ? WHERE fixture_id = ?",
            [(seen, fid) for fid, seen in first_seen.items()],
        )
        conn.execute(
            " ".join(
                (
                    "UPDATE draw_results SET first_seen_at = created_at",
                    "WHERE first_seen_at IS NULL",
                )
            )
        )
    for table, column in (
        ("frozen_decisions", "close_reconciled_at"),
        ("market_baseline_snapshots", "evidence"),
    ):
        if not _column_exists(conn, table, column):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


def _apply_v74(conn: sqlite3.Connection) -> None:
    """
    v74（srct-identity-followup 批 2d）：策略产物发布账 build_publications。

    每次发布尝试一行（append-only）：dataset / status（built·deferred·
    failed——让位与失败如实留账，旧好产物仍可读）/ ran_at / note / inputs
    （实际输入版本）/ backlog（积压具名计数）。晨检与日报据此发布各层
    实际水位，而不是拿「最新构建器能算出多少」冒充盘上事实。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS build_publications (
            id INTEGER PRIMARY KEY,
            dataset TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('built', 'deferred', 'failed')),
            ran_at TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            inputs TEXT,
            backlog TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_build_publications_dataset
        ON build_publications (dataset, ran_at)
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        # 日账的「关键定拍是否跑过」以本表行为证据：可改可删就不是证据
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS build_publications_no_{trigger.lower()}
            BEFORE {trigger} ON build_publications
            BEGIN SELECT RAISE (ABORT, 'build_publications is append-only'); END
            """
        )


def _freeze_team_aliases_v73(conn: sqlite3.Connection) -> None:
    """
    续修规格：冻结队名绑定（append-only 快照，标签=这轮复审）。

    存量复核改的是「谁能参与匹配」，绑定行本身与其来源/历史值原样保留
    ——本快照让「正确/错误/证据不足」的判定能对照迁移上线时的绑定出证。
    口径：内容=**本迁移执行时刻**的绑定（``frozen_at`` 留痕），不是复审
    当日——复审之后旧代码仍在产出自动别名，以迁移时刻的快照为准。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS team_alias_freeze (
            id INTEGER PRIMARY KEY,
            tag TEXT NOT NULL,
            team_id INTEGER NOT NULL,
            alias TEXT NOT NULL,
            source TEXT NOT NULL,
            frozen_at TEXT NOT NULL
        )
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS team_alias_freeze_no_{trigger.lower()}
            BEFORE {trigger} ON team_alias_freeze
            BEGIN SELECT RAISE (ABORT, 'team_alias_freeze is append-only'); END
            """
        )
    conn.execute(
        """
        INSERT INTO team_alias_freeze (tag, team_id, alias, source, frozen_at)
        SELECT 'identity-review-20261126', team_id, alias, source,
               strftime('%Y-%m-%dT%H:%M:%S', 'now')
        FROM team_aliases WHERE source IN ('srct', 'manual')
        """
    )


def _apply_v73(conn: sqlite3.Connection) -> None:
    """
    v73（srct-identity-followup 批 1）：链接确认留痕 + 存量链按已存证据复核。

    身份目录、确认后的盘口和决策时可见证据各有分母——``confirmed_at`` 记
    链接**确认生效时刻**（NULL=候选，只供取证）；``evidence`` 记确认依据
    （names/manual_alias/manual；比分不确认身份）。
    ``source_match_link_events`` append-only 版本留痕：每次指向/状态/确认
    变化记一行，as-of 读口据此复原决策时刻有效的身份（晚到证据可用于
    历史配对，前向资格取当时证据）。

    存量复核（方法名无法证明旧链从未走过候选自证路径）：manual 与双侧
    直链（无变体，或变体全为人工裁决别名）保留确认，时刻取 ``mapped_at``
    （可证的下界，保守）；其余（非人工别名变体命中的 primary_key、单侧
    kickoff_exact——其 ``score_check`` 可能由自身派生的源T 赛果写出）降
    候选，待独立来源结算佐证或重解析再确认。每行播一粒种子版本。
    """
    if not _column_exists(conn, "source_match_links", "confirmed_at"):
        conn.execute("ALTER TABLE source_match_links ADD COLUMN confirmed_at TEXT")
    if not _column_exists(conn, "source_match_links", "evidence"):
        conn.execute("ALTER TABLE source_match_links ADD COLUMN evidence TEXT")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS source_match_link_events (
            id INTEGER PRIMARY KEY,
            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),
            source TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            source_match_id TEXT,
            method TEXT,
            status TEXT NOT NULL,
            confirmed_at TEXT,
            evidence TEXT,
            reason TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_source_match_link_events_fixture
        ON source_match_link_events (fixture_id, source, recorded_at)
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS source_match_link_events_no_{trigger.lower()}
            BEFORE {trigger} ON source_match_link_events
            BEGIN SELECT RAISE (ABORT, 'source_match_link_events is append-only'); END
            """
        )
    _freeze_team_aliases_v73(conn)
    manual_aliases = {
        (int(row[0]), str(row[1]))
        for row in conn.execute(
            "SELECT team_id, alias FROM team_aliases WHERE source = 'manual'"
        )
    }
    rows = conn.execute(
        """
        SELECT l.fixture_id, l.source_match_id, l.method, l.status, l.meta,
               l.mapped_at, f.home_team_id, f.away_team_id
        FROM source_match_links l
        JOIN fixtures f ON f.id = l.fixture_id
        WHERE l.source = 'srct'
        ORDER BY l.id
        """
    ).fetchall()
    for (
        fixture_id,
        sid,
        method,
        status,
        meta_json,
        mapped_at,
        home_team_id,
        away_team_id,
    ) in rows:
        meta: dict[str, Any] = {}
        if meta_json:
            loaded: object = json.loads(str(meta_json))
            if isinstance(loaded, dict):
                meta = cast("dict[str, Any]", loaded)
        confirmed_at: str | None = None
        evidence: str | None = None
        if status == "linked" and method == "manual":
            confirmed_at, evidence = str(mapped_at), "manual"
        elif status == "linked" and method == "primary_key":
            variants = (
                (meta.get("home_variant"), int(home_team_id)),
                (meta.get("away_variant"), int(away_team_id)),
            )
            used = [(name, team) for name, team in variants if name]
            if all((team, str(name)) in manual_aliases for name, team in used):
                confirmed_at = str(mapped_at)
                evidence = "manual_alias" if used else "names"
        conn.execute(
            """
            UPDATE source_match_links
            SET confirmed_at = ?, evidence = ? WHERE fixture_id = ? AND source = 'srct'
            """,
            (confirmed_at, evidence, fixture_id),
        )
        conn.execute(
            """
            INSERT INTO source_match_link_events (
                fixture_id, source, recorded_at, source_match_id, method, status,
                confirmed_at, evidence, reason)
            VALUES (?, 'srct', ?, ?, ?, ?, ?, ?, 'seed_v73')
            """,
            (
                fixture_id,
                mapped_at,
                sid,
                method,
                status,
                confirmed_at,
                evidence,
            ),
        )


MIGRATIONS: tuple[tuple[int, MigrationFn], ...] = (
    (1, _apply_v1),
    (2, _apply_v2),
    (3, _apply_v3),
    (4, _apply_v4),
    (5, _apply_v5),
    (6, _apply_v6),
    (7, _apply_v7),
    (8, _apply_v8),
    (9, _apply_v9),
    (10, _apply_v10),
    (11, _apply_v11),
    (12, _apply_v12),
    (13, _apply_v13),
    (14, _apply_v14),
    (15, _apply_v15),
    (16, _apply_v16),
    (17, _apply_v17),
    (18, _apply_v18),
    (19, _apply_v19),
    (20, _apply_v20),
    (21, _apply_v21),
    (22, _apply_v22),
    (23, _apply_v23),
    (24, _apply_v24),
    (25, _apply_v25),
    (26, _apply_v26),
    (27, _apply_v27),
    (28, _apply_v28),
    (29, _apply_v29),
    (30, _apply_v30),
    (31, _apply_v31),
    (32, _apply_v32),
    (33, _apply_v33),
    (34, _apply_v34),
    (35, _apply_v35),
    (36, _apply_v36),
    (37, _apply_v37),
    (38, _apply_v38),
    (39, _apply_v39),
    (40, _apply_v40),
    (41, _apply_v41),
    (42, _apply_v42),
    (43, _apply_v43),
    (44, _apply_v44),
    (45, _apply_v45),
    (46, _apply_v46),
    (47, _apply_v47),
    (48, _apply_v48),
    (49, _apply_v49),
    (50, _apply_v50),
    (51, _apply_v51),
    (52, _apply_v52),
    (53, _apply_v53),
    (54, _apply_v54),
    (55, _apply_v55),
    (56, _apply_v56),
    (57, _apply_v57),
    (58, _apply_v58),
    (59, _apply_v59),
    (60, _apply_v60),
    (61, _apply_v61),
    (62, _apply_v62),
    (63, _apply_v63),
    (64, _apply_v64),
    (65, _apply_v65),
    (66, _apply_v66),
    (67, _apply_v67),
    (68, _apply_v68),
    (69, _apply_v69),
    (70, _apply_v70),
    (71, _apply_v71),
    (72, _apply_v72),
    (73, _apply_v73),
    (74, _apply_v74),
    (75, _apply_v75),
    (76, _apply_v76),
    (77, _apply_v77),
    (78, _apply_v78),
    (79, _apply_v79),
    (80, _apply_v80),
)


# ---- 研究库（boundary-hardening 票 07②：回测表物理迁出运行面库） ----
# 版本号独立于运行面 MIGRATIONS（不同文件各自的 schema_migrations）。
# DDL 与运行面终态同形（v3 建 + v25 重建后的形状）；运行面历史链不动。


def _apply_research_v1(conn: sqlite3.Connection) -> None:
    """研究库首版：backtest 四表终态形状。"""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_runs (
            id INTEGER PRIMARY KEY,
            label TEXT NOT NULL,
            params TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'failed')),
            created_at TEXT NOT NULL,
            finished_at TEXT,
            summary TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_predictions (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
            match_key TEXT NOT NULL,
            competition TEXT NOT NULL,
            season TEXT NOT NULL,
            match_date TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            era TEXT,
            ftr TEXT CHECK (ftr IN ('H', 'D', 'A') OR ftr IS NULL),
            had_probs TEXT NOT NULL,
            fair_probs TEXT NOT NULL,
            fair_source TEXT NOT NULL
                CHECK (fair_source IN ('psc', 'avgc', 'traj_anchor', 'traj_cons')),
            model_fingerprint TEXT NOT NULL,
            train_window_end TEXT NOT NULL,
            UNIQUE (run_id, match_key)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_bets (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
            kind TEXT NOT NULL CHECK (kind IN ('single', 'parlay2')),
            competition TEXT NOT NULL,
            placed_week TEXT NOT NULL,
            stake REAL NOT NULL,
            legs TEXT NOT NULL,
            ev REAL NOT NULL,
            kelly REAL,
            status TEXT NOT NULL CHECK (status IN ('won', 'lost', 'void')),
            payout REAL NOT NULL,
            profit REAL NOT NULL,
            detail TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_metrics (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
            scope TEXT NOT NULL,
            metrics TEXT NOT NULL,
            UNIQUE (run_id, scope)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_backtest_bets_run ON backtest_bets(run_id)"
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_backtest_predictions_run
            ON backtest_predictions(run_id)
        """
    )


def _apply_research_v2(conn: sqlite3.Connection) -> None:
    """
    研究库 v2（feature-mining 票 05）：书商×每场收盘对齐件两表。

    ``book_close_alignment`` = per (sid, bookmaker_id) 盘前最后完整三元组
    +落时点（published_at）——⑤书商分歧/⑥市场语言族共用的分析分母；
    SQL 归 data 包（``data/close_alignment.py``，ADR-0008），此处只有 DDL
    （infra 例外同 v1）。``book_close_state`` = 增量水位（单行账，
    observed_at 水印 + 逐跑 stats JSON）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS book_close_alignment (
            sid TEXT NOT NULL,
            bookmaker_id TEXT NOT NULL,
            league TEXT NOT NULL,
            season TEXT NOT NULL,
            kickoff_utc TEXT NOT NULL,
            odds_home REAL NOT NULL,
            odds_draw REAL NOT NULL,
            odds_away REAL NOT NULL,
            published_at TEXT NOT NULL,
            observed_at TEXT,
            built_at TEXT NOT NULL,
            PRIMARY KEY (sid, bookmaker_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_book_close_scope
            ON book_close_alignment(season, league, bookmaker_id)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS book_close_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            watermark_observed_at TEXT,
            last_run_at TEXT NOT NULL,
            last_full_run_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )


def _apply_research_v3(conn: sqlite3.Connection) -> None:
    """
    研究库 v3（feature-mining 票 07）：十年 as-of 四件套三表。

    decade_match_context=逐场宽表（榜/轮/利害；杯榜 NULL+phase 最小口径）；
    decade_team_schedule=逐场×主客长表（密集度/未来赛程/Elo as-of）；
    decade_derive_state=stats 审计（face_derive_state 研究库版惯例）。
    DDL 归属 data/decade_context.py（ADR-0008），此处只落地形状
    （v2=票 05 先合入，本票顺延 v3）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS decade_match_context (
            sid TEXT PRIMARY KEY,
            league TEXT NOT NULL,
            season TEXT NOT NULL,
            kickoff TEXT NOT NULL,
            stage TEXT NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            cup_phase TEXT,
            round_index INTEGER,
            rounds_in_group INTEGER,
            n_teams INTEGER,
            scope_flag TEXT,
            home_pts_pre INTEGER, home_pts_home_pre INTEGER,
            home_pts_away_pre INTEGER, home_played_pre INTEGER,
            home_gf_pre INTEGER, home_ga_pre INTEGER,
            home_rank_pre INTEGER, home_tie_flag INTEGER,
            away_pts_pre INTEGER, away_pts_home_pre INTEGER,
            away_pts_away_pre INTEGER, away_played_pre INTEGER,
            away_gf_pre INTEGER, away_ga_pre INTEGER,
            away_rank_pre INTEGER, away_tie_flag INTEGER,
            home_title_gap INTEGER, home_bottom_gap INTEGER,
            home_rank_from_bottom INTEGER,
            home_title_race INTEGER, home_relegation_fight INTEGER,
            away_title_gap INTEGER, away_bottom_gap INTEGER,
            away_rank_from_bottom INTEGER,
            away_title_race INTEGER, away_relegation_fight INTEGER,
            pit_max_info_kickoff TEXT,
            rebuilt_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS decade_team_schedule (
            sid TEXT NOT NULL,
            side TEXT NOT NULL CHECK (side IN ('home', 'away')),
            team TEXT NOT NULL,
            kickoff TEXT NOT NULL,
            league TEXT NOT NULL,
            season TEXT NOT NULL,
            stage TEXT NOT NULL,
            matches_prev_7d INTEGER NOT NULL,
            matches_prev_14d INTEGER NOT NULL,
            matches_prev_21d INTEGER NOT NULL,
            days_since_prev REAL,
            next_days_gap REAL,
            next_league TEXT,
            next_stage TEXT,
            next_cup_phase TEXT,
            next_side TEXT,
            next_opponent TEXT,
            next_opponent_elo_now REAL,
            next_pairing_pit_safe INTEGER,
            nextlg_days_gap REAL,
            nextlg_opponent TEXT,
            nextlg_side TEXT,
            nextlg_opponent_rank_now INTEGER,
            nextlg_opponent_elo_now REAL,
            elo_now REAL,
            pit_max_info_kickoff TEXT,
            rebuilt_at TEXT NOT NULL,
            PRIMARY KEY (sid, side)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS decade_derive_state (
            face TEXT PRIMARY KEY,
            rebuilt_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_decade_sched_team
            ON decade_team_schedule(team, kickoff)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_decade_ctx_cell
            ON decade_match_context(league, season, kickoff)
        """
    )


def _apply_research_v4(conn: sqlite3.Connection) -> None:
    """
    研究库 v4（feature-mining 票 08）：A1 dcaribou 冻结快照 bronze 八表 + run 台账。

    （版本号说明：票 05 book_close 占 v2、票 07 decade 占 v3，本票顺延 v4/v5/v6。）

    快照语义 = 全量替换（loader DELETE 后整装，非增量 upsert）；
    冻结基准（2026-11-15 R2 直下核对）：player_valuations 656,301 行 max
    2026-06-12 / games 88,958 行 max 2026-07-06 / appearances 1,894,350 行
    max 2026-06-28 / game_lineups 3,179,016 行 max 2026-07-06。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_players (
            player_id INTEGER PRIMARY KEY,
            first_name TEXT,
            last_name TEXT,
            name TEXT NOT NULL,
            last_season INTEGER,
            current_club_id INTEGER,
            player_code TEXT,
            country_of_birth TEXT,
            city_of_birth TEXT,
            country_of_citizenship TEXT,
            date_of_birth TEXT,
            sub_position TEXT,
            position TEXT,
            foot TEXT,
            height_in_cm INTEGER,
            contract_expiration_date TEXT,
            agent_name TEXT,
            image_url TEXT,
            international_caps INTEGER,
            international_goals INTEGER,
            current_national_team_id INTEGER,
            url TEXT,
            current_club_domestic_competition_id TEXT,
            current_club_name TEXT,
            market_value_in_eur INTEGER,
            highest_market_value_in_eur INTEGER
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tm_snap_players_club"
        + " ON tm_snap_players (current_club_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_player_valuations (
            player_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            market_value_in_eur INTEGER,
            current_club_name TEXT,
            current_club_id INTEGER,
            player_club_domestic_competition_id TEXT,
            PRIMARY KEY (player_id, date)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_competitions (
            competition_id TEXT PRIMARY KEY,
            competition_code TEXT,
            name TEXT,
            sub_type TEXT,
            type TEXT,
            country_id INTEGER,
            country_name TEXT,
            domestic_league_code TEXT,
            confederation TEXT,
            total_clubs INTEGER,
            url TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_clubs (
            club_id INTEGER PRIMARY KEY,
            club_code TEXT,
            name TEXT,
            domestic_competition_id TEXT,
            total_market_value REAL,
            squad_size INTEGER,
            average_age REAL,
            foreigners_number INTEGER,
            foreigners_percentage REAL,
            national_team_players INTEGER,
            stadium_name TEXT,
            stadium_seats INTEGER,
            net_transfer_record TEXT,
            coach_name TEXT,
            last_season INTEGER,
            filename TEXT,
            url TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_games (
            game_id INTEGER PRIMARY KEY,
            competition_id TEXT NOT NULL,
            season TEXT,
            round TEXT,
            date TEXT,
            home_club_id INTEGER,
            away_club_id INTEGER,
            home_club_goals INTEGER,
            away_club_goals INTEGER,
            home_club_position INTEGER,
            away_club_position INTEGER,
            home_club_manager_name TEXT,
            away_club_manager_name TEXT,
            stadium TEXT,
            attendance INTEGER,
            referee TEXT,
            url TEXT,
            home_club_formation TEXT,
            away_club_formation TEXT,
            home_club_name TEXT,
            away_club_name TEXT,
            aggregate TEXT,
            competition_type TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tm_snap_games_lookup"
        + " ON tm_snap_games (competition_id, date)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_appearances (
            appearance_id TEXT PRIMARY KEY,
            game_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            player_club_id INTEGER,
            player_current_club_id INTEGER,
            date TEXT,
            player_name TEXT,
            competition_id TEXT,
            yellow_cards INTEGER,
            red_cards INTEGER,
            goals INTEGER,
            assists INTEGER,
            minutes_played INTEGER
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tm_snap_appearances_player"
        + " ON tm_snap_appearances (player_id)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_transfers (
            player_id INTEGER NOT NULL,
            transfer_date TEXT NOT NULL,
            transfer_season TEXT,
            from_club_id INTEGER,
            to_club_id INTEGER,
            from_club_name TEXT,
            to_club_name TEXT,
            transfer_fee REAL,
            market_value_in_eur REAL,
            player_name TEXT,
            PRIMARY KEY (player_id, transfer_date, from_club_id, to_club_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_game_lineups (
            game_lineups_id TEXT PRIMARY KEY,
            date TEXT,
            game_id INTEGER NOT NULL,
            player_id INTEGER NOT NULL,
            club_id INTEGER,
            player_name TEXT,
            type TEXT,
            position TEXT,
            number INTEGER,
            team_captain INTEGER
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_tm_snap_game_lineups_game"
        + " ON tm_snap_game_lineups (game_id, club_id, type)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_snap_runs (
            id INTEGER PRIMARY KEY,
            observed_at TEXT NOT NULL,
            base_url TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('validated', 'failed')),
            tables TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER tm_snap_runs_no_{operation.lower()}
                BEFORE {operation} ON tm_snap_runs
                BEGIN SELECT RAISE(ABORT, 'tm_snap_runs is append-only'); END
            """
        )


def _apply_research_v5(conn: sqlite3.Connection) -> None:
    """
    研究库 v5（feature-mining 票 08）：身份桥 v1 四表 + 账 run 台账。

    桥 = 源T pid ↔ 快照 player_id 确定性链接（club×号码×DOB 核验）；
    链接/队列/club 链接全量替换重建（derive 语义），runs append-only。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_club_links (
            league_cn TEXT NOT NULL,
            club_cn TEXT NOT NULL,
            club_tm_id INTEGER NOT NULL,
            club_tm_name TEXT,
            votes INTEGER NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('scoreline_unique', 'club_votes', 'manual')),
            PRIMARY KEY (league_cn, club_cn)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_club_bridge_queue (
            league_cn TEXT NOT NULL,
            club_cn TEXT NOT NULL,
            reason TEXT NOT NULL,
            detail TEXT NOT NULL,
            PRIMARY KEY (league_cn, club_cn, reason)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_player_links (
            srct_pid TEXT PRIMARY KEY,
            tm_player_id INTEGER NOT NULL,
            games INTEGER NOT NULL,
            dob_verified INTEGER NOT NULL,
            evidence TEXT NOT NULL,
            first_seen TEXT,
            last_seen TEXT,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (tm_player_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_player_bridge_queue (
            srct_pid TEXT NOT NULL,
            reason TEXT NOT NULL
                CHECK (reason IN (
                    'game_unmatched', 'no_lineup', 'number_missing',
                    'number_ambiguous', 'dob_conflict', 'pid_conflict')),
            detail TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (srct_pid, reason)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tm_player_bridge_runs (
            id INTEGER PRIMARY KEY,
            observed_at TEXT NOT NULL,
            parse_version TEXT NOT NULL,
            anchor_fixtures INTEGER NOT NULL,
            account TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    for operation in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER tm_player_bridge_runs_no_{operation.lower()}
                BEFORE {operation} ON tm_player_bridge_runs
                BEGIN SELECT RAISE(ABORT, 'tm_player_bridge_runs is append-only'); END
            """
        )


def _apply_research_v6(conn: sqlite3.Connection) -> None:
    """
    研究库 v6（feature-mining 票 08 correctness F8）：链接表补 tier 归属列。

    first_league_cn 落库（桥建时 pid 首见联赛），消费侧 tier 归属不再依赖
    迭代序重推。一次性 ALTER——由 _apply_chain 写锁内 check+apply+记账
    原子保护（非幂等步，audit 批C #11 同机制）。
    """
    conn.execute("ALTER TABLE tm_player_links ADD COLUMN first_league_cn TEXT")


def _apply_research_v7(conn: sqlite3.Connection) -> None:
    """
    研究库 v7（feature-mining 票 06）：JC SP↔源T sid 历史身份对齐件三表。

    ``jc_srct_identity`` = JC 官方 SP 历史场（match_id）× 源T fixture_universe
    sid 的物化身份桥（④赔率序列族跨源拼接前置件）——一行一场，status=
    linked/ambiguous/miss，miss 行带 cause 挂因（league_absent/
    league_day_empty/name_unresolved；ambiguous 候选进 meta）；SQL 归 data 包
    （``data/jc_srct_identity.py``，ADR-0008），此处只有 DDL（infra 例外同
    v1-v6）。``jc_srct_name_variants`` = 对齐过程派生的跨源队名变体对
    （JC teamId 锚定，jc 名≠源T 名才入档）。``jc_srct_identity_state`` =
    增量水位单行账（输入指纹 + 逐跑 stats JSON）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_identity (
            jc_match_id TEXT PRIMARY KEY,
            sid TEXT,
            league_jc TEXT NOT NULL,
            league_srct TEXT NOT NULL,
            season TEXT NOT NULL,
            home_jc TEXT NOT NULL,
            away_jc TEXT NOT NULL,
            home_srct TEXT,
            away_srct TEXT,
            last_change_date TEXT NOT NULL,
            kickoff_date TEXT,
            method TEXT,
            tier TEXT,
            status TEXT NOT NULL
                CHECK (status IN ('linked', 'ambiguous', 'miss')),
            cause TEXT,
            score_check TEXT,
            meta TEXT NOT NULL,
            built_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jc_srct_identity_scope
            ON jc_srct_identity(season, status)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jc_srct_identity_sid
            ON jc_srct_identity(sid)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_name_variants (
            jc_team_id INTEGER NOT NULL,
            jc_name TEXT NOT NULL,
            srct_name TEXT NOT NULL,
            via_methods TEXT NOT NULL,
            built_at TEXT NOT NULL,
            PRIMARY KEY (jc_team_id, jc_name, srct_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_identity_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            input_fingerprint TEXT NOT NULL,
            last_run_at TEXT NOT NULL,
            last_build_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )


def _apply_research_v8(conn: sqlite3.Connection) -> None:
    """
    研究库 v8（srct-identity-repair 批 1）：JC↔全赛事目录身份面 v2 三表。

    ``jc_srct_catalog`` = JC 官方 SP 历史场（match_id）× 源T day_catalog
    （raw 日页无 CorpusScope 过滤的全赛事目录）sid 的物化身份面——v1 桥
    （v7 三表）保持不动，批 5 才有版本地切换读口。列同 v1 另加 ``strict``
    （1=tier1/2 双侧直链，或 tier3/4 派生链+结算比分相符的独立佐证；
    0=候选——历史状态保留、严格消费禁入）。``jc_srct_catalog_variants``
    与 ``jc_srct_catalog_state`` 同 v1 对应表语义（变体件只收双侧直链
    收获，spec story 7 防循环自证）。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_catalog (
            jc_match_id TEXT PRIMARY KEY,
            sid TEXT,
            league_jc TEXT NOT NULL,
            league_srct TEXT NOT NULL,
            season TEXT NOT NULL,
            home_jc TEXT NOT NULL,
            away_jc TEXT NOT NULL,
            home_srct TEXT,
            away_srct TEXT,
            last_change_date TEXT NOT NULL,
            kickoff_date TEXT,
            method TEXT,
            tier TEXT,
            status TEXT NOT NULL
                CHECK (status IN ('linked', 'ambiguous', 'miss')),
            cause TEXT,
            score_check TEXT,
            strict INTEGER,
            meta TEXT NOT NULL,
            built_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jc_srct_catalog_scope
            ON jc_srct_catalog(season, status)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_jc_srct_catalog_sid
            ON jc_srct_catalog(sid)
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_catalog_variants (
            jc_team_id INTEGER NOT NULL,
            jc_name TEXT NOT NULL,
            srct_name TEXT NOT NULL,
            via_methods TEXT NOT NULL,
            built_at TEXT NOT NULL,
            PRIMARY KEY (jc_team_id, jc_name, srct_name)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_catalog_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            input_fingerprint TEXT NOT NULL,
            last_run_at TEXT NOT NULL,
            last_build_at TEXT NOT NULL,
            stats TEXT NOT NULL
        )
        """
    )


#: 裁决账上由本模块建的全部对象——v12 重建表的预检据此识别库外所建的索引/
#: 触发器（它们会随旧表被删且不被重建，宁可不动）
_ADJUDICATION_LEDGER_TABLE = "jc_identity_adjudications"
_ADJUDICATION_LEDGER_OBJECTS = frozenset(
    {
        "idx_adjudications_subject",
        "idx_adjudications_supersedes",
        "jc_identity_adjudications_no_update",
        "jc_identity_adjudications_no_delete",
    }
)


def _adjudication_ledger_objects(conn: sqlite3.Connection) -> None:
    """
    裁决账的索引与 append-only 触发器（v9 建表与 v12 重建表共用同一份 DDL）。

    ``supersedes`` 是自引用外键的子键：不建索引时，外键开启下 DROP TABLE
    的隐式 DELETE 对它逐行全表扫描（实测 16k 行 4–8s，全程持写锁）；生效
    裁决的关联探测（``b.supersedes = a.id``）同样是全表扫描。
    """
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_adjudications_subject
        ON jc_identity_adjudications(subject, decided_at)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_adjudications_supersedes
        ON jc_identity_adjudications(supersedes)
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS jc_identity_adjudications_no_{trigger.lower()}
            BEFORE {trigger} ON jc_identity_adjudications
            BEGIN SELECT RAISE(ABORT, 'jc_identity_adjudications is append-only'); END
            """
        )


def _apply_research_v9(conn: sqlite3.Connection) -> None:
    """
    研究库 v9（srct-identity-repair 批 5）：人工裁决通道 ``jc_identity_adjudications``。

    append-only（修订=新行 ``supersedes`` 旧行，旧行保留——spec §一「允许
    对错误人工裁决追加可追溯的修订」）。消费口=目录物化（kind='catalog_link'
    的 withdraw/force_link 覆写身份行）；金侧待裁（xg_pending/admin_flag）
    记账不自动消费——裁定后随对应面独立落法。SQL 归 data/jc_srct_identity。
    kind 词表在 v12 扩了「方向」族 ``catalog_orientation``（物化消费：confirm
    =该行按换向归一）——CHECK 是表定义的一部分，v12 重建表来扩。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_identity_adjudications (
            id INTEGER PRIMARY KEY,
            subject TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (
                kind IN ('catalog_link', 'settlement_conflict', 'dual_claim',
                         'xg_pending', 'admin_flag')
            ),
            decision TEXT NOT NULL CHECK (
                decision IN ('confirm', 'withdraw', 'force_link', 'defer')
            ),
            sid TEXT,
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            decided_by TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            supersedes INTEGER REFERENCES jc_identity_adjudications(id)
        )
        """
    )
    _adjudication_ledger_objects(conn)


def _apply_research_v10(conn: sqlite3.Connection) -> None:
    """
    研究库 v10（4,349 miss LLM 映射机制）：手动名变体表 ``jc_srct_manual_variants``。

    JC 名→源T 名持久映射供给（ADR-0013「别名由其属主写入」的具名通道）：
    LLM 判读高置信名对经此表入 resolver ``pair_hits`` 别名展开——同族
    未来场次自然自动链；单场一次性差异（换向/日期漂移）仍走 v9 裁决账
    force_link。append-only（触发器纪律同 v9）。SQL 归 data/jc_srct_identity。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jc_srct_manual_variants (
            id INTEGER PRIMARY KEY,
            jc_name TEXT NOT NULL,
            srct_name TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            decided_by TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            note TEXT,
            UNIQUE (jc_name, srct_name)
        )
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER jc_srct_manual_variants_no_{trigger.lower()}
            BEFORE {trigger} ON jc_srct_manual_variants
            BEGIN SELECT RAISE (ABORT, 'jc_srct_manual_variants is append-only'); END
            """
        )


def _apply_research_v11(conn: sqlite3.Connection) -> None:
    """
    研究库 v11（srct-identity-followup 批 2）：目录面补链接确认生效时刻。

    ``jc_srct_catalog.confirmed_at``=该官方 ID 当前指向首次满足 strict 的
    构建时刻（指向或 strict 变化即重置；单纯重建保留）——as-of 读口据此
    复原决策时刻有效的身份（晚到证据可作历史配对，前向资格取当时证据）。
    一次性 ALTER——由 _apply_chain 写锁内 check+apply+记账原子保护。
    """
    conn.execute("ALTER TABLE jc_srct_catalog ADD COLUMN confirmed_at TEXT")


def _assert_ledger_rebuildable(conn: sqlite3.Connection) -> None:
    """
    重建裁决表的前置核对（任何一项不满足即具名报错，整笔回滚、原表不动）。

    迁移在事务内；但报错后每次打开研究库都会重试并再次失败，所以部署前先用
    RUNBOOK 的只读核对过一遍。

    - 外键违例（如外键关闭期间混入的悬空 ``supersedes``）会让搬行失败；
    - 引用本表的视图会让 ``ALTER TABLE RENAME`` 在旧表已删之后失败；
    - 本模块之外建的索引/触发器会随旧表被删且不被重建——宁可不动。

    全库里与本题无关的坏视图不在预检之列：它们同样会让 RENAME 失败，由
    事务回滚兜住，错误信息里带视图名。
    """
    table = _ADJUDICATION_LEDGER_TABLE
    broken = conn.execute(f"PRAGMA foreign_key_check({table})").fetchall()
    if broken:
        raise RuntimeError(
            " ".join(
                (
                    f"{table} 外键违例 {len(broken)} 行（首行 {tuple(broken[0])}）：",
                    "先修复再升级",
                )
            )
        )
    objects = conn.execute(
        """
        SELECT type, name FROM sqlite_master
        WHERE tbl_name = ? AND type IN ('index', 'trigger')
        """,
        (table,),
    ).fetchall()
    outsiders = sorted(
        f"{kind} {name}"
        for kind, name in objects
        if str(name) not in _ADJUDICATION_LEDGER_OBJECTS
    )
    if outsiders:
        raise RuntimeError(
            f"{table} 上有本模块之外建的对象，重建会丢弃：{', '.join(outsiders)}"
        )
    views = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'view' AND sql LIKE ?",
        (f"%{table}%",),
    ).fetchall()
    if views:
        names = ", ".join(str(view[0]) for view in views)
        raise RuntimeError(f"有视图引用 {table}，重建时 RENAME 会失败：{names}")


def _apply_research_v12(conn: sqlite3.Connection) -> None:
    """
    研究库 v12：裁决账加「方向」族 ``catalog_orientation``（续修裁决 2）。

    人工确认某场的竞彩盘口/赛果帧与源T 顺序相反——名字判不出的换向
    （竞彩官方载荷的名字字段偶与赔率/赛果帧反序；比分镜像不能自动当换向，
    行政改判会误判）。``kind`` 的 CHECK 是表定义的一部分，SQLite 只能重建
    表来扩词表：新建（词表含新族）→ 原样搬行（id 与 ``supersedes`` 修订链
    不变）→ 删旧 → 改名；索引与 append-only 触发器随之重建。外键开启、
    事务内完成：新表的自引用先指向临时表名，改名时 SQLite 把它改写回正式名
    （SQLite ≥3.26 行为；3.53 实测）。
    """
    current = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
        (_ADJUDICATION_LEDGER_TABLE,),
    ).fetchone()
    if current is None or "catalog_orientation" in str(current[0]):
        return  # 已是 v12 形态（或表缺席——非本迁移职责，交给建表迁移）
    _assert_ledger_rebuildable(conn)
    # 先给旧表的自引用子键建索引：外键开启时 DROP 的隐式 DELETE 否则是
    # 逐行全表扫描（持研究库写锁）
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_adjudications_supersedes
        ON jc_identity_adjudications(supersedes)
        """
    )
    conn.execute(
        """
        CREATE TABLE jc_identity_adjudications_new (
            id INTEGER PRIMARY KEY,
            subject TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (
                kind IN ('catalog_link', 'settlement_conflict', 'dual_claim',
                         'xg_pending', 'admin_flag', 'catalog_orientation')
            ),
            decision TEXT NOT NULL CHECK (
                decision IN ('confirm', 'withdraw', 'force_link', 'defer')
            ),
            sid TEXT,
            reason TEXT NOT NULL,
            evidence_ref TEXT NOT NULL,
            decided_by TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            supersedes INTEGER REFERENCES jc_identity_adjudications_new(id)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO jc_identity_adjudications_new
            (id, subject, kind, decision, sid, reason, evidence_ref, decided_by,
             decided_at, supersedes)
        SELECT id, subject, kind, decision, sid, reason, evidence_ref, decided_by,
               decided_at, supersedes
        FROM jc_identity_adjudications
        """
    )
    conn.execute("DROP TABLE jc_identity_adjudications")
    conn.execute(
        "ALTER TABLE jc_identity_adjudications_new RENAME TO jc_identity_adjudications"
    )
    _adjudication_ledger_objects(conn)


def _apply_research_v13(conn: sqlite3.Connection) -> None:
    """
    研究库 v13（qdr2 折留痕）：训练折账 ``backtest_folds``。

    walk-forward 每联赛每个决策周一折（写口 evaluation/backtest.py
    ``_walk_competition``；SQL 归 evaluation 包，此处只有 DDL——infra 例外
    同 v1-v12）。此前每折只余预测行上的指纹与训练窗尾，``thin_train`` /
    ``fit_failed`` 的周连一行都没有，折不可独立回读：

    - ``cutoff``=训练截止（周最早比赛日−1，决策时刻）；``train_window_start/
      end``=训练成员**实际**比赛日上下界，与 cutoff 分列——DC 工件（最大
      训练日）与 GBM 工件（=cutoff）两套 ``train_window_end`` 口径在此显式
      分开；
    - ``status``=fit / thin_train（训练池不足）/ fit_failed——未拟合的周同样
      落行，``reason`` 记拒绝理由；
    - 成员清单=sidecar（gz JSONL；``members_ref``=相对语料树根的内容寻址
      路径），``members_sha256``=解压后字节的 sha256，读口据此校验；
    - ``feature_version`` / ``label_version`` / ``input_versions`` 钉本折拟合
      实际读到的特征定义、赛果版本（数据集级）与各输入版本。

    append-only（触发器纪律同 v9）：折一经落账不改——「追加未来数据或改版
    不得改变较早训练折」由库约束兜底。同 run 重走由 UNIQUE 键吸收
    （write-once：写口先落 sidecar 再插行，撞键即不动既有行；同
    market_baseline_snapshots 先例）。纯新增，不动既有表。
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS backtest_folds (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),
            competition TEXT NOT NULL,
            week_key TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN ('fit', 'thin_train', 'fit_failed')),
            cutoff TEXT NOT NULL,
            train_window_start TEXT,
            train_window_end TEXT,
            n_train INTEGER NOT NULL CHECK (n_train >= 0),
            data_fingerprint TEXT,
            model_fingerprint TEXT,
            feature_version TEXT NOT NULL,
            label_version TEXT NOT NULL,
            input_versions TEXT NOT NULL,
            members_sha256 TEXT NOT NULL,
            members_ref TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (run_id, competition, week_key)
        )
        """
    )
    for trigger in ("UPDATE", "DELETE"):
        conn.execute(
            f"""
            CREATE TRIGGER IF NOT EXISTS backtest_folds_no_{trigger.lower()}
            BEFORE {trigger} ON backtest_folds
            BEGIN SELECT RAISE(ABORT, 'backtest_folds is append-only'); END
            """
        )


RESEARCH_MIGRATIONS: tuple[tuple[int, MigrationFn], ...] = (
    (1, _apply_research_v1),
    (2, _apply_research_v2),
    (3, _apply_research_v3),
    (4, _apply_research_v4),
    (5, _apply_research_v5),
    (6, _apply_research_v6),
    (7, _apply_research_v7),
    (8, _apply_research_v8),
    (9, _apply_research_v9),
    (10, _apply_research_v10),
    (11, _apply_research_v11),
    (12, _apply_research_v12),
    (13, _apply_research_v13),
)
