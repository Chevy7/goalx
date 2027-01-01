# ruff: noqa: E501
"""
Three pure STRICT SQLite domain baseline schemas (D-6 / Ditto ADR 0024).

Partitions all 130 active GoalX v2 domain tables cleanly by RPO:
- ``workstation.sqlite`` (RPO=0, ``synchronous=FULL``)
- ``reference.sqlite`` (RPO=0, ``synchronous=FULL``; includes migrated
  ``jc_identity_adjudications`` and ``jc_srct_manual_variants``)
- ``catalog.sqlite`` (rebuildable, ``synchronous=NORMAL``)

Every table (including ``schema_migrations``) uses SQLite ``STRICT`` mode.
Cross-database foreign keys are stripped while intra-database FKs remain intact.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from goalx_backend import storage_backup
from goalx_backend.storage_layout import (
    ALL_STORAGE_DOMAINS,
    StorageDomain,
    StorageLayout,
    UnsupportedHistoricalSchemaVersionError,
)
from goalx_backend.storage_layout import open_domain_sqlite as connect_domain

RETIRED_ZOMBIE_TABLES: Final[tuple[str, ...]] = (
    "rag_embeddings",
    "srcb_change_rows",
    "srcb_change_runs",
    "understat_matches",
    "understat_sync_runs",
    "elo_ratings",
    "jc_srct_identity",
    "jc_srct_name_variants",
    "jc_srct_identity_state",
    "tm_snap_players",
    "tm_snap_player_valuations",
    "tm_snap_competitions",
    "tm_snap_clubs",
    "tm_snap_games",
    "tm_snap_appearances",
    "tm_snap_transfers",
    "tm_snap_game_lineups",
    "tm_snap_runs",
    "tm_club_links",
    "tm_club_bridge_queue",
    "tm_player_links",
    "tm_player_bridge_queue",
    "tm_player_bridge_runs",
    "book_close_alignment",
    "book_close_state",
)

RELOCATED_TO_CATALOG_TABLES: Final[tuple[str, ...]] = (
    "forecast_coverage",
    "edge_observations",
    "funnel_days",
    "funnel_fixture_days",
)

WORKSTATION_SCHEMA_VERSION: Final[int] = 2
REFERENCE_SCHEMA_VERSION: Final[int] = 2
CATALOG_SCHEMA_VERSION: Final[int] = 2

DOMAIN_SCHEMA_VERSIONS: Final[dict[StorageDomain, int]] = {
    "workstation": WORKSTATION_SCHEMA_VERSION,
    "reference": REFERENCE_SCHEMA_VERSION,
    "catalog": CATALOG_SCHEMA_VERSION,
}

_SCHEMA_MIGRATIONS_TABLE: Final[str] = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL) STRICT"
)

_MARKETS_SEED: tuple[tuple[str, str, str], ...] = (
    ("crs", "比分", "fixed"),
    ("goals4", "四场进球", "pool"),
    ("had", "胜平负", "fixed"),
    ("hafu", "半全场", "fixed"),
    ("hhad", "让球胜平负", "fixed"),
    ("htft6", "六场半全场", "pool"),
    ("pick9", "任选九", "pool"),
    ("ttg", "总进球", "fixed"),
    ("ttt14", "胜负彩十四场", "pool"),
)
_SELECTIONS_SEED: tuple[tuple[str, str, str], ...] = (
    ("had", "h", "主胜"),
    ("had", "d", "平"),
    ("had", "a", "客胜"),
    ("hhad", "h", "让球主胜"),
    ("hhad", "d", "让球平"),
    ("hhad", "a", "让球客胜"),
    ("crs", "0:0", "比分 0:0"),
    ("crs", "0:1", "比分 0:1"),
    ("crs", "0:2", "比分 0:2"),
    ("crs", "0:3", "比分 0:3"),
    ("crs", "0:4", "比分 0:4"),
    ("crs", "0:5", "比分 0:5"),
    ("crs", "1:0", "比分 1:0"),
    ("crs", "1:1", "比分 1:1"),
    ("crs", "1:2", "比分 1:2"),
    ("crs", "1:3", "比分 1:3"),
    ("crs", "1:4", "比分 1:4"),
    ("crs", "1:5", "比分 1:5"),
    ("crs", "2:0", "比分 2:0"),
    ("crs", "2:1", "比分 2:1"),
    ("crs", "2:2", "比分 2:2"),
    ("crs", "2:3", "比分 2:3"),
    ("crs", "2:4", "比分 2:4"),
    ("crs", "2:5", "比分 2:5"),
    ("crs", "3:0", "比分 3:0"),
    ("crs", "3:1", "比分 3:1"),
    ("crs", "3:2", "比分 3:2"),
    ("crs", "3:3", "比分 3:3"),
    ("crs", "4:0", "比分 4:0"),
    ("crs", "4:1", "比分 4:1"),
    ("crs", "4:2", "比分 4:2"),
    ("crs", "5:0", "比分 5:0"),
    ("crs", "5:1", "比分 5:1"),
    ("crs", "5:2", "比分 5:2"),
    ("crs", "h_other", "胜其他"),
    ("crs", "d_other", "平其他"),
    ("crs", "a_other", "负其他"),
    ("ttg", "0", "0 球"),
    ("ttg", "1", "1 球"),
    ("ttg", "2", "2 球"),
    ("ttg", "3", "3 球"),
    ("ttg", "4", "4 球"),
    ("ttg", "5", "5 球"),
    ("ttg", "6", "6 球"),
    ("ttg", "7", "7+ 球"),
    ("hafu", "hh", "胜胜"),
    ("hafu", "hd", "胜平"),
    ("hafu", "ha", "胜负"),
    ("hafu", "dh", "平胜"),
    ("hafu", "dd", "平平"),
    ("hafu", "da", "平负"),
    ("hafu", "ah", "负胜"),
    ("hafu", "ad", "负平"),
    ("hafu", "aa", "负负"),
    ("ttt14", "3", "胜"),
    ("ttt14", "1", "平"),
    ("ttt14", "0", "负"),
    ("pick9", "3", "胜"),
    ("pick9", "1", "平"),
    ("pick9", "0", "负"),
    ("goals4", "0:0", "比分 0:0"),
    ("goals4", "0:1", "比分 0:1"),
    ("goals4", "0:2", "比分 0:2"),
    ("goals4", "0:3", "比分 0:3"),
    ("goals4", "0:4", "比分 0:4"),
    ("goals4", "0:5", "比分 0:5"),
    ("goals4", "1:0", "比分 1:0"),
    ("goals4", "1:1", "比分 1:1"),
    ("goals4", "1:2", "比分 1:2"),
    ("goals4", "1:3", "比分 1:3"),
    ("goals4", "1:4", "比分 1:4"),
    ("goals4", "1:5", "比分 1:5"),
    ("goals4", "2:0", "比分 2:0"),
    ("goals4", "2:1", "比分 2:1"),
    ("goals4", "2:2", "比分 2:2"),
    ("goals4", "2:3", "比分 2:3"),
    ("goals4", "2:4", "比分 2:4"),
    ("goals4", "2:5", "比分 2:5"),
    ("goals4", "3:0", "比分 3:0"),
    ("goals4", "3:1", "比分 3:1"),
    ("goals4", "3:2", "比分 3:2"),
    ("goals4", "3:3", "比分 3:3"),
    ("goals4", "4:0", "比分 4:0"),
    ("goals4", "4:1", "比分 4:1"),
    ("goals4", "4:2", "比分 4:2"),
    ("goals4", "5:0", "比分 5:0"),
    ("goals4", "5:1", "比分 5:1"),
    ("goals4", "5:2", "比分 5:2"),
    ("goals4", "h_other", "胜其他"),
    ("goals4", "d_other", "平其他"),
    ("goals4", "a_other", "负其他"),
    ("htft6", "hh", "胜胜"),
    ("htft6", "hd", "胜平"),
    ("htft6", "ha", "胜负"),
    ("htft6", "dh", "平胜"),
    ("htft6", "dd", "平平"),
    ("htft6", "da", "平负"),
    ("htft6", "ah", "负胜"),
    ("htft6", "ad", "负平"),
    ("htft6", "aa", "负负"),
)

_WORKSTATION_TABLES_SET: frozenset[str] = frozenset(
    {
        "anchor_sentinel_weekly",
        "auto_paper_runs",
        "bankroll_events",
        "bet_execution_receipts",
        "bet_legs",
        "bet_price_timeline",
        "bet_slips",
        "bets",
        "blind_reviews",
        "clv_records",
        "combinations",
        "contraction_clock_readings",
        "contraction_transitions",
        "cost_ledger",
        "divergences",
        "edge_findings",
        "exploration_clock_anchor",
        "fixture_notes",
        "forecast_scores",
        "forecasts",
        "frozen_decision_divergences",
        "frozen_decisions",
        "haircut_calibrations",
        "hypothesis_attempts",
        "hypothesis_registry",
        "intel_observations",
        "llm_proposal_costs",
        "market_baseline_snapshots",
        "pool_picks",
        "quality_gate_events",
        "quality_gate_specs",
        "rescan_signal_events",
        "review_items",
        "settlement_revisions",
        "settlements",
        "shadow_retrain_events",
        "strategy_versions",
        "track2_snapshots",
        "version_transitions",
        "weekly_agent_state",
    }
)

_REFERENCE_TABLES_SET: frozenset[str] = frozenset(
    {
        "admin_match_exclusions",
        "competitions",
        "draw_reconciliation_runs",
        "draw_result_revisions",
        "draw_results",
        "fixtures",
        "identity_exclusions",
        "jc_identity_adjudications",
        "jc_srct_manual_variants",
        "markets",
        "match_codes",
        "parlay_formula_tables",
        "pool_state_quarantine",
        "propline_verified_binds",
        "quote_snapshot_exclusions",
        "quote_source_rescinds",
        "selections",
        "source_match_link_events",
        "source_match_links",
        "team_alias_freeze",
        "team_aliases",
        "teams",
        "uniform_result_observations",
        "venues",
    }
)

_CATALOG_TABLES_SET: frozenset[str] = frozenset(
    {
        "backtest_bets",
        "backtest_folds",
        "backtest_metrics",
        "backtest_predictions",
        "backtest_runs",
        "bronze_sid_backfill",
        "bronze_sids",
        "build_publications",
        "club_pedigree",
        "coach_change_events",
        "coach_change_samples",
        "corrupt_archive_quarantine",
        "dataset_watermarks",
        "decade_derive_state",
        "decade_match_context",
        "decade_team_schedule",
        "draw_sync_runs",
        "edge_observations",
        "face_derive_state",
        "forecast_coverage",
        "formation_family_facet",
        "freshness_shadow",
        "funnel_days",
        "funnel_fixture_days",
        "guardian_request_days",
        "guardian_sync_state",
        "had_quote_confirmations",
        "jc_backfill_days",
        "jc_shift_matches",
        "jc_srct_catalog",
        "jc_srct_catalog_state",
        "jc_srct_catalog_variants",
        "lottery_gov_beats",
        "lottery_gov_entries",
        "news_pit_beats",
        "news_pit_state",
        "odds_snapshots",
        "ops_alert_events",
        "pool_matches",
        "pool_periods",
        "pool_states",
        "pool_sync_runs",
        "prematch_standings",
        "price_deviation_ledger",
        "public_shares",
        "quote_confirmations",
        "quote_observations",
        "rag_fts",
        "raw_artifacts",
        "sale_statuses",
        "source_coverage",
        "srct_club_seasons",
        "srct_coach_tenures",
        "srct_day_status",
        "srct_deep_backfill_days",
        "srct_live_sid_partitions",
        "srct_night_summaries",
        "srct_player_impact",
        "srct_remat_lock",
        "srct_remat_lock_takeovers",
        "srct_remat_state",
        "srct_season_depth",
        "srct_season_probe_months",
        "srct_shift_matches",
        "tm_club_seasons",
        "tm_coach_sync_runs",
        "tm_coach_tenures",
    }
)

_RAG_EMBEDDINGS_TABLE_DDL: Final[str] = (
    "CREATE TABLE IF NOT EXISTS rag_embeddings (\n"
    "            namespace TEXT NOT NULL,\n"
    "            item_id TEXT NOT NULL,\n"
    "            model_id TEXT NOT NULL,\n"
    "            dim INTEGER NOT NULL,\n"
    "            vec TEXT NOT NULL,\n"
    "            content_hash TEXT NOT NULL,\n"
    "            embedded_at TEXT NOT NULL,\n"
    "            PRIMARY KEY (namespace, item_id, model_id)\n"
    "        ) STRICT"
)
_RAG_EMBEDDINGS_INDEX_DDL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS ix_rag_embeddings_ns_model\n"
    "            ON rag_embeddings (namespace, model_id)"
)
_RAG_FTS_TABLE_DDL: Final[str] = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(\n"
    "    namespace UNINDEXED,\n"
    "    item_id UNINDEXED,\n"
    "    content_hash UNINDEXED,\n"
    "    search_tokens,\n"
    "    tokenize = \"unicode61 tokenchars '-_'\"\n"
    ")"
)
_SRCT_PLAYER_IMPACT_TABLE_DDL: Final[str] = (
    "CREATE TABLE IF NOT EXISTS srct_player_impact (\n"
    "    sid TEXT NOT NULL,\n"
    "    player_id TEXT NOT NULL,\n"
    "    team_name TEXT NOT NULL,\n"
    "    side TEXT NOT NULL CHECK (side IN ('home', 'away')),\n"
    "    position TEXT NOT NULL DEFAULT '',\n"
    "    kickoff_utc TEXT NOT NULL,\n"
    "    minutes_played INTEGER NOT NULL CHECK (minutes_played >= 0 AND minutes_played <= 120),\n"
    "    started INTEGER NOT NULL CHECK (started IN (0, 1)),\n"
    "    on_pitch_net_npxg_per90 REAL NOT NULL,\n"
    "    on_pitch_net_goals_per90 REAL NOT NULL,\n"
    "    rolling_90d_matches INTEGER NOT NULL CHECK (rolling_90d_matches >= 0),\n"
    "    rolling_90d_minutes INTEGER NOT NULL CHECK (rolling_90d_minutes >= 0),\n"
    "    rolling_90d_starter_minutes INTEGER NOT NULL CHECK (rolling_90d_starter_minutes >= 0),\n"
    "    rolling_90d_starter_share REAL NOT NULL CHECK (rolling_90d_starter_share >= 0 AND rolling_90d_starter_share <= 1),\n"
    "    impact_score REAL NOT NULL,\n"
    "    impact_uncertainty REAL NOT NULL CHECK (impact_uncertainty >= 0),\n"
    "    rookie_or_unknown_prior INTEGER NOT NULL CHECK (rookie_or_unknown_prior IN (0, 1)),\n"
    "    red_minutes_exposed INTEGER NOT NULL CHECK (red_minutes_exposed >= 0),\n"
    "    source_version TEXT NOT NULL,\n"
    "    materialized_at TEXT NOT NULL,\n"
    "    PRIMARY KEY (sid, player_id)\n"
    ") STRICT"
)
_SRCT_PLAYER_IMPACT_PLAYER_INDEX_DDL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS idx_srct_player_impact_player_kickoff\n"
    "    ON srct_player_impact (player_id, kickoff_utc)"
)
_SRCT_PLAYER_IMPACT_TEAM_INDEX_DDL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS idx_srct_player_impact_team_kickoff\n"
    "    ON srct_player_impact (team_name, kickoff_utc)"
)
_POOL_MATCHES_SOURCE_INDEX_DDL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS idx_pool_matches_source_match_id\n"
    "    ON pool_matches(source_match_id) WHERE source_match_id IS NOT NULL"
)
_RAW_ARTIFACTS_FETCHED_AT_INDEX_DDL: Final[str] = (
    "CREATE INDEX IF NOT EXISTS idx_raw_artifacts_fetched_at\n"
    "    ON raw_artifacts(fetched_at)"
)

DOMAIN_TABLES: Final[dict[StorageDomain, frozenset[str]]] = {
    "workstation": _WORKSTATION_TABLES_SET,
    "reference": _REFERENCE_TABLES_SET,
    "catalog": _CATALOG_TABLES_SET,
}

_WORKSTATION_TABLE_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS anchor_sentinel_weekly (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            iso_year INTEGER NOT NULL,\n            iso_week INTEGER NOT NULL,\n            axis TEXT NOT NULL,\n            status TEXT NOT NULL\n                CHECK (status IN ('ok', 'warn', 'alert', 'insufficient')),\n            n_fixtures INTEGER NOT NULL,\n            metrics_json TEXT NOT NULL CHECK (json_valid(metrics_json)),\n            note TEXT,\n            computed_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"auto_paper_runs\" (\n                business_date TEXT NOT NULL,\n                anchor_label TEXT NOT NULL,\n                strategy TEXT NOT NULL DEFAULT 'auto-v1',\n                ran_at TEXT NOT NULL,\n                candidates INTEGER NOT NULL DEFAULT 0,\n                bets INTEGER NOT NULL DEFAULT 0,\n                slips INTEGER NOT NULL DEFAULT 0,\n                zero_note TEXT,\n                detail_json TEXT CHECK (detail_json IS NULL OR json_valid(detail_json)),\n                PRIMARY KEY (business_date, anchor_label, strategy)\n            ) STRICT",
    "CREATE TABLE IF NOT EXISTS bankroll_events (\n        id INTEGER PRIMARY KEY,\n        occurred_at TEXT NOT NULL,\n        kind TEXT NOT NULL\n            CHECK (kind IN ('deposit', 'withdraw', 'bet_stake', 'bet_payout', 'cost')),\n        amount_cents INTEGER NOT NULL,\n        balance_after_cents INTEGER NOT NULL,\n        bet_id INTEGER REFERENCES bets(id),\n        slip_id INTEGER REFERENCES bet_slips(id),\n        note TEXT\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS bet_execution_receipts (\n        id INTEGER PRIMARY KEY,\n        bet_id INTEGER NOT NULL UNIQUE REFERENCES bets(id),\n        slip_id INTEGER REFERENCES bet_slips(id),\n        outcome TEXT NOT NULL CHECK (outcome IN ('purchased', 'aborted_below_floor')),\n        decision_joint_odds REAL NOT NULL CHECK (decision_joint_odds > 1),\n        walk_away_floor REAL,\n        terminal_odds REAL NOT NULL CHECK (terminal_odds > 1),\n        slippage_odds REAL NOT NULL,\n        slippage_ev_delta REAL,\n        printed_stake_cents INTEGER CHECK (printed_stake_cents IS NULL OR printed_stake_cents >= 200),\n        printed_at TEXT,\n        bankroll_delta_cents INTEGER NOT NULL DEFAULT 0,\n        note TEXT,\n        recorded_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS bet_legs (\n        id INTEGER PRIMARY KEY,\n        bet_id INTEGER NOT NULL REFERENCES bets(id),\n        fixture_id INTEGER NOT NULL,\n        market_code TEXT NOT NULL,\n        selection_code TEXT NOT NULL,\n        locked_odds REAL NOT NULL CHECK (locked_odds > 0),\n        snapshot_id INTEGER,\n        meta TEXT, actual_odds REAL,\n        observation_sha256 TEXT,\n        quote_source TEXT,\n        quote_observed_at TEXT\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS bet_price_timeline (\n            id INTEGER PRIMARY KEY,\n            bet_id INTEGER NOT NULL REFERENCES bets(id),\n            fixture_id INTEGER NOT NULL,\n            selection_code TEXT NOT NULL,\n            stage TEXT NOT NULL\n                CHECK (stage IN ('discovery', 'decision', 'confirm', 'ticket')),\n            odds REAL,\n            snapshot_id INTEGER,\n            recorded_at TEXT NOT NULL,\n            observation_sha256 TEXT,\n            quote_source TEXT,\n            quote_observed_at TEXT,\n            UNIQUE (bet_id, fixture_id, stage)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS bet_slips (\n        id INTEGER PRIMARY KEY,\n        mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),\n        source TEXT NOT NULL DEFAULT 'manual',\n        pool_period_id INTEGER,\n        pool_market_code TEXT,\n        placed_at TEXT,\n        note TEXT,\n        created_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS bets (\n        id INTEGER PRIMARY KEY,\n        slip_id INTEGER REFERENCES bet_slips(id),\n        mode TEXT NOT NULL CHECK (mode IN ('paper', 'live')),\n        market_kind TEXT NOT NULL CHECK (market_kind IN ('fixed', 'pool')),\n        purchased INTEGER NOT NULL DEFAULT 0,\n        stake_cents INTEGER NOT NULL CHECK (stake_cents >= 0),\n        placed_at TEXT,\n        created_at TEXT NOT NULL,\n        status TEXT NOT NULL DEFAULT 'open'\n            CHECK (status IN ('open', 'won', 'lost', 'void', 'partial')),\n        payout_cents INTEGER,\n        profit_cents INTEGER,\n        settled_at TEXT,\n        strategy_version TEXT,\n        actual_stake_cents INTEGER,\n        snap_prob_consensus REAL,\n        snap_prob_model REAL,\n        snap_ev_consensus REAL,\n        snap_ev_model REAL,\n        price_source TEXT,\n        client_request_id TEXT,\n        intent_fingerprint TEXT,\n        edge_source TEXT,\n        clv REAL,\n        decision_stage TEXT NOT NULL DEFAULT 'draft'\n            CHECK (decision_stage IN ('draft', 'locked_paper', 'purchased_live')),\n        cancelled_at TEXT,\n        cancel_reason TEXT\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS blind_reviews (\n            id INTEGER PRIMARY KEY,\n            cycle TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            choice TEXT NOT NULL CHECK (choice IN ('ml', 'llm')),\n            note TEXT,\n            created_at TEXT NOT NULL,\n            UNIQUE (cycle, fixture_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"clv_records\" (\n            id INTEGER PRIMARY KEY,\n            bet_id INTEGER NOT NULL REFERENCES bets(id),\n            fixture_id INTEGER NOT NULL,\n            market_code TEXT NOT NULL,\n            selection_code TEXT NOT NULL,\n            taken_odds REAL NOT NULL,\n            close_prob REAL NOT NULL,\n            clv_prob REAL NOT NULL,\n            close_source TEXT NOT NULL\n                CHECK (close_source IN ('odds_api_closing', 'fd_psc',\n                                        'srct_1x2_closing')),\n            minutes_to_kickoff REAL,\n            computed_at TEXT NOT NULL,\n            close_basis TEXT,\n            UNIQUE (bet_id, fixture_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS combinations (\n        id INTEGER PRIMARY KEY,\n        slip_id INTEGER NOT NULL REFERENCES bet_slips(id),\n        seq INTEGER NOT NULL,\n        stake_cents INTEGER NOT NULL,\n        selections TEXT NOT NULL CHECK (json_valid(selections)),\n        hit INTEGER,\n        payout_cents INTEGER,\n        quarantine_reason TEXT,\n        UNIQUE (slip_id, seq)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS contraction_clock_readings (\n            id INTEGER PRIMARY KEY,\n            clock TEXT NOT NULL CHECK (clock IN ('clv_main', 'exploration')),\n            window_start TEXT NOT NULL,\n            window_end TEXT NOT NULL,\n            n INTEGER NOT NULL,\n            value REAL NOT NULL,\n            se REAL,\n            fired INTEGER NOT NULL CHECK (fired IN (0, 1)),\n            detail TEXT,\n            ts TEXT NOT NULL,\n            UNIQUE (clock, window_end)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS contraction_transitions (\n            id INTEGER PRIMARY KEY,\n            level TEXT NOT NULL CHECK (level IN ('L0', 'L1', 'L2', 'L3', 'L4')),\n            actor TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            ts TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS cost_ledger (\n        id INTEGER PRIMARY KEY,\n        occurred_at TEXT NOT NULL,\n        category TEXT NOT NULL,\n        units REAL NOT NULL DEFAULT 1,\n        amount_cents INTEGER NOT NULL DEFAULT 0,\n        note TEXT,\n        meta TEXT CHECK (meta IS NULL OR json_valid(meta))\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS divergences (\n        id INTEGER PRIMARY KEY,\n        fixture_id INTEGER NOT NULL,\n        metric TEXT NOT NULL,\n        reference TEXT NOT NULL,\n        value REAL NOT NULL,\n        computed_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS edge_findings (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            scanner TEXT NOT NULL,\n            segment_key TEXT NOT NULL,\n            metric_value REAL NOT NULL,\n            n INTEGER NOT NULL,\n            se REAL NOT NULL,\n            window TEXT NOT NULL,\n            status TEXT NOT NULL DEFAULT 'new'\n                CHECK (status IN ('new', 'promoted', 'dead')),\n            found_at TEXT NOT NULL,\n            notes TEXT,\n            UNIQUE (scanner, segment_key, window)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS exploration_clock_anchor (\n            id INTEGER PRIMARY KEY CHECK (id = 1),\n            anchor_date TEXT NOT NULL,\n            actor TEXT NOT NULL,\n            ts TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS fixture_notes (\n        id INTEGER PRIMARY KEY,\n        fixture_id INTEGER NOT NULL,\n        note_kind TEXT NOT NULL CHECK (note_kind IN ('prematch', 'postmatch')),\n        body TEXT NOT NULL CHECK (length(trim(body)) > 0),\n        created_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS forecast_scores (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            fixture_id INTEGER NOT NULL,\n            market TEXT NOT NULL CHECK (market IN ('had','hhad','ttg','crs','hafu')),\n            month_key TEXT NOT NULL,\n            kickoff_utc TEXT NOT NULL,\n            competition TEXT NOT NULL,\n            score_version TEXT NOT NULL,\n            forecast_id INTEGER NOT NULL,\n            model_metric REAL,\n            model_logloss REAL,\n            jc_baseline_metric REAL,\n            eu_baseline_metric REAL,\n            diff_jc REAL,\n            diff_eu REAL,\n            pred_prob_outcome REAL,\n            outcome TEXT NOT NULL,\n            hhad_goal_line REAL,\n            skip_reason TEXT,\n            result_fingerprint TEXT NOT NULL,\n            scored_at TEXT NOT NULL,\n            UNIQUE (fixture_id, market, score_version)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"forecasts\" (\n                id INTEGER PRIMARY KEY,\n                fixture_id INTEGER NOT NULL,\n                track TEXT NOT NULL CHECK (track IN ('ml', 'llm', 'fused', 'shadow', 'canonical')),\n                model_version TEXT NOT NULL,\n                issued_at TEXT NOT NULL,\n                content_hash TEXT NOT NULL,\n                payload TEXT NOT NULL CHECK (json_valid(payload)),\n                strategy_version_id INTEGER REFERENCES strategy_versions(id),\n                UNIQUE (fixture_id, track, content_hash)\n            ) STRICT",
    "CREATE TABLE IF NOT EXISTS frozen_decision_divergences (\n            id INTEGER PRIMARY KEY,\n            business_date TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            selection_code TEXT NOT NULL,\n            stored_decision TEXT NOT NULL,\n            stored_reason TEXT NOT NULL,\n            stored_rule_version TEXT NOT NULL,\n            recomputed_decision TEXT NOT NULL,\n            recomputed_reason TEXT NOT NULL,\n            rule_version TEXT NOT NULL,\n            detected_at TEXT NOT NULL,\n            UNIQUE (business_date, fixture_id, selection_code,\n                    stored_decision, recomputed_decision)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS frozen_decisions (\n            id INTEGER PRIMARY KEY,\n            business_date TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            selection_code TEXT NOT NULL,\n            decision TEXT NOT NULL CHECK (decision IN ('would_bet', 'not')),\n            reason_code TEXT NOT NULL,\n            rule_version TEXT NOT NULL,\n            as_of TEXT NOT NULL,\n            odds REAL,\n            p_sharp REAL,\n            value_proxy REAL,\n            drift_after_lock REAL,\n            p_sharp_close REAL,\n            settled_outcome TEXT,\n            settled_profit REAL,\n            reconciled_at TEXT, anchor_ref TEXT, close_ref TEXT, close_reconciled_at TEXT,\n            UNIQUE (business_date, fixture_id, selection_code)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS haircut_calibrations (\n        id INTEGER PRIMARY KEY,\n        scope TEXT NOT NULL,\n        market_code TEXT NOT NULL,\n        source_era TEXT NOT NULL DEFAULT 'odds_api'\n            CHECK (source_era IN ('odds_api', 'srct', 'jc_sp')),\n        haircut REAL NOT NULL,\n        n_samples INTEGER NOT NULL,\n        quartiles TEXT NOT NULL,\n        source TEXT NOT NULL CHECK (source IN ('calibrated', 'default')),\n        computed_at TEXT NOT NULL, n_fixtures INTEGER\n            NOT NULL DEFAULT 0, method_version TEXT\n            NOT NULL DEFAULT 'shin_mean_v0',\n        UNIQUE (scope, market_code, source_era)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS hypothesis_attempts (\n            id INTEGER PRIMARY KEY,\n            h_id TEXT NOT NULL REFERENCES hypothesis_registry(h_id),\n            window_key TEXT NOT NULL,\n            scanner TEXT,\n            note TEXT,\n            ts TEXT NOT NULL,\n            UNIQUE (h_id, window_key)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS hypothesis_registry (\n            id INTEGER PRIMARY KEY,\n            h_id TEXT NOT NULL UNIQUE,\n            family TEXT NOT NULL,\n            statement TEXT NOT NULL,\n            judgement TEXT NOT NULL,\n            data_face TEXT NOT NULL,\n            expected_n TEXT NOT NULL,\n            ledger_ref TEXT NOT NULL,\n            attempt_count INTEGER NOT NULL DEFAULT 0,\n            first_registered_at TEXT NOT NULL,\n            frozen_at TEXT NOT NULL,\n            status TEXT NOT NULL CHECK (\n                status IN ('registered', 'running', 'supported', 'refuted')),\n            status_actor TEXT NOT NULL,\n            status_reason TEXT NOT NULL,\n            status_changed_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS intel_observations (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            kind TEXT NOT NULL,\n            text TEXT NOT NULL,\n            source TEXT NOT NULL,\n            collected_at TEXT NOT NULL,\n            collector TEXT NOT NULL,\n            raw_payload TEXT NOT NULL,\n            raw_hash TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            UNIQUE (fixture_id, collector, raw_hash)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS llm_proposal_costs (\n        id INTEGER PRIMARY KEY,\n        proposal_id TEXT NOT NULL,\n        phase TEXT NOT NULL CHECK (phase IN ('generate', 'critique')),\n        model TEXT NOT NULL,\n        prompt_tokens INTEGER NOT NULL,\n        completion_tokens INTEGER NOT NULL,\n        cost_cents INTEGER NOT NULL,\n        ts TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS market_baseline_snapshots (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            business_date TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            anchor_label TEXT NOT NULL,\n            cutoff_at TEXT NOT NULL,\n            source TEXT NOT NULL,\n            market TEXT NOT NULL,\n            prices TEXT NOT NULL,\n            observed_at TEXT,\n            sale_state TEXT,\n            created_at TEXT NOT NULL, evidence TEXT,\n            UNIQUE (business_date, fixture_id, anchor_label, source, market)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_picks (\n        id INTEGER PRIMARY KEY,\n        slip_id INTEGER NOT NULL REFERENCES bet_slips(id),\n        match_seq INTEGER NOT NULL,\n        fixture_id INTEGER,\n        selection_code TEXT NOT NULL,\n        is_banker INTEGER NOT NULL DEFAULT 0 CHECK (is_banker IN (0, 1)),\n        UNIQUE (slip_id, match_seq, selection_code)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS quality_gate_events (\n            id INTEGER PRIMARY KEY,\n            challenger_version_id INTEGER NOT NULL REFERENCES strategy_versions(id),\n            champion_version_id INTEGER REFERENCES strategy_versions(id),\n            metric_name TEXT NOT NULL,\n            champion_run_id INTEGER NOT NULL,\n            challenger_run_id INTEGER NOT NULL,\n            window_era TEXT NOT NULL,\n            n_paired INTEGER NOT NULL,\n            metric_champion REAL,\n            metric_challenger REAL,\n            diff REAL,\n            dm_stat REAL,\n            p_one_sided REAL,\n            passed INTEGER NOT NULL CHECK (passed IN (0, 1)),\n            hang_reason TEXT NOT NULL,\n            detail TEXT NOT NULL,\n            ts TEXT NOT NULL, n_champion_window INTEGER, n_challenger_window INTEGER, paired_ratio REAL,\n            UNIQUE (challenger_version_id, champion_run_id, challenger_run_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS quality_gate_specs (\n            id INTEGER PRIMARY KEY,\n            challenger_version_id INTEGER NOT NULL REFERENCES strategy_versions(id),\n            metric_name TEXT NOT NULL,\n            alpha REAL NOT NULL,\n            min_paired INTEGER NOT NULL,\n            window_era TEXT NOT NULL,\n            frozen_at TEXT NOT NULL,\n            UNIQUE (challenger_version_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS rescan_signal_events (\n            id INTEGER PRIMARY KEY,\n            signal TEXT NOT NULL CHECK (\n                signal IN ('odds_psi', 'jc_rules', 'league_mix', 'quarterly_sweep')),\n            period TEXT NOT NULL,\n            status TEXT NOT NULL CHECK (\n                status IN ('ok', 'fired', 'insufficient', 'unwired')),\n            detail TEXT NOT NULL,\n            evaluated_at TEXT NOT NULL,\n            UNIQUE (signal, period)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS review_items (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            route TEXT NOT NULL CHECK (route IN ('pre_match', 'post_settle')),\n            js_value REAL,\n            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done')),\n            verdict TEXT\n                CHECK (verdict IN ('key_contribution', 'irrelevant', 'misleading')\n                       OR verdict IS NULL),\n            note TEXT,\n            created_at TEXT NOT NULL,\n            decided_at TEXT,\n            UNIQUE (fixture_id, route)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS settlement_revisions (\n            id INTEGER PRIMARY KEY,\n            settlement_id INTEGER NOT NULL REFERENCES settlements(id),\n            previous TEXT,\n            replacement TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            recorded_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS settlements (\n        id INTEGER PRIMARY KEY,\n        bet_id INTEGER UNIQUE REFERENCES bets(id),\n        slip_id INTEGER UNIQUE REFERENCES bet_slips(id),\n        status TEXT NOT NULL CHECK (status IN ('won', 'lost', 'void', 'partial')),\n        stake_cents INTEGER NOT NULL,\n        payout_cents INTEGER NOT NULL,\n        profit_cents INTEGER NOT NULL,\n        detail TEXT NOT NULL CHECK (json_valid(detail)),\n        computed_at TEXT NOT NULL,\n        CHECK ((bet_id IS NULL) <> (slip_id IS NULL))\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS shadow_retrain_events (\n            id INTEGER PRIMARY KEY,\n            period TEXT NOT NULL,\n            reason TEXT NOT NULL CHECK (reason IN ('drift', 'monthly')),\n            outcome TEXT NOT NULL CHECK (outcome IN (\n                'registered', 'no_change', 'no_live_champion', 'no_traffic',\n                'skipped_contraction')),\n            challenger_version_id INTEGER REFERENCES strategy_versions(id),\n            drift_detail TEXT,\n            detail TEXT NOT NULL,\n            ts TEXT NOT NULL,\n            UNIQUE (period, reason, challenger_version_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS strategy_versions (\n            id INTEGER PRIMARY KEY,\n            estimator_version TEXT NOT NULL,\n            calibration_version TEXT NOT NULL,\n            params_version TEXT NOT NULL,\n            label TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            UNIQUE (estimator_version, calibration_version, params_version)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS track2_snapshots (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            snap_type TEXT NOT NULL CHECK (snap_type IN ('24h', '12h')),\n            target_instant TEXT NOT NULL,\n            captured_at TEXT NOT NULL,\n            late_flag INTEGER NOT NULL DEFAULT 0,\n            purchasable INTEGER NOT NULL,\n            purchasable_reason TEXT,\n            jc_odds_h REAL, jc_odds_d REAL, jc_odds_a REAL,\n            jc_age_seconds REAL,\n            anchor_ref TEXT,\n            p_sharp_h REAL, p_sharp_d REAL, p_sharp_a REAL,\n            value_proxy_h REAL, value_proxy_d REAL, value_proxy_a REAL,\n            UNIQUE (fixture_id, snap_type)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS version_transitions (\n            id INTEGER PRIMARY KEY,\n            version_id INTEGER NOT NULL REFERENCES strategy_versions(id),\n            from_state TEXT CHECK (\n                from_state IN ('registered', 'shadow', 'probe', 'candidate',\n                               'live-paper', 'live-real', 'demoted', 'retired')),\n            to_state TEXT NOT NULL CHECK (\n                to_state IN ('registered', 'shadow', 'probe', 'candidate',\n                             'live-paper', 'live-real', 'demoted', 'retired')),\n            reason TEXT NOT NULL,\n            actor TEXT NOT NULL,\n            ts TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS weekly_agent_state (\n            face TEXT PRIMARY KEY,\n            updated_at TEXT NOT NULL,\n            stats TEXT NOT NULL\n        ) STRICT",
)
_WORKSTATION_INDEX_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_bet_execution_receipts_recorded_at ON bet_execution_receipts(recorded_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_bets_client_request_id\n        ON bets(client_request_id) WHERE client_request_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_bets_decision_stage_status\n        ON bets (decision_stage, status)",
    "CREATE INDEX IF NOT EXISTS idx_fixture_notes_fixture_created ON fixture_notes(fixture_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_frozen_decisions_date ON frozen_decisions (business_date)",
    "CREATE INDEX IF NOT EXISTS idx_frozen_divergences_date ON frozen_decision_divergences (business_date)",
    "CREATE INDEX IF NOT EXISTS idx_intel_fixture ON intel_observations(fixture_id)",
    "CREATE INDEX IF NOT EXISTS idx_review_open ON review_items(status, route)",
    "CREATE INDEX IF NOT EXISTS idx_track2_snapshots_fixture ON track2_snapshots (fixture_id)",
    "CREATE INDEX IF NOT EXISTS ix_anchor_sentinel_week\n            ON anchor_sentinel_weekly (iso_year, iso_week, axis, id)",
    "CREATE INDEX IF NOT EXISTS ix_hypothesis_attempts\n            ON hypothesis_attempts (h_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_llm_proposal_costs_pid\n        ON llm_proposal_costs (proposal_id)",
    "CREATE INDEX IF NOT EXISTS ix_quality_gate_events_ts\n            ON quality_gate_events (ts)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_shadow_retrain_skip_absorb\n            ON shadow_retrain_events (period, reason, outcome)\n            WHERE challenger_version_id IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_version_transitions\n            ON version_transitions (version_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_bankroll_events_bet_id ON bankroll_events(bet_id)",
    "CREATE INDEX IF NOT EXISTS idx_bankroll_events_slip_id ON bankroll_events(slip_id)",
    "CREATE INDEX IF NOT EXISTS idx_bet_execution_receipts_slip_id ON bet_execution_receipts(slip_id)",
    "CREATE INDEX IF NOT EXISTS idx_bet_legs_bet_id ON bet_legs(bet_id)",
    "CREATE INDEX IF NOT EXISTS idx_bets_slip_id ON bets(slip_id)",
    "CREATE INDEX IF NOT EXISTS idx_forecasts_strategy_version_id ON forecasts(strategy_version_id)",
    "CREATE INDEX IF NOT EXISTS idx_quality_gate_events_champion_version_id ON quality_gate_events(champion_version_id)",
    "CREATE INDEX IF NOT EXISTS idx_settlement_revisions_settlement_id ON settlement_revisions(settlement_id)",
    "CREATE INDEX IF NOT EXISTS idx_shadow_retrain_events_challenger_version_id ON shadow_retrain_events(challenger_version_id)",
)
_WORKSTATION_TRIGGER_DDL: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS bet_execution_receipts_no_delete\n            BEFORE DELETE ON bet_execution_receipts\n            BEGIN SELECT RAISE(ABORT, 'bet_execution_receipts is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS bet_execution_receipts_no_update\n            BEFORE UPDATE ON bet_execution_receipts\n            BEGIN SELECT RAISE(ABORT, 'bet_execution_receipts is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS contraction_clock_readings_no_delete\n                BEFORE DELETE ON contraction_clock_readings\n                BEGIN SELECT RAISE(ABORT, 'contraction_clock_readings is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS contraction_clock_readings_no_update\n                BEFORE UPDATE ON contraction_clock_readings\n                BEGIN SELECT RAISE(ABORT, 'contraction_clock_readings is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS contraction_transitions_no_delete\n                BEFORE DELETE ON contraction_transitions\n                BEGIN SELECT RAISE(ABORT, 'contraction_transitions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS contraction_transitions_no_update\n                BEFORE UPDATE ON contraction_transitions\n                BEGIN SELECT RAISE(ABORT, 'contraction_transitions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS exploration_clock_anchor_no_delete\n                BEFORE DELETE ON exploration_clock_anchor\n                BEGIN SELECT RAISE(ABORT, 'exploration_clock_anchor is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS exploration_clock_anchor_no_update\n                BEFORE UPDATE ON exploration_clock_anchor\n                BEGIN SELECT RAISE(ABORT, 'exploration_clock_anchor is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS fixture_notes_no_delete\n            BEFORE DELETE ON fixture_notes\n            BEGIN SELECT RAISE(ABORT, 'fixture_notes is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS fixture_notes_no_update\n            BEFORE UPDATE ON fixture_notes\n            BEGIN SELECT RAISE(ABORT, 'fixture_notes is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS hypothesis_attempts_no_delete\n            BEFORE DELETE ON hypothesis_attempts\n            BEGIN SELECT RAISE(ABORT, 'hypothesis_attempts is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS hypothesis_attempts_no_update\n            BEFORE UPDATE ON hypothesis_attempts\n            BEGIN SELECT RAISE(ABORT, 'hypothesis_attempts is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS hypothesis_registry_frozen_fields\n        BEFORE UPDATE ON hypothesis_registry\n        WHEN old.h_id != new.h_id OR old.family != new.family\n          OR old.statement != new.statement OR old.judgement != new.judgement\n          OR old.data_face != new.data_face OR old.expected_n != new.expected_n\n          OR old.ledger_ref != new.ledger_ref\n          OR old.first_registered_at != new.first_registered_at\n          OR old.frozen_at != new.frozen_at\n          OR old.attempt_count > new.attempt_count\n        BEGIN SELECT RAISE(\n            ABORT, 'hypothesis_registry prereg fields are frozen (改预测=新 h_id)'); END",
    "CREATE TRIGGER IF NOT EXISTS hypothesis_registry_no_delete\n        BEFORE DELETE ON hypothesis_registry\n        BEGIN SELECT RAISE(ABORT, 'hypothesis_registry is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS intel_observations_no_delete\n            BEFORE DELETE ON intel_observations\n            BEGIN SELECT RAISE(ABORT, 'intel_observations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS intel_observations_no_update\n            BEFORE UPDATE ON intel_observations\n            BEGIN SELECT RAISE(ABORT, 'intel_observations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS llm_proposal_costs_no_delete\n                BEFORE DELETE ON llm_proposal_costs\n                BEGIN SELECT RAISE(ABORT, 'llm_proposal_costs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS llm_proposal_costs_no_update\n                BEFORE UPDATE ON llm_proposal_costs\n                BEGIN SELECT RAISE(ABORT, 'llm_proposal_costs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quality_gate_events_no_delete\n                BEFORE DELETE ON quality_gate_events\n                BEGIN SELECT RAISE(ABORT, 'quality_gate_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quality_gate_events_no_update\n                BEFORE UPDATE ON quality_gate_events\n                BEGIN SELECT RAISE(ABORT, 'quality_gate_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quality_gate_specs_no_delete\n                BEFORE DELETE ON quality_gate_specs\n                BEGIN SELECT RAISE(ABORT, 'quality_gate_specs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quality_gate_specs_no_update\n                BEFORE UPDATE ON quality_gate_specs\n                BEGIN SELECT RAISE(ABORT, 'quality_gate_specs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS rescan_signal_events_no_delete\n            BEFORE DELETE ON rescan_signal_events\n            BEGIN SELECT RAISE(ABORT, 'rescan_signal_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS rescan_signal_events_no_update\n            BEFORE UPDATE ON rescan_signal_events\n            BEGIN SELECT RAISE(ABORT, 'rescan_signal_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS settlement_revisions_no_delete\n                BEFORE DELETE ON settlement_revisions\n                BEGIN SELECT RAISE(ABORT, 'revision history is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS settlement_revisions_no_update\n                BEFORE UPDATE ON settlement_revisions\n                BEGIN SELECT RAISE(ABORT, 'revision history is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS shadow_retrain_events_no_delete\n            BEFORE DELETE ON shadow_retrain_events\n            BEGIN SELECT RAISE(ABORT, 'shadow_retrain_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS shadow_retrain_events_no_update\n            BEFORE UPDATE ON shadow_retrain_events\n            BEGIN SELECT RAISE(ABORT, 'shadow_retrain_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS strategy_versions_no_delete\n                BEFORE DELETE ON strategy_versions\n                BEGIN SELECT RAISE(ABORT, 'strategy_versions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS strategy_versions_no_update\n                BEFORE UPDATE ON strategy_versions\n                BEGIN SELECT RAISE(ABORT, 'strategy_versions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_frozen_div_no_delete BEFORE delete ON frozen_decision_divergences BEGIN SELECT RAISE(ABORT, '分歧账追加不可改写'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_frozen_div_no_update BEFORE update ON frozen_decision_divergences BEGIN SELECT RAISE(ABORT, '分歧账追加不可改写'); END",
    "CREATE TRIGGER IF NOT EXISTS version_transitions_no_delete\n                BEFORE DELETE ON version_transitions\n                BEGIN SELECT RAISE(ABORT, 'version_transitions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS version_transitions_no_update\n                BEFORE UPDATE ON version_transitions\n                BEGIN SELECT RAISE(ABORT, 'version_transitions is append-only'); END",
)

_REFERENCE_TABLE_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS admin_match_exclusions (\n            id INTEGER PRIMARY KEY,\n            competition TEXT NOT NULL,\n            team TEXT NOT NULL,\n            date_start TEXT NOT NULL,\n            date_end TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            UNIQUE (competition, team, date_start, date_end)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS competitions (\n        id INTEGER PRIMARY KEY,\n        name TEXT NOT NULL UNIQUE,\n        tier TEXT NOT NULL DEFAULT 'tier2'\n            CHECK (tier IN ('tier1', 'tier2', 'excluded')),\n        odds_api_sport_key TEXT,\n        api_football_league_id INTEGER,\n        created_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS draw_reconciliation_runs (\n            id INTEGER PRIMARY KEY,\n            source TEXT NOT NULL,\n            observed_at TEXT NOT NULL,\n            business_dates TEXT NOT NULL,\n            compared INTEGER NOT NULL DEFAULT 0,\n            consistent INTEGER NOT NULL DEFAULT 0,\n            score_mismatch INTEGER NOT NULL DEFAULT 0,\n            void_mismatch INTEGER NOT NULL DEFAULT 0,\n            missing_result INTEGER NOT NULL DEFAULT 0,\n            unmatched INTEGER NOT NULL DEFAULT 0,\n            pending_manual TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS draw_result_revisions (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),\n            previous TEXT NOT NULL,\n            replacement TEXT NOT NULL,\n            reason TEXT NOT NULL CHECK(length(trim(reason)) > 0),\n            recorded_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS draw_results (\n        id INTEGER PRIMARY KEY,\n        fixture_id INTEGER NOT NULL UNIQUE REFERENCES fixtures(id),\n        home_goals INTEGER NOT NULL CHECK (home_goals >= 0),\n        away_goals INTEGER NOT NULL CHECK (away_goals >= 0),\n        half_home_goals INTEGER,\n        half_away_goals INTEGER,\n        void INTEGER NOT NULL DEFAULT 0,\n        void_reason TEXT,\n        source TEXT NOT NULL,\n        published_at TEXT,\n        created_at TEXT NOT NULL\n    , first_seen_at TEXT, published_precision TEXT, publish_evidence TEXT) STRICT",
    "CREATE TABLE IF NOT EXISTS fixtures (\n        id INTEGER PRIMARY KEY,\n        competition_id INTEGER NOT NULL REFERENCES competitions(id),\n        kickoff_utc TEXT NOT NULL,\n        home_team_id INTEGER NOT NULL REFERENCES teams(id),\n        away_team_id INTEGER NOT NULL REFERENCES teams(id),\n        stage TEXT,\n        odds_api_event_id TEXT,\n        odds_api_sport_key TEXT,\n        join_method TEXT\n            CHECK (join_method IN ('time_window', 'manual') OR join_method IS NULL),\n        joined_at TEXT, propline_event_id TEXT, propline_sport_key TEXT,\n        UNIQUE (competition_id, kickoff_utc, home_team_id, away_team_id)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS identity_exclusions (\n            id INTEGER PRIMARY KEY,\n            created_at TEXT NOT NULL,\n            kind TEXT NOT NULL\n                CHECK (kind IN ('propline_binding', 'alias', 'quote_source')),\n            fixture_id INTEGER NOT NULL DEFAULT 0,\n            event_id TEXT NOT NULL DEFAULT '',\n            team_id INTEGER NOT NULL DEFAULT 0,\n            alias TEXT NOT NULL DEFAULT '',\n            source TEXT NOT NULL DEFAULT '',\n            reason TEXT NOT NULL,\n            evidence_ref TEXT NOT NULL,\n            UNIQUE (kind, fixture_id, event_id, team_id, alias, source)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"jc_identity_adjudications\" (\n            id INTEGER PRIMARY KEY,\n            subject TEXT NOT NULL,\n            kind TEXT NOT NULL CHECK (\n                kind IN ('catalog_link', 'settlement_conflict', 'dual_claim',\n                         'xg_pending', 'admin_flag', 'catalog_orientation')\n            ),\n            decision TEXT NOT NULL CHECK (\n                decision IN ('confirm', 'withdraw', 'force_link', 'defer')\n            ),\n            sid TEXT,\n            reason TEXT NOT NULL,\n            evidence_ref TEXT NOT NULL,\n            decided_by TEXT NOT NULL,\n            decided_at TEXT NOT NULL,\n            supersedes INTEGER REFERENCES \"jc_identity_adjudications\"(id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_srct_manual_variants (\n            id INTEGER PRIMARY KEY,\n            jc_name TEXT NOT NULL,\n            srct_name TEXT NOT NULL,\n            evidence_ref TEXT NOT NULL,\n            decided_by TEXT NOT NULL,\n            decided_at TEXT NOT NULL,\n            note TEXT,\n            UNIQUE (jc_name, srct_name)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS markets (\n        code TEXT PRIMARY KEY,\n        name TEXT NOT NULL,\n        kind TEXT NOT NULL CHECK (kind IN ('fixed', 'pool'))\n    ) STRICT, WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS match_codes (\n        id INTEGER PRIMARY KEY,\n        fixture_id INTEGER NOT NULL REFERENCES fixtures(id),\n        kind TEXT NOT NULL CHECK (kind IN ('jingcai', 'pool')),\n        business_date TEXT NOT NULL,\n        code TEXT NOT NULL,\n        source_match_id TEXT,\n        is_single INTEGER,\n        UNIQUE (kind, business_date, code)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS parlay_formula_tables (\n            formulas_sha256 TEXT PRIMARY KEY,\n            formulas TEXT NOT NULL,\n            first_observation_id INTEGER,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_state_quarantine (\n            id INTEGER PRIMARY KEY,\n            market_code TEXT NOT NULL,\n            period_no TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            detail TEXT NOT NULL DEFAULT '',\n            created_at TEXT NOT NULL,\n            resolved_at TEXT,\n            UNIQUE (market_code, period_no)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS propline_verified_binds (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),\n            event_id TEXT NOT NULL,\n            sport_key TEXT NOT NULL,\n            verified_at TEXT NOT NULL,\n            evidence TEXT NOT NULL,\n            UNIQUE (fixture_id, event_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS quote_snapshot_exclusions (\n            id INTEGER PRIMARY KEY,\n            snapshot_id INTEGER NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            source TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            evidence_ref TEXT NOT NULL DEFAULT '',\n            created_at TEXT NOT NULL,\n            UNIQUE (snapshot_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS quote_source_rescinds (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            source TEXT NOT NULL,\n            reason TEXT NOT NULL,\n            evidence_ref TEXT NOT NULL DEFAULT '',\n            created_at TEXT NOT NULL,\n            UNIQUE (fixture_id, source)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS selections (\n        market_code TEXT NOT NULL REFERENCES markets(code),\n        code TEXT NOT NULL,\n        label TEXT NOT NULL,\n        PRIMARY KEY (market_code, code)\n    ) STRICT, WITHOUT ROWID",
    "CREATE TABLE IF NOT EXISTS source_match_link_events (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),\n            source TEXT NOT NULL,\n            recorded_at TEXT NOT NULL,\n            source_match_id TEXT,\n            method TEXT,\n            status TEXT NOT NULL,\n            confirmed_at TEXT,\n            evidence TEXT,\n            reason TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS source_match_links (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL REFERENCES fixtures(id),\n            source TEXT NOT NULL,\n            source_match_id TEXT,\n            method TEXT\n                CHECK (method IN ('primary_key', 'kickoff_exact', 'manual')),\n            status TEXT NOT NULL CHECK (status IN ('linked', 'ambiguous')),\n            meta TEXT,\n            mapped_at TEXT NOT NULL, confirmed_at TEXT, evidence TEXT,\n            contract_semantics TEXT,\n            UNIQUE (fixture_id, source),\n            CHECK (\n                (status = 'linked')\n                = (source_match_id IS NOT NULL AND method IS NOT NULL)\n            )\n) STRICT",
    "CREATE TABLE IF NOT EXISTS team_alias_freeze (\n            id INTEGER PRIMARY KEY,\n            tag TEXT NOT NULL,\n            team_id INTEGER NOT NULL,\n            alias TEXT NOT NULL,\n            source TEXT NOT NULL,\n            frozen_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS team_aliases (\n        id INTEGER PRIMARY KEY,\n        team_id INTEGER NOT NULL REFERENCES teams(id),\n        source TEXT NOT NULL,\n        alias TEXT NOT NULL,\n        UNIQUE (source, alias)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS teams (\n        id INTEGER PRIMARY KEY,\n        canonical_name TEXT NOT NULL UNIQUE,\n        created_at TEXT NOT NULL\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS uniform_result_observations (\n            id INTEGER PRIMARY KEY,\n            match_id INTEGER NOT NULL,\n            match_num_str TEXT NOT NULL,\n            match_date TEXT NOT NULL,\n            business_date TEXT,\n            fixture_id INTEGER REFERENCES fixtures(id),\n            league_id INTEGER,\n            league_name TEXT,\n            result_status TEXT NOT NULL,\n            pool_status TEXT,\n            full_score_raw TEXT,\n            half_score_raw TEXT,\n            home_goals INTEGER,\n            away_goals INTEGER,\n            half_home_goals INTEGER,\n            half_away_goals INTEGER,\n            win_flag TEXT,\n            odds_h TEXT,\n            odds_d TEXT,\n            odds_a TEXT,\n            goal_line TEXT,\n            betting_single INTEGER,\n            void_flag INTEGER NOT NULL DEFAULT 0,\n            void_reason TEXT,\n            observed_at TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            UNIQUE (match_id, observed_at)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS venues (\n        venue_id TEXT PRIMARY KEY,\n        canonical_name TEXT NOT NULL UNIQUE,\n        home_team_canonical TEXT,\n        competition TEXT,\n        city TEXT,\n        latitude REAL NOT NULL,\n        longitude REAL NOT NULL,\n        altitude_m REAL NOT NULL DEFAULT 0.0,\n        timezone TEXT NOT NULL DEFAULT 'UTC',\n        roof_type TEXT NOT NULL DEFAULT 'open',\n        surface TEXT NOT NULL DEFAULT 'grass',\n        stadium_cluster TEXT NOT NULL,\n        aliases_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(aliases_json)),\n        source TEXT NOT NULL DEFAULT 'registry',\n        updated_at TEXT NOT NULL\n    ) STRICT",
)
_REFERENCE_INDEX_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_venues_home_team ON venues(home_team_canonical)",
    "CREATE INDEX IF NOT EXISTS idx_venues_cluster ON venues(stadium_cluster)",
    "CREATE INDEX IF NOT EXISTS idx_adjudications_subject\n        ON jc_identity_adjudications(subject, decided_at)",
    "CREATE INDEX IF NOT EXISTS idx_adjudications_supersedes\n        ON jc_identity_adjudications(supersedes)",
    "CREATE INDEX IF NOT EXISTS idx_fixtures_kickoff ON fixtures(kickoff_utc)",
    "CREATE INDEX IF NOT EXISTS idx_fixtures_propline_event\n        ON fixtures(propline_event_id)",
    "CREATE INDEX IF NOT EXISTS idx_match_codes_fixture ON match_codes(fixture_id)",
    "CREATE INDEX IF NOT EXISTS idx_source_match_link_events_fixture\n        ON source_match_link_events (fixture_id, source, recorded_at)",
    "CREATE INDEX IF NOT EXISTS idx_source_match_links_source_id\n        ON source_match_links (source, source_match_id)",
    "CREATE INDEX IF NOT EXISTS idx_uniform_obs_fixture\n            ON uniform_result_observations(fixture_id)",
    "CREATE INDEX IF NOT EXISTS idx_uniform_obs_match_date\n            ON uniform_result_observations(match_date)",
    "CREATE INDEX IF NOT EXISTS idx_draw_result_revisions_fixture_id ON draw_result_revisions(fixture_id)",
    "CREATE INDEX IF NOT EXISTS idx_fixtures_away_team_id ON fixtures(away_team_id)",
    "CREATE INDEX IF NOT EXISTS idx_fixtures_home_team_id ON fixtures(home_team_id)",
    "CREATE INDEX IF NOT EXISTS idx_team_aliases_team_id ON team_aliases(team_id)",
)
_REFERENCE_TRIGGER_DDL: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS jc_identity_adjudications_no_delete\n            BEFORE DELETE ON jc_identity_adjudications\n            BEGIN SELECT RAISE(ABORT, 'jc_identity_adjudications is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS jc_identity_adjudications_no_update\n            BEFORE UPDATE ON jc_identity_adjudications\n            BEGIN SELECT RAISE(ABORT, 'jc_identity_adjudications is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS jc_srct_manual_variants_no_delete\n            BEFORE DELETE ON jc_srct_manual_variants\n            BEGIN SELECT RAISE (ABORT, 'jc_srct_manual_variants is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS jc_srct_manual_variants_no_update\n            BEFORE UPDATE ON jc_srct_manual_variants\n            BEGIN SELECT RAISE (ABORT, 'jc_srct_manual_variants is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS admin_match_exclusions_no_delete\n            BEFORE DELETE ON admin_match_exclusions\n            BEGIN SELECT RAISE(ABORT, 'admin_match_exclusions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS admin_match_exclusions_no_update\n            BEFORE UPDATE ON admin_match_exclusions\n            BEGIN SELECT RAISE(ABORT, 'admin_match_exclusions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_reconciliation_runs_no_delete\n            BEFORE DELETE ON draw_reconciliation_runs\n            BEGIN SELECT RAISE(ABORT, 'draw_reconciliation_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_reconciliation_runs_no_update\n            BEFORE UPDATE ON draw_reconciliation_runs\n            BEGIN SELECT RAISE(ABORT, 'draw_reconciliation_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_result_revisions_no_delete\n                BEFORE DELETE ON draw_result_revisions\n                BEGIN SELECT RAISE(ABORT, 'revision history is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_result_revisions_no_update\n                BEFORE UPDATE ON draw_result_revisions\n                BEGIN SELECT RAISE(ABORT, 'revision history is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS identity_exclusions_no_delete\n            BEFORE DELETE ON identity_exclusions\n            BEGIN SELECT RAISE(ABORT, 'identity_exclusions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS identity_exclusions_no_update\n            BEFORE UPDATE ON identity_exclusions\n            BEGIN SELECT RAISE(ABORT, 'identity_exclusions is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS propline_verified_binds_no_delete\n                BEFORE DELETE ON propline_verified_binds\n                BEGIN SELECT RAISE(ABORT, 'propline_verified_binds is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS propline_verified_binds_no_update\n                BEFORE UPDATE ON propline_verified_binds\n                BEGIN SELECT RAISE(ABORT, 'propline_verified_binds is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quote_snapshot_exclusions_no_delete\n            BEFORE DELETE ON quote_snapshot_exclusions BEGIN SELECT RAISE(ABORT, 'append-only');\n            END",
    "CREATE TRIGGER IF NOT EXISTS quote_snapshot_exclusions_no_update\n            BEFORE UPDATE ON quote_snapshot_exclusions BEGIN SELECT RAISE(ABORT, 'append-only');\n            END",
    "CREATE TRIGGER IF NOT EXISTS quote_source_rescinds_no_delete\n            BEFORE DELETE ON quote_source_rescinds BEGIN SELECT RAISE(ABORT, 'append-only');\n            END",
    "CREATE TRIGGER IF NOT EXISTS quote_source_rescinds_no_update\n            BEFORE UPDATE ON quote_source_rescinds BEGIN SELECT RAISE(ABORT, 'append-only');\n            END",
    "CREATE TRIGGER IF NOT EXISTS source_match_link_events_no_delete\n            BEFORE DELETE ON source_match_link_events\n            BEGIN SELECT RAISE (ABORT, 'source_match_link_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS source_match_link_events_no_update\n            BEFORE UPDATE ON source_match_link_events\n            BEGIN SELECT RAISE (ABORT, 'source_match_link_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS team_alias_freeze_no_delete\n            BEFORE DELETE ON team_alias_freeze\n            BEGIN SELECT RAISE (ABORT, 'team_alias_freeze is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS team_alias_freeze_no_update\n            BEFORE UPDATE ON team_alias_freeze\n            BEGIN SELECT RAISE (ABORT, 'team_alias_freeze is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS uniform_result_observations_no_delete\n            BEFORE DELETE ON uniform_result_observations\n            BEGIN SELECT RAISE(ABORT, 'uniform_result_observations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS uniform_result_observations_no_update\n            BEFORE UPDATE ON uniform_result_observations\n            BEGIN SELECT RAISE(ABORT, 'uniform_result_observations is append-only'); END",
)

_CATALOG_TABLE_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS backtest_bets (\n            id INTEGER PRIMARY KEY,\n            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),\n            kind TEXT NOT NULL CHECK (kind IN ('single', 'parlay2')),\n            competition TEXT NOT NULL,\n            placed_week TEXT NOT NULL,\n            stake REAL NOT NULL,\n            legs TEXT NOT NULL,\n            ev REAL NOT NULL,\n            kelly REAL,\n            status TEXT NOT NULL CHECK (status IN ('won', 'lost', 'void')),\n            payout REAL NOT NULL,\n            profit REAL NOT NULL,\n            detail TEXT\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS backtest_folds (\n            id INTEGER PRIMARY KEY,\n            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),\n            competition TEXT NOT NULL,\n            week_key TEXT NOT NULL,\n            status TEXT NOT NULL\n                CHECK (status IN ('fit', 'thin_train', 'fit_failed')),\n            cutoff TEXT NOT NULL,\n            train_window_start TEXT,\n            train_window_end TEXT,\n            n_train INTEGER NOT NULL CHECK (n_train >= 0),\n            data_fingerprint TEXT,\n            model_fingerprint TEXT,\n            feature_version TEXT NOT NULL,\n            label_version TEXT NOT NULL,\n            input_versions TEXT NOT NULL,\n            members_sha256 TEXT NOT NULL,\n            members_ref TEXT NOT NULL,\n            reason TEXT,\n            created_at TEXT NOT NULL,\n            UNIQUE (run_id, competition, week_key)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS backtest_metrics (\n            id INTEGER PRIMARY KEY,\n            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),\n            scope TEXT NOT NULL,\n            metrics TEXT NOT NULL,\n            UNIQUE (run_id, scope)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS backtest_predictions (\n            id INTEGER PRIMARY KEY,\n            run_id INTEGER NOT NULL REFERENCES backtest_runs(id),\n            match_key TEXT NOT NULL,\n            competition TEXT NOT NULL,\n            season TEXT NOT NULL,\n            match_date TEXT NOT NULL,\n            home_team TEXT NOT NULL,\n            away_team TEXT NOT NULL,\n            era TEXT,\n            ftr TEXT CHECK (ftr IN ('H', 'D', 'A') OR ftr IS NULL),\n            had_probs TEXT NOT NULL,\n            fair_probs TEXT NOT NULL,\n            fair_source TEXT NOT NULL\n                CHECK (fair_source IN ('psc', 'avgc', 'traj_anchor', 'traj_cons')),\n            model_fingerprint TEXT NOT NULL,\n            train_window_end TEXT NOT NULL,\n            UNIQUE (run_id, match_key)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS backtest_runs (\n            id INTEGER PRIMARY KEY,\n            label TEXT NOT NULL,\n            params TEXT NOT NULL,\n            status TEXT NOT NULL DEFAULT 'running'\n                CHECK (status IN ('running', 'done', 'failed')),\n            created_at TEXT NOT NULL,\n            finished_at TEXT,\n            summary TEXT\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS bronze_sid_backfill (\n    provider TEXT NOT NULL,\n    dataset TEXT NOT NULL,\n    sids INTEGER NOT NULL,\n    anchor TEXT NOT NULL,\n    backfilled_at TEXT NOT NULL,\n    PRIMARY KEY (provider, dataset)\n) STRICT",
    "CREATE TABLE IF NOT EXISTS bronze_sids (\n    provider TEXT NOT NULL,\n    dataset TEXT NOT NULL,\n    sid TEXT NOT NULL,\n    parser_version TEXT NOT NULL,\n    PRIMARY KEY (provider, dataset, sid)\n) STRICT",
    "CREATE TABLE IF NOT EXISTS build_publications (\n            id INTEGER PRIMARY KEY,\n            dataset TEXT NOT NULL,\n            status TEXT NOT NULL\n                CHECK (status IN ('built', 'deferred', 'failed')),\n            ran_at TEXT NOT NULL,\n            note TEXT NOT NULL DEFAULT '',\n            inputs TEXT,\n            backlog TEXT\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS club_pedigree (\n            id INTEGER PRIMARY KEY,\n            team TEXT NOT NULL,\n            season TEXT NOT NULL,\n            top_flight_streak INTEGER,\n            points_pct_l5 REAL,\n            l5_seasons INTEGER NOT NULL,\n            -- tier1_titles=as-of-season；major_honours=as-of-season（全史\n            -- 总数−窗内决赛年 y≥起始年+1 的 major）；种子未命中/互撞=NULL\n            -- 不写假 0\n            tier1_titles INTEGER,\n            major_honours INTEGER,\n            promo_to_tier1 INTEGER,\n            releg_from_tier1 INTEGER,\n            club_tm_id INTEGER,\n            rebuilt_at TEXT NOT NULL,\n            UNIQUE (team, season)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS coach_change_events (\n            id INTEGER PRIMARY KEY,\n            club_tm_id INTEGER NOT NULL,\n            club_name TEXT NOT NULL,\n            hist_competition TEXT NOT NULL,\n            hist_season TEXT NOT NULL,\n            event_date TEXT NOT NULL,\n            outgoing_coach TEXT,\n            outgoing_is_caretaker INTEGER,\n            incoming_coach TEXT NOT NULL,\n            incoming_is_caretaker INTEGER NOT NULL,\n            team_id INTEGER,\n            rebuilt_at TEXT NOT NULL,\n            UNIQUE (club_tm_id, event_date, incoming_coach)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS coach_change_samples (\n            id INTEGER PRIMARY KEY,\n            event_id INTEGER NOT NULL REFERENCES coach_change_events(id),\n            hist_match_id INTEGER NOT NULL,\n            game_no INTEGER NOT NULL CHECK (game_no IN (1, 2, 3)),\n            rebuilt_at TEXT NOT NULL,\n            UNIQUE (event_id, game_no)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS corrupt_archive_quarantine (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    layer TEXT NOT NULL CHECK (layer IN ('bronze', 'raw')),\n    provider TEXT NOT NULL,\n    dataset TEXT NOT NULL,\n    artifact_key TEXT NOT NULL,\n    original_path TEXT NOT NULL,\n    quarantine_path TEXT NOT NULL,\n    byte_size INTEGER NOT NULL,\n    intact_rows INTEGER NOT NULL DEFAULT 0,\n    replayed_rows INTEGER NOT NULL DEFAULT 0,\n    reason TEXT NOT NULL,\n    quarantined_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS dataset_watermarks (\n    job_key TEXT PRIMARY KEY,\n    last_started_at TEXT,\n    last_succeeded_at TEXT,\n    last_status TEXT NOT NULL DEFAULT 'never',\n    last_error TEXT,\n    missed_runs INTEGER NOT NULL DEFAULT 0,\n    updated_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS decade_derive_state (\n            face TEXT PRIMARY KEY,\n            rebuilt_at TEXT NOT NULL,\n            stats TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS decade_match_context (\n            sid TEXT PRIMARY KEY,\n            league TEXT NOT NULL,\n            season TEXT NOT NULL,\n            kickoff TEXT NOT NULL,\n            stage TEXT NOT NULL,\n            home_team TEXT NOT NULL,\n            away_team TEXT NOT NULL,\n            cup_phase TEXT,\n            round_index INTEGER,\n            rounds_in_group INTEGER,\n            n_teams INTEGER,\n            scope_flag TEXT,\n            home_pts_pre INTEGER, home_pts_home_pre INTEGER,\n            home_pts_away_pre INTEGER, home_played_pre INTEGER,\n            home_gf_pre INTEGER, home_ga_pre INTEGER,\n            home_rank_pre INTEGER, home_tie_flag INTEGER,\n            away_pts_pre INTEGER, away_pts_home_pre INTEGER,\n            away_pts_away_pre INTEGER, away_played_pre INTEGER,\n            away_gf_pre INTEGER, away_ga_pre INTEGER,\n            away_rank_pre INTEGER, away_tie_flag INTEGER,\n            home_title_gap INTEGER, home_bottom_gap INTEGER,\n            home_rank_from_bottom INTEGER,\n            home_title_race INTEGER, home_relegation_fight INTEGER,\n            away_title_gap INTEGER, away_bottom_gap INTEGER,\n            away_rank_from_bottom INTEGER,\n            away_title_race INTEGER, away_relegation_fight INTEGER,\n            pit_max_info_kickoff TEXT,\n            rebuilt_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS decade_team_schedule (\n            sid TEXT NOT NULL,\n            side TEXT NOT NULL CHECK (side IN ('home', 'away')),\n            team TEXT NOT NULL,\n            kickoff TEXT NOT NULL,\n            league TEXT NOT NULL,\n            season TEXT NOT NULL,\n            stage TEXT NOT NULL,\n            matches_prev_7d INTEGER NOT NULL,\n            matches_prev_14d INTEGER NOT NULL,\n            matches_prev_21d INTEGER NOT NULL,\n            days_since_prev REAL,\n            next_days_gap REAL,\n            next_league TEXT,\n            next_stage TEXT,\n            next_cup_phase TEXT,\n            next_side TEXT,\n            next_opponent TEXT,\n            next_opponent_elo_now REAL,\n            next_pairing_pit_safe INTEGER,\n            nextlg_days_gap REAL,\n            nextlg_opponent TEXT,\n            nextlg_side TEXT,\n            nextlg_opponent_rank_now INTEGER,\n            nextlg_opponent_elo_now REAL,\n            elo_now REAL,\n            pit_max_info_kickoff TEXT,\n            rebuilt_at TEXT NOT NULL,\n            PRIMARY KEY (sid, side)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS draw_sync_runs (\n            id INTEGER PRIMARY KEY,\n            source TEXT NOT NULL,\n            observed_at TEXT NOT NULL,\n            business_dates TEXT NOT NULL,\n            pages INTEGER NOT NULL,\n            fetched INTEGER NOT NULL,\n            imported INTEGER NOT NULL,\n            unchanged INTEGER NOT NULL,\n            unmatched INTEGER NOT NULL,\n            pending_manual TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS face_derive_state (\n            face TEXT PRIMARY KEY,\n            rebuilt_at TEXT NOT NULL,\n            stats TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"formation_family_facet\" (\n            id INTEGER PRIMARY KEY,\n            season TEXT NOT NULL,\n            league_fd TEXT,\n            league_zh TEXT NOT NULL,\n            team_id INTEGER,\n            club_srct_id INTEGER NOT NULL,\n            club_name TEXT NOT NULL,\n            coach_key TEXT NOT NULL,\n            coach_role TEXT NOT NULL CHECK (coach_role IN ('manager', 'caretaker')),\n            family TEXT NOT NULL CHECK (family IN (\n                '4-4-2', '4-2-3-1', '4-3-3', '4-5-1', '3-5-2', '3-4-3',\n                'back-five', 'other')),\n            n_matches INTEGER NOT NULL,\n            n_known INTEGER NOT NULL,\n            first_match_date TEXT NOT NULL,\n            last_match_date TEXT NOT NULL,\n            rebuilt_at TEXT NOT NULL,\n            UNIQUE (season, league_zh, club_srct_id, coach_key, family)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS freshness_shadow (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            business_date TEXT NOT NULL,\n            as_of TEXT NOT NULL,\n            rule_stale_source INTEGER NOT NULL,\n            observed_stale INTEGER NOT NULL,\n            price_age_seconds REAL,\n            observed_age_seconds REAL,\n            clock_gap_seconds REAL,\n            sale_age_seconds REAL,\n            eu_age_seconds REAL,\n            pair_gap_seconds REAL,\n            UNIQUE(fixture_id, business_date)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS guardian_request_days (\n    day TEXT PRIMARY KEY,\n    requests INTEGER NOT NULL DEFAULT 0\n) STRICT",
    "CREATE TABLE IF NOT EXISTS guardian_sync_state (\n    id INTEGER PRIMARY KEY CHECK (id = 1),\n    phase TEXT NOT NULL DEFAULT 'backfill',\n    from_date TEXT NOT NULL DEFAULT '1999-01-01',\n    to_date TEXT NOT NULL DEFAULT '',\n    page INTEGER NOT NULL DEFAULT 1,\n    last_completed_date TEXT,\n    total_articles INTEGER NOT NULL DEFAULT 0,\n    boundary TEXT,\n    updated_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS had_quote_confirmations (\n            id INTEGER PRIMARY KEY,\n            observation_id INTEGER NOT NULL REFERENCES quote_observations(id),\n            fixture_id INTEGER NOT NULL,\n            observed_at TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            UNIQUE (observation_id, fixture_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_backfill_days (\n    day TEXT PRIMARY KEY,\n    status TEXT NOT NULL,\n    recorded_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_shift_matches (\n    match_id TEXT PRIMARY KEY,\n    league TEXT NOT NULL DEFAULT '',\n    home TEXT NOT NULL DEFAULT '',\n    away TEXT NOT NULL DEFAULT '',\n    kickoff_utc TEXT,\n    first_seen_at TEXT NOT NULL,\n    last_seen_at TEXT,\n    beats INTEGER NOT NULL DEFAULT 0,\n    finalized INTEGER NOT NULL DEFAULT 0,\n    code TEXT,\n    settled INTEGER NOT NULL DEFAULT 0,\n    settle_tries INTEGER NOT NULL DEFAULT 0\n) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_srct_catalog (\n            jc_match_id TEXT PRIMARY KEY,\n            sid TEXT,\n            league_jc TEXT NOT NULL,\n            league_srct TEXT NOT NULL,\n            season TEXT NOT NULL,\n            home_jc TEXT NOT NULL,\n            away_jc TEXT NOT NULL,\n            home_srct TEXT,\n            away_srct TEXT,\n            last_change_date TEXT NOT NULL,\n            kickoff_date TEXT,\n            method TEXT,\n            tier TEXT,\n            status TEXT NOT NULL\n                CHECK (status IN ('linked', 'ambiguous', 'miss')),\n            cause TEXT,\n            score_check TEXT,\n            strict INTEGER,\n            meta TEXT NOT NULL,\n            built_at TEXT NOT NULL\n        , confirmed_at TEXT) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_srct_catalog_state (\n            id INTEGER PRIMARY KEY CHECK (id = 1),\n            input_fingerprint TEXT NOT NULL,\n            last_run_at TEXT NOT NULL,\n            last_build_at TEXT NOT NULL,\n            stats TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS jc_srct_catalog_variants (\n            jc_team_id INTEGER NOT NULL,\n            jc_name TEXT NOT NULL,\n            srct_name TEXT NOT NULL,\n            via_methods TEXT NOT NULL,\n            built_at TEXT NOT NULL,\n            PRIMARY KEY (jc_team_id, jc_name, srct_name)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS lottery_gov_beats (\n    beat_date TEXT PRIMARY KEY,\n    observed_at TEXT NOT NULL,\n    requests INTEGER NOT NULL,\n    status TEXT NOT NULL,\n    new_entries INTEGER NOT NULL,\n    total_entries INTEGER NOT NULL,\n    updated_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS lottery_gov_entries (\n    entry_key TEXT PRIMARY KEY,\n    title TEXT NOT NULL,\n    publish_date TEXT,\n    first_seen_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS news_pit_beats (\n    beat_date TEXT PRIMARY KEY,\n    observed_at TEXT NOT NULL,\n    window_from TEXT NOT NULL,\n    window_to TEXT NOT NULL,\n    pages INTEGER NOT NULL,\n    requests INTEGER NOT NULL,\n    articles INTEGER NOT NULL,\n    status TEXT NOT NULL,\n    updated_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS news_pit_state (\n    id INTEGER PRIMARY KEY CHECK (id = 1),\n    window_from TEXT NOT NULL DEFAULT '',\n    page INTEGER NOT NULL DEFAULT 1,\n    last_full_day TEXT,\n    total_articles INTEGER NOT NULL DEFAULT 0,\n    updated_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS odds_snapshots (\n        id INTEGER PRIMARY KEY,\n        fixture_id INTEGER NOT NULL,\n        market_code TEXT NOT NULL,\n        selection_code TEXT NOT NULL,\n        source TEXT NOT NULL,\n        purpose TEXT NOT NULL DEFAULT 'live_capture'\n            CHECK (purpose IN ('live_capture', 'closing', 'backtest')),\n        odds REAL NOT NULL CHECK (odds > 0),\n        captured_at TEXT NOT NULL,\n        meta TEXT,\n        created_at TEXT NOT NULL, observed_at TEXT, source_updated_at TEXT, observation_id INTEGER\n            REFERENCES quote_observations(id),\n        UNIQUE (fixture_id, market_code, selection_code, source, captured_at, odds)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS ops_alert_events (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            fingerprint TEXT NOT NULL,\n            kind TEXT NOT NULL CHECK (kind IN ('alert', 'recovery')),\n            severity TEXT NOT NULL,\n            title TEXT NOT NULL,\n            body TEXT NOT NULL,\n            macos_delivery TEXT NOT NULL,\n            email_delivery TEXT NOT NULL,\n            detail TEXT,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_matches (\n            id INTEGER PRIMARY KEY,\n            pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),\n            match_seq INTEGER NOT NULL,\n            source_match_id TEXT,\n            league TEXT,\n            kickoff_utc TEXT NOT NULL,\n            home_team TEXT NOT NULL,\n            away_team TEXT NOT NULL,\n            euro_odds_h REAL,\n            euro_odds_d REAL,\n            euro_odds_a REAL,\n            UNIQUE (pool_period_id, match_seq)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_periods (\n        id INTEGER PRIMARY KEY,\n        market_code TEXT NOT NULL,\n        period_no TEXT NOT NULL,\n        sales_deadline TEXT,\n        UNIQUE (market_code, period_no)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_states (\n        pool_period_id INTEGER PRIMARY KEY REFERENCES pool_periods(id),\n        sales_amount REAL,\n        rollover_in REAL,\n        prize_tiers TEXT,\n        published_at TEXT\n    , published_date TEXT) STRICT",
    "CREATE TABLE IF NOT EXISTS pool_sync_runs (\n            id INTEGER PRIMARY KEY,\n            source TEXT NOT NULL,\n            observed_at TEXT NOT NULL,\n            period_nos TEXT NOT NULL,\n            pages INTEGER NOT NULL,\n            matches INTEGER NOT NULL,\n            share_rows INTEGER NOT NULL,\n            missing_shares INTEGER NOT NULL,\n            parse_version TEXT NOT NULL,\n            created_at TEXT NOT NULL\n        , empty_markets TEXT) STRICT",
    "CREATE TABLE IF NOT EXISTS prematch_standings (\n            sid TEXT NOT NULL,\n            league TEXT NOT NULL,\n            season TEXT NOT NULL,\n            kickoff TEXT NOT NULL,\n            team_id INTEGER,\n            team_name TEXT NOT NULL,\n            pts_home_pre INTEGER NOT NULL,\n            pts_away_pre INTEGER NOT NULL,\n            pts_total_pre INTEGER NOT NULL,\n            played_pre INTEGER NOT NULL,\n            matchday_index INTEGER NOT NULL,\n            rank_total_pre INTEGER NOT NULL,\n            tie_flag INTEGER NOT NULL,\n            snapshot_observed_at TEXT,\n            rebuilt_at TEXT NOT NULL,\n            UNIQUE (sid, team_name)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS price_deviation_ledger (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            market_code TEXT NOT NULL,\n            selection_code TEXT NOT NULL,\n            jc_odds REAL NOT NULL,\n            observed_at TEXT NOT NULL,\n            source_updated_at TEXT,\n            snapshot_id INTEGER NOT NULL UNIQUE,\n            p_sharp_h REAL,\n            p_sharp_d REAL,\n            p_sharp_a REAL,\n            anchor_ref TEXT,\n            sale_state TEXT,\n            single_eligible INTEGER,\n            reference_backfilled_at TEXT,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS public_shares (\n        id INTEGER PRIMARY KEY,\n        pool_period_id INTEGER NOT NULL REFERENCES pool_periods(id),\n        match_seq INTEGER NOT NULL,\n        selection_code TEXT NOT NULL,\n        share REAL NOT NULL,\n        origin TEXT NOT NULL CHECK (origin IN ('estimated', 'published', 'measured')),\n        source TEXT NOT NULL,\n        captured_at TEXT NOT NULL, meta TEXT,\n        UNIQUE (pool_period_id, match_seq, selection_code, origin, source, captured_at)\n    ) STRICT",
    "CREATE TABLE IF NOT EXISTS quote_confirmations (\n            id INTEGER PRIMARY KEY AUTOINCREMENT,\n            observation_id INTEGER NOT NULL REFERENCES quote_observations(id),\n            fixture_id INTEGER NOT NULL,\n            match_id TEXT NOT NULL,\n            business_date TEXT NOT NULL,\n            sale_state TEXT NOT NULL,\n            blocks TEXT NOT NULL,\n            switches TEXT,\n            formulas_sha256 TEXT,\n            created_at TEXT NOT NULL,\n            UNIQUE (observation_id, fixture_id, match_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS quote_observations (\n            id INTEGER PRIMARY KEY,\n            source TEXT NOT NULL,\n            purpose TEXT NOT NULL DEFAULT 'live'\n                CHECK (purpose IN ('live', 'historical')),\n            observed_at TEXT NOT NULL,\n            source_updated_at TEXT,\n            snapshot_at TEXT,\n            endpoint TEXT,\n            parse_version TEXT NOT NULL,\n            raw_sha256 TEXT NOT NULL,\n            raw_ref TEXT,\n            summary TEXT,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS raw_artifacts (\n    provider TEXT NOT NULL,\n    dataset TEXT NOT NULL,\n    key TEXT NOT NULL,\n    sha256 TEXT NOT NULL,\n    path TEXT NOT NULL,\n    byte_size INTEGER NOT NULL,\n    fetched_at TEXT NOT NULL,\n    PRIMARY KEY (provider, dataset, key)\n) STRICT",
    "CREATE TABLE IF NOT EXISTS \"sale_statuses\" (\n            id INTEGER PRIMARY KEY,\n            fixture_id INTEGER NOT NULL,\n            market_code TEXT,\n            sale_state TEXT NOT NULL\n                CHECK (sale_state IN ('on_sale', 'not_on_sale', 'stopped', 'unknown')),\n            single_eligible INTEGER,\n            observed_at TEXT NOT NULL,\n            source_updated_at TEXT,\n            observation_id INTEGER REFERENCES quote_observations(id),\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS \"source_coverage\" (\n            id INTEGER PRIMARY KEY,\n            source TEXT NOT NULL,\n            coverage_date TEXT NOT NULL,\n            league_key TEXT NOT NULL DEFAULT '',\n            league_name TEXT,\n            match_count INTEGER NOT NULL DEFAULT 0,\n            coverage_status TEXT NOT NULL\n                CHECK (\n                    coverage_status IN\n                        ('covered', 'fetched_empty', 'fetch_failed', 'not_covered',\n                         'source_offline')\n                ),\n            observed_at TEXT NOT NULL,\n            created_at TEXT NOT NULL,\n            updated_at TEXT NOT NULL,\n            UNIQUE (source, coverage_date, league_key)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_club_seasons (\n            league_id INTEGER NOT NULL,\n            season TEXT NOT NULL,\n            team_id INTEGER NOT NULL,\n            team_name_cn TEXT NOT NULL,\n            team_name_tw TEXT NOT NULL,\n            team_name_en TEXT NOT NULL,\n            league_name_cn TEXT NOT NULL,\n            league_name_en TEXT NOT NULL,\n            source_key TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            materialized_at TEXT NOT NULL,\n            UNIQUE (league_id, season, team_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_coach_tenures (\n            id INTEGER PRIMARY KEY,\n            coach_id INTEGER NOT NULL,\n            coach_key TEXT NOT NULL,\n            coach_name_cn TEXT,\n            coach_name_tw TEXT,\n            coach_name_en TEXT,\n            team_id INTEGER NOT NULL,\n            team_name_cn TEXT NOT NULL,\n            team_name_en TEXT NOT NULL,\n            date_from TEXT NOT NULL,\n            date_to TEXT,\n            role TEXT,\n            games INTEGER,\n            wins INTEGER,\n            draws INTEGER,\n            losses INTEGER,\n            parse_version TEXT NOT NULL,\n            materialized_at TEXT NOT NULL,\n            UNIQUE (coach_id, team_id, date_from)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_day_status (\n    date TEXT PRIMARY KEY,\n    status TEXT NOT NULL,\n    recorded_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_deep_backfill_days (\n    day TEXT PRIMARY KEY,\n    endpoints TEXT NOT NULL,\n    recorded_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_live_sid_partitions (\n    sid TEXT PRIMARY KEY,\n    season TEXT NOT NULL,\n    competition TEXT NOT NULL,\n    emitted_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_night_summaries (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    night_date TEXT NOT NULL,\n    started_at TEXT NOT NULL,\n    ended_at TEXT NOT NULL,\n    stop_reason TEXT NOT NULL,\n    dates_attempted INTEGER NOT NULL,\n    dates_done INTEGER NOT NULL,\n    dates_not_found INTEGER NOT NULL,\n    pending_before INTEGER NOT NULL,\n    pending_after INTEGER NOT NULL,\n    requests INTEGER NOT NULL,\n    raw_new INTEGER NOT NULL,\n    parsed_ok INTEGER NOT NULL,\n    bronze_repaired INTEGER NOT NULL,\n    xg_matches INTEGER NOT NULL,\n    parse_failed_count INTEGER NOT NULL,\n    failed_count INTEGER NOT NULL,\n    failed_json TEXT NOT NULL,\n    budget_cap INTEGER NOT NULL\n) STRICT",
    _SRCT_PLAYER_IMPACT_TABLE_DDL,
    "CREATE TABLE IF NOT EXISTS srct_remat_lock (\n    id INTEGER PRIMARY KEY CHECK (id = 1),\n    holder_pid INTEGER NOT NULL,\n    started_at TEXT NOT NULL,\n    run_token TEXT\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_remat_lock_takeovers (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    taken_at TEXT NOT NULL,\n    new_holder_pid INTEGER NOT NULL,\n    new_holder_run_token TEXT,\n    old_holder_pid INTEGER,\n    old_started_at TEXT,\n    old_run_token TEXT,\n    reason TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_remat_state (\n    id INTEGER PRIMARY KEY CHECK (id = 1),\n    watermark TEXT NOT NULL,\n    last_rowid INTEGER NOT NULL,\n    bronze_sid_counts TEXT NOT NULL,\n    updated_at TEXT NOT NULL,\n    pending_repairs TEXT NOT NULL DEFAULT '[]',\n    repair_seq INTEGER NOT NULL DEFAULT 0\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_season_depth (\n    season TEXT PRIMARY KEY,\n    depth TEXT NOT NULL,\n    probed_at TEXT NOT NULL\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_season_probe_months (\n    season TEXT NOT NULL,\n    month TEXT NOT NULL,\n    PRIMARY KEY (season, month)\n) STRICT",
    "CREATE TABLE IF NOT EXISTS srct_shift_matches (\n    sid TEXT PRIMARY KEY,\n    league TEXT NOT NULL DEFAULT '',\n    home TEXT NOT NULL DEFAULT '',\n    away TEXT NOT NULL DEFAULT '',\n    kickoff_utc TEXT,\n    in_scope INTEGER NOT NULL DEFAULT 0,\n    capture_reason TEXT NOT NULL DEFAULT '',\n    first_seen_at TEXT NOT NULL,\n    beats INTEGER NOT NULL DEFAULT 0,\n    last_beat_at TEXT\n) STRICT",
    "CREATE TABLE IF NOT EXISTS tm_club_seasons (\n            league_tm_code TEXT NOT NULL,\n            season TEXT NOT NULL,\n            club_tm_id INTEGER NOT NULL,\n            club_name TEXT NOT NULL,\n            first_seen_at TEXT NOT NULL,\n            observed_at TEXT NOT NULL,\n            UNIQUE (league_tm_code, season, club_tm_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS tm_coach_sync_runs (\n            id INTEGER PRIMARY KEY,\n            observed_at TEXT NOT NULL,\n            leagues TEXT NOT NULL,\n            clubs INTEGER NOT NULL,\n            tenure_rows INTEGER NOT NULL,\n            written INTEGER NOT NULL,\n            failed TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS tm_coach_tenures (\n            id INTEGER PRIMARY KEY,\n            club_tm_id INTEGER NOT NULL,\n            club_name TEXT NOT NULL,\n            role TEXT NOT NULL CHECK (role IN ('manager', 'caretaker')),\n            coach_tm_id INTEGER,\n            coach_name TEXT NOT NULL,\n            date_from TEXT NOT NULL,\n            date_to TEXT,\n            games INTEGER,\n            first_seen_at TEXT NOT NULL,\n            observed_at TEXT NOT NULL,\n            parse_version TEXT NOT NULL,\n            UNIQUE (club_tm_id, role, coach_name, date_from)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS edge_observations (\n            scanner TEXT NOT NULL,\n            window_key TEXT NOT NULL,\n            payload TEXT NOT NULL CHECK (json_valid(payload)),\n            created_at TEXT NOT NULL,\n            PRIMARY KEY (scanner, window_key)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS forecast_coverage (\n            business_date TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            covered INTEGER NOT NULL,\n            reason TEXT,\n            detail TEXT,\n            recorded_at TEXT NOT NULL,\n            PRIMARY KEY (business_date, fixture_id)\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS funnel_days (\n            id INTEGER PRIMARY KEY,\n            business_date TEXT NOT NULL UNIQUE,\n            as_of TEXT NOT NULL,\n            n_on_sale INTEGER NOT NULL,\n            n_quote_matched INTEGER NOT NULL,\n            n_fresh INTEGER NOT NULL,\n            n_valuation INTEGER NOT NULL,\n            n_eligible INTEGER NOT NULL,\n            loss_reasons TEXT NOT NULL DEFAULT '{}',\n            value_proxy_stats TEXT NOT NULL DEFAULT '{}',\n            track2_json TEXT CHECK (track2_json IS NULL OR json_valid(track2_json)),\n            created_at TEXT NOT NULL\n        ) STRICT",
    "CREATE TABLE IF NOT EXISTS funnel_fixture_days (\n            id INTEGER PRIMARY KEY,\n            business_date TEXT NOT NULL,\n            fixture_id INTEGER NOT NULL,\n            as_of TEXT NOT NULL,\n            level_reached INTEGER NOT NULL CHECK (level_reached BETWEEN 1 AND 5),\n            loss_reason TEXT,\n            kickoff_utc TEXT,\n            jc_odds_h REAL, jc_odds_d REAL, jc_odds_a REAL,\n            jc_age_seconds REAL,\n            anchor_ref TEXT,\n            p_sharp_h REAL, p_sharp_d REAL, p_sharp_a REAL,\n            value_proxy_h REAL, value_proxy_d REAL, value_proxy_a REAL,\n            p_sharp_close_h REAL, p_sharp_close_d REAL, p_sharp_close_a REAL,\n            close_backfilled_at TEXT,\n            track2_json TEXT CHECK (track2_json IS NULL OR json_valid(track2_json)),\n            UNIQUE (business_date, fixture_id)\n        ) STRICT",
)
_CATALOG_INDEX_DDL: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_backtest_bets_run ON backtest_bets(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_backtest_predictions_run\n            ON backtest_predictions(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_decade_ctx_cell\n            ON decade_match_context(league, season, kickoff)",
    "CREATE INDEX IF NOT EXISTS idx_decade_sched_team\n            ON decade_team_schedule(team, kickoff)",
    "CREATE INDEX IF NOT EXISTS idx_jc_srct_catalog_scope\n            ON jc_srct_catalog(season, status)",
    "CREATE INDEX IF NOT EXISTS idx_jc_srct_catalog_sid\n            ON jc_srct_catalog(sid)",
    "CREATE INDEX IF NOT EXISTS idx_build_publications_dataset\n        ON build_publications (dataset, ran_at)",
    "CREATE INDEX IF NOT EXISTS idx_coach_change_samples_match\n        ON coach_change_samples (hist_match_id)",
    "CREATE INDEX IF NOT EXISTS idx_draw_sync_runs_time\n            ON draw_sync_runs(observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_formation_facet_coach\n        ON formation_family_facet (coach_key, season)",
    "CREATE INDEX IF NOT EXISTS idx_had_confirmations_lookup\n        ON had_quote_confirmations(fixture_id, observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_observations_source_time\n            ON quote_observations(source, observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_ops_alert_events_fp_id\n        ON ops_alert_events (fingerprint, id)",
    "CREATE INDEX IF NOT EXISTS idx_pool_matches ON pool_matches(pool_period_id)",
    _POOL_MATCHES_SOURCE_INDEX_DDL,
    _RAW_ARTIFACTS_FETCHED_AT_INDEX_DDL,
    "CREATE INDEX IF NOT EXISTS idx_pool_sync_runs_time\n            ON pool_sync_runs(observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_prematch_standings_cell\n        ON prematch_standings (league, season, matchday_index)",
    "CREATE INDEX IF NOT EXISTS idx_prematch_standings_season_team\n        ON prematch_standings (season, team_name)",
    "CREATE INDEX IF NOT EXISTS idx_price_ledger_fixture ON price_deviation_ledger (fixture_id, market_code)",
    "CREATE INDEX IF NOT EXISTS idx_quote_confirmations_fixture_obs\n        ON quote_confirmations (fixture_id, observation_id)",
    "CREATE INDEX IF NOT EXISTS idx_sale_statuses_lookup ON sale_statuses(fixture_id, market_code, observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_sale_statuses_state_observed ON sale_statuses(sale_state, observed_at)",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_lookup\n        ON odds_snapshots(fixture_id, market_code, source, captured_at)",
    "CREATE INDEX IF NOT EXISTS idx_snapshots_observation\n            ON odds_snapshots(observation_id)",
    "CREATE INDEX IF NOT EXISTS idx_srct_coach_tenures_key\n        ON srct_coach_tenures (coach_key)",
    "CREATE INDEX IF NOT EXISTS idx_srct_coach_tenures_team\n        ON srct_coach_tenures (team_id, date_from)",
    _SRCT_PLAYER_IMPACT_PLAYER_INDEX_DDL,
    _SRCT_PLAYER_IMPACT_TEAM_INDEX_DDL,
    "CREATE INDEX IF NOT EXISTS idx_tm_coach_tenures_club\n        ON tm_coach_tenures (club_tm_id, date_from)",
    "CREATE INDEX IF NOT EXISTS idx_funnel_fixture_days_date ON funnel_fixture_days (business_date)",
    "CREATE INDEX IF NOT EXISTS idx_sale_statuses_observation_id ON sale_statuses(observation_id)",
)
_CATALOG_TRIGGER_DDL: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS backtest_folds_no_delete\n            BEFORE DELETE ON backtest_folds\n            BEGIN SELECT RAISE(ABORT, 'backtest_folds is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS backtest_folds_no_update\n            BEFORE UPDATE ON backtest_folds\n            BEGIN SELECT RAISE(ABORT, 'backtest_folds is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS build_publications_no_delete\n            BEFORE DELETE ON build_publications\n            BEGIN SELECT RAISE (ABORT, 'build_publications is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS build_publications_no_update\n            BEFORE UPDATE ON build_publications\n            BEGIN SELECT RAISE (ABORT, 'build_publications is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_sync_runs_no_delete\n            BEFORE DELETE ON draw_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'draw_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS draw_sync_runs_no_update\n            BEFORE UPDATE ON draw_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'draw_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS had_quote_confirmations_no_delete\n            BEFORE DELETE ON had_quote_confirmations\n            BEGIN SELECT RAISE(ABORT, 'had_quote_confirmations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS had_quote_confirmations_no_update\n            BEFORE UPDATE ON had_quote_confirmations\n            BEGIN SELECT RAISE(ABORT, 'had_quote_confirmations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS odds_snapshots_no_delete BEFORE DELETE ON odds_snapshots BEGIN SELECT RAISE(ABORT, 'odds_snapshots is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS odds_snapshots_no_update BEFORE UPDATE ON odds_snapshots BEGIN SELECT RAISE(ABORT, 'odds_snapshots is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS ops_alert_events_no_delete\n            BEFORE DELETE ON ops_alert_events\n            BEGIN SELECT RAISE(ABORT, 'ops_alert_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS ops_alert_events_no_update\n            BEFORE UPDATE ON ops_alert_events\n            BEGIN SELECT RAISE(ABORT, 'ops_alert_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS pool_sync_runs_no_delete\n            BEFORE DELETE ON pool_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'pool_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS pool_sync_runs_no_update\n            BEFORE UPDATE ON pool_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'pool_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quote_confirmations_no_delete\n            BEFORE DELETE ON quote_confirmations\n            BEGIN SELECT RAISE(ABORT, 'quote_confirmations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quote_confirmations_no_update\n            BEFORE UPDATE ON quote_confirmations\n            BEGIN SELECT RAISE(ABORT, 'quote_confirmations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quote_observations_no_delete\n                BEFORE DELETE ON quote_observations\n                BEGIN SELECT RAISE(ABORT, 'quote_observations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS quote_observations_no_update\n                BEFORE UPDATE ON quote_observations\n                BEGIN SELECT RAISE(ABORT, 'quote_observations is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS sale_statuses_no_delete BEFORE DELETE ON sale_statuses\n        BEGIN SELECT RAISE(ABORT, 'sale_statuses is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS sale_statuses_no_update BEFORE UPDATE ON sale_statuses\n        BEGIN SELECT RAISE(ABORT, 'sale_statuses is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS tm_coach_sync_runs_no_delete\n            BEFORE DELETE ON tm_coach_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'tm_coach_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS tm_coach_sync_runs_no_update\n            BEFORE UPDATE ON tm_coach_sync_runs\n            BEGIN SELECT RAISE(ABORT, 'tm_coach_sync_runs is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_delete BEFORE DELETE ON price_deviation_ledger BEGIN SELECT RAISE(ABORT, '账本追加不可删'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_ref_overwrite BEFORE UPDATE OF p_sharp_h, p_sharp_d, p_sharp_a, anchor_ref ON price_deviation_ledger WHEN OLD.p_sharp_h IS NOT NULL BEGIN SELECT RAISE(ABORT, '账本参考列写一次'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_price_ledger_no_struct_update BEFORE UPDATE OF fixture_id, market_code, selection_code, jc_odds, observed_at, source_updated_at, snapshot_id, sale_state, single_eligible, created_at ON price_deviation_ledger BEGIN SELECT RAISE(ABORT, '账本结构列不可改'); END",
)

_DOMAIN_DDL: Final[
    dict[StorageDomain, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]]
] = {
    "workstation": (
        _WORKSTATION_TABLE_DDL,
        _WORKSTATION_INDEX_DDL,
        _WORKSTATION_TRIGGER_DDL,
    ),
    "reference": (
        _REFERENCE_TABLE_DDL,
        _REFERENCE_INDEX_DDL,
        _REFERENCE_TRIGGER_DDL,
    ),
    "catalog": (
        _CATALOG_TABLE_DDL,
        _CATALOG_INDEX_DDL,
        _CATALOG_TRIGGER_DDL,
    ),
}


def table_domain(table_name: str) -> StorageDomain | None:
    """Return the owning v2 storage domain for a table name, or None."""
    for domain, tables in DOMAIN_TABLES.items():
        if table_name in tables:
            return domain
    return None


def read_user_version(conn: sqlite3.Connection) -> int:
    """Read SQLite ``PRAGMA user_version``."""
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def apply_domain_tables(conn: sqlite3.Connection, domain: StorageDomain) -> None:
    """Create ``schema_migrations`` and all STRICT tables for ``domain``."""
    conn.execute(_SCHEMA_MIGRATIONS_TABLE)
    table_ddl, _, _ = _DOMAIN_DDL[domain]
    for stmt in table_ddl:
        conn.execute(stmt)
    if domain == "catalog":
        conn.execute(_RAG_FTS_TABLE_DDL)


def apply_domain_indexes_and_triggers(
    conn: sqlite3.Connection, domain: StorageDomain
) -> None:
    """Create all indexes and append-only triggers for ``domain``."""
    _, index_ddl, trigger_ddl = _DOMAIN_DDL[domain]
    for stmt in index_ddl:
        conn.execute(stmt)
    for stmt in trigger_ddl:
        conn.execute(stmt)


_CONTRACTION_SEED: tuple[tuple[int, str, str, str, str], ...] = (
    (
        1,
        "L0",
        "human:genesis",
        "prereg 附录 06 落档 genesis（票 08）",
        "2026-12-25T10:30:37+00:00",
    ),
)

_HYPOTHESIS_SEED: tuple[tuple[object, ...], ...] = (
    (
        "H1",
        "H1",
        "JC 收盘价保留 FLB：JC 长赔向实现 ROI 显著低于欧收盘同向（侵蚀差>2pp）",
        "n≥500/向，差>2SE",
        "srct 收盘轨迹×JC SP×结果",
        "n≥500/向",
        "edge-ledger:E-02",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H2",
        "H2",
        "JC 池终局份额低估热门（O-S 理论）：份额校准偏差方向=热门被低估",
        "n≥200",
        "源B 849 行份额×结果",
        "n≥200",
        "edge-ledger:E-23",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H3",
        "H3",
        "平局低买：池人群平局份额 < 模型/市场公允，平局命中派彩超比例",
        "n≥200，偏差>2SE",
        "同上",
        "n≥200",
        "edge-ledger:E-24",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H4",
        "H4",
        "JC 调盘滞后窗存在：欧盘动后 JC 跟随延迟>15min 的案例率稳定>10%",
        "滚动 30 日",
        "srct 轨迹×JC 快照",
        "滚动 30 日",
        "edge-ledger:E-08",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H5",
        "H5",
        "早锁优于晚锁（我方 drift 结论形式化）：早期信号 CLV>收盘锚 CLV",
        "n≥200/组",
        "纸面注×收盘锚",
        "n≥200/组",
        "edge-ledger:E-17",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "registered",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H6",
        "H6",
        "LLM 情报先行：情报事件时点先于 JC 调盘案例率>0 且方向一致>55%",
        "n≥100",
        "情报层×调盘账",
        "n≥100",
        "edge-ledger:E-12",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "registered",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H7",
        "H7",
        "滚存期 EV 结构：滚存期期望返奖率高于非滚存期（死钱注入）",
        "全量回放",
        "pool_periods×draw_results",
        "全量回放",
        "edge-ledger:E-25",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
    (
        "H8",
        "H8",
        "市场桶结构当代漂移：十年桶偏差（FLB）在 2026 样本仍成立",
        "滚动 90 日",
        "运行面积累",
        "滚动 90 日",
        "edge-ledger:E-01",
        0,
        "2026-12-25T10:30:37+00:00",
        "2026-11-07",
        "running",
        "human:seed",
        "seed: research/61 §二 首批注册（vision-build 票 02）",
        "2026-12-25T10:30:37+00:00",
    ),
)

_ADMIN_EXCLUSIONS_SEED: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "T1",
        "Hatayspor",
        "2023-02-06",
        "2023-06-30",
        "2023 地震退赛——赛季余下场次行政判 3-0",
        "2026-12-25T10:30:37",
    ),
    (
        "T1",
        "Gaziantep",
        "2023-02-06",
        "2023-06-30",
        "2023 地震退赛——赛季余下场次行政判 3-0",
        "2026-12-25T10:30:37",
    ),
    (
        "T1",
        "Ad. Demirspor",
        "2025-02-09",
        "2025-02-09",
        "中途离场弃赛——单场判 3-0",
        "2026-12-25T10:30:37",
    ),
)

_IDENTITY_EXCLUSIONS_SEED: tuple[
    tuple[str, int, str, int, str, str, str, str, str], ...
] = (
    (
        "propline_binding",
        722,
        "683463",
        0,
        "",
        "",
        "错绑:683463=朗斯场,本场为摩纳哥vs欧塞尔(JC 2042923);683467待双侧重验",
        "docs/plans/strategy-data-atlas-20261121/audit-official.md",
        "2026-12-25T10:30:37",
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
        "2026-12-25T10:30:37",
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
        "2026-12-25T10:30:37",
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
        "2026-12-25T10:30:37",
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
        "2026-12-25T10:30:37",
    ),
)

_QUOTE_SOURCE_RESCINDS_SEED: tuple[tuple[int, str, str, str, str], ...] = (
    (
        722,
        "propline:pinnacle",
        "row_scoped_isolation_683467_verified",
        "propline_verified_binds",
        "2026-12-25T10:30:37",
    ),
)


def seed_workstation_defaults(conn: sqlite3.Connection) -> None:
    """Seed genesis rows into ``workstation.sqlite``."""
    conn.executemany(
        "INSERT OR IGNORE INTO contraction_transitions "
        "(id, level, actor, reason, ts) VALUES (?, ?, ?, ?, ?)",
        _CONTRACTION_SEED,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO hypothesis_registry "
        "(h_id, family, statement, judgement, data_face, expected_n, ledger_ref, "
        "attempt_count, first_registered_at, frozen_at, status, status_actor, "
        "status_reason, status_changed_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _HYPOTHESIS_SEED,
    )


def seed_reference_defaults(conn: sqlite3.Connection) -> None:
    """Seed canonical reference and exclusion rows into ``reference.sqlite``."""
    conn.executemany(
        "INSERT OR IGNORE INTO markets (code, name, kind) VALUES (?, ?, ?)",
        _MARKETS_SEED,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO selections (market_code, code, label) VALUES (?, ?, ?)",
        _SELECTIONS_SEED,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO admin_match_exclusions "
        "(competition, team, date_start, date_end, reason, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        _ADMIN_EXCLUSIONS_SEED,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO identity_exclusions "
        "(kind, fixture_id, event_id, team_id, alias, source, reason, "
        "evidence_ref, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        _IDENTITY_EXCLUSIONS_SEED,
    )
    conn.executemany(
        "INSERT OR IGNORE INTO quote_source_rescinds "
        "(fixture_id, source, reason, evidence_ref, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        _QUOTE_SOURCE_RESCINDS_SEED,
    )
    from goalx_backend.data.venues import seed_canonical_venues  # noqa: PLC0415

    seed_canonical_venues(conn)


def record_domain_version(conn: sqlite3.Connection, domain: StorageDomain) -> int:
    """Record the domain baseline version in ``schema_migrations`` and ``user_version``."""
    target = DOMAIN_SCHEMA_VERSIONS[domain]
    now = datetime.now(UTC).isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
        (target, now),
    )
    conn.execute(f"PRAGMA user_version = {target}")
    return target


def _table_exists_main(conn: sqlite3.Connection, table: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM pragma_table_list "
            "WHERE schema = 'main' AND type IN ('table', 'virtual') AND name = ?",
            (table,),
        ).fetchone()
        is not None
    )


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()}


def _max_schema_migrations_version(conn: sqlite3.Connection) -> int:
    if not _table_exists_main(conn, "schema_migrations"):
        return 0
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).fetchone()
    return int(row[0]) if row is not None else 0


def validate_pre_migration_version(conn: sqlite3.Connection, *, target: int = 2) -> int:
    """Validate ``user_version`` and reject legacy v80 or unknown future versions."""
    uv = read_user_version(conn)
    if uv == 0:
        sv = _max_schema_migrations_version(conn)
        if sv != 0:
            raise UnsupportedHistoricalSchemaVersionError(
                current_version=sv, required_version=target
            )
        return 0
    if uv not in (1, target):
        raise UnsupportedHistoricalSchemaVersionError(
            current_version=uv, required_version=target
        )
    return uv


def _archive_table_to_parquet(conn: sqlite3.Connection, table: str, dest: Path) -> int:
    """Export all rows of ``table`` losslessly to Zstd Parquet using Polars."""
    import polars as pl  # noqa: PLC0415

    cur = conn.execute(f'SELECT * FROM "{table}"')  # noqa: S608
    rows = cur.fetchall()
    if not rows:
        return 0
    cols = [d[0] for d in cur.description or ()]
    data = {col: [r[i] for r in rows] for i, col in enumerate(cols)}
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".parquet.tmp")
    pl.DataFrame(data, infer_schema_length=None).write_parquet(
        tmp, compression="zstd", statistics=True
    )
    tmp.replace(dest)
    return len(rows)


def _archive_and_drop_retired(
    conn: sqlite3.Connection, layout: StorageLayout | None
) -> None:
    """Archive non-empty retired zombie tables to ``lake/archive/`` and drop them."""
    for tbl in RETIRED_ZOMBIE_TABLES:
        if not _table_exists_main(conn, tbl):
            continue
        if layout is not None:
            _archive_table_to_parquet(
                conn, tbl, layout.lake_dir / "archive" / f"{tbl}.parquet"
            )
        conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')


def _drop_triggers_for_table(conn: sqlite3.Connection, table: str) -> None:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?",
        (table,),
    ).fetchall()
    for row in rows:
        name = str(row[0]).replace('"', '""')
        conn.execute(f'DROP TRIGGER IF EXISTS "{name}"')


def _col_or_default(cols: set[str], name: str, default_sql: str) -> str:
    return name if name in cols else default_sql


def _cents_expr(cols: set[str], name: str) -> str:
    cents_name = f"{name}_cents"
    if cents_name in cols:
        return cents_name
    if name in cols:
        return f"CAST(ROUND({name} * 100.0) AS INTEGER)"
    return "NULL"


def _rebuild_table(
    conn: sqlite3.Connection,
    table: str,
    create_new_sql: str,
    insert_sql: str,
) -> None:
    if not _table_exists_main(conn, table):
        return
    _drop_triggers_for_table(conn, table)
    tmp = f"{table}__v2_new"
    conn.execute(f'DROP TABLE IF EXISTS "{tmp}"')
    conn.execute(
        create_new_sql.replace(
            f"CREATE TABLE IF NOT EXISTS {table} ", f'CREATE TABLE "{tmp}" ', 1
        ).replace(f'CREATE TABLE IF NOT EXISTS "{table}" ', f'CREATE TABLE "{tmp}" ', 1)
    )
    conn.execute(insert_sql.replace("{tmp}", tmp))
    conn.execute(f'DROP TABLE "{table}"')
    conn.execute(f'ALTER TABLE "{tmp}" RENAME TO "{table}"')


def _table_ddl_for(domain: StorageDomain, table: str) -> str:
    table_ddl, _, _ = _DOMAIN_DDL[domain]
    for stmt in table_ddl:
        if f"CREATE TABLE IF NOT EXISTS {table} (" in stmt or (
            f'CREATE TABLE IF NOT EXISTS "{table}" (' in stmt
        ):
            return stmt
    raise KeyError(f"missing v2 DDL for {domain}.{table}")


def _workstation_v1_additive_cols(conn: sqlite3.Connection) -> None:
    for table, col, ddl in (
        ("bet_slips", "pool_market_code", "TEXT"),
        ("pool_picks", "is_banker", "INTEGER NOT NULL DEFAULT 0"),
        ("bet_legs", "observation_sha256", "TEXT"),
        ("bet_legs", "quote_source", "TEXT"),
        ("bet_legs", "quote_observed_at", "TEXT"),
        ("bet_price_timeline", "observation_sha256", "TEXT"),
        ("bet_price_timeline", "quote_source", "TEXT"),
        ("bet_price_timeline", "quote_observed_at", "TEXT"),
    ):
        if _table_exists_main(conn, table):
            cols = _table_columns(conn, table)
            if col not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _workstation_v1_money_rebuilds(conn: sqlite3.Connection) -> None:
    if _table_exists_main(conn, "bankroll_events"):
        c = _table_columns(conn, "bankroll_events")
        amt = (
            "amount_cents"
            if "amount_cents" in c
            else "CAST(ROUND(amount_cny * 100.0) AS INTEGER)"
        )
        bal = (
            "balance_after_cents"
            if "balance_after_cents" in c
            else "CAST(ROUND(balance_after * 100.0) AS INTEGER)"
        )
        _rebuild_table(
            conn,
            "bankroll_events",
            _table_ddl_for("workstation", "bankroll_events"),
            "INSERT INTO {tmp} (id, occurred_at, kind, amount_cents, "  # noqa: S608
            "balance_after_cents, bet_id, slip_id, note) "
            f"SELECT id, occurred_at, kind, {amt}, {bal}, bet_id, slip_id, note "
            "FROM bankroll_events",
        )

    if _table_exists_main(conn, "bets"):
        c = _table_columns(conn, "bets")
        _rebuild_table(
            conn,
            "bets",
            _table_ddl_for("workstation", "bets"),
            "INSERT INTO {tmp} (id, slip_id, mode, market_kind, purchased, "  # noqa: S608
            "stake_cents, placed_at, created_at, status, payout_cents, profit_cents, "
            "settled_at, strategy_version, actual_stake_cents, snap_prob_consensus, "
            "snap_prob_model, snap_ev_consensus, snap_ev_model, price_source, "
            "client_request_id, intent_fingerprint, edge_source, clv, decision_stage, "
            "cancelled_at, cancel_reason) "
            f"SELECT id, slip_id, mode, market_kind, purchased, "
            f"{_cents_expr(c, 'stake')}, placed_at, created_at, status, "
            f"{_cents_expr(c, 'payout')}, {_cents_expr(c, 'profit')}, settled_at, "
            f"{_col_or_default(c, 'strategy_version', 'NULL')}, "
            f"{_cents_expr(c, 'actual_stake')}, "
            f"{_col_or_default(c, 'snap_prob_consensus', 'NULL')}, "
            f"{_col_or_default(c, 'snap_prob_model', 'NULL')}, "
            f"{_col_or_default(c, 'snap_ev_consensus', 'NULL')}, "
            f"{_col_or_default(c, 'snap_ev_model', 'NULL')}, "
            f"{_col_or_default(c, 'price_source', 'NULL')}, "
            f"{_col_or_default(c, 'client_request_id', 'NULL')}, "
            f"{_col_or_default(c, 'intent_fingerprint', 'NULL')}, "
            f"{_col_or_default(c, 'edge_source', 'NULL')}, "
            f"{_col_or_default(c, 'clv', 'NULL')}, "
            f"{_col_or_default(c, 'decision_stage', repr('draft'))}, "
            f"{_col_or_default(c, 'cancelled_at', 'NULL')}, "
            f"{_col_or_default(c, 'cancel_reason', 'NULL')} FROM bets",
        )

    if _table_exists_main(conn, "settlements"):
        c = _table_columns(conn, "settlements")
        _rebuild_table(
            conn,
            "settlements",
            _table_ddl_for("workstation", "settlements"),
            "INSERT INTO {tmp} (id, bet_id, slip_id, status, stake_cents, "  # noqa: S608
            "payout_cents, profit_cents, detail, computed_at) "
            f"SELECT id, bet_id, slip_id, status, {_cents_expr(c, 'stake')}, "
            f"{_cents_expr(c, 'payout')}, {_cents_expr(c, 'profit')}, "
            "detail, computed_at FROM settlements",
        )

    if _table_exists_main(conn, "combinations"):
        c = _table_columns(conn, "combinations")
        _rebuild_table(
            conn,
            "combinations",
            _table_ddl_for("workstation", "combinations"),
            "INSERT INTO {tmp} (id, slip_id, seq, stake_cents, selections, hit, "  # noqa: S608
            "payout_cents, quarantine_reason) "
            f"SELECT id, slip_id, seq, {_cents_expr(c, 'stake')}, selections, hit, "
            f"{_cents_expr(c, 'payout')}, "
            f"{_col_or_default(c, 'quarantine_reason', 'NULL')} FROM combinations",
        )

    if _table_exists_main(conn, "bet_execution_receipts"):
        c = _table_columns(conn, "bet_execution_receipts")
        delta = (
            "bankroll_delta_cents"
            if "bankroll_delta_cents" in c
            else "CAST(ROUND(COALESCE(bankroll_delta, 0) * 100.0) AS INTEGER)"
        )
        _rebuild_table(
            conn,
            "bet_execution_receipts",
            _table_ddl_for("workstation", "bet_execution_receipts"),
            "INSERT INTO {tmp} (id, bet_id, slip_id, outcome, decision_joint_odds, "  # noqa: S608
            "walk_away_floor, terminal_odds, slippage_odds, slippage_ev_delta, "
            "printed_stake_cents, printed_at, bankroll_delta_cents, note, recorded_at) "
            "SELECT id, bet_id, slip_id, outcome, decision_joint_odds, "
            "walk_away_floor, terminal_odds, slippage_odds, slippage_ev_delta, "
            f"{_cents_expr(c, 'printed_stake')}, printed_at, {delta}, "
            "note, recorded_at FROM bet_execution_receipts",
        )

    if _table_exists_main(conn, "cost_ledger"):
        c = _table_columns(conn, "cost_ledger")
        amt = (
            "amount_cents"
            if "amount_cents" in c
            else "CAST(ROUND(COALESCE(amount_cny, 0) * 100.0) AS INTEGER)"
        )
        _rebuild_table(
            conn,
            "cost_ledger",
            _table_ddl_for("workstation", "cost_ledger"),
            "INSERT INTO {tmp} (id, occurred_at, category, units, amount_cents, "  # noqa: S608
            "note, meta) "
            f"SELECT id, occurred_at, category, units, {amt}, note, meta "
            "FROM cost_ledger",
        )

    if _table_exists_main(conn, "llm_proposal_costs"):
        c = _table_columns(conn, "llm_proposal_costs")
        cst = (
            "cost_cents"
            if "cost_cents" in c
            else "CAST(ROUND(cost_cny * 100.0) AS INTEGER)"
        )
        _rebuild_table(
            conn,
            "llm_proposal_costs",
            _table_ddl_for("workstation", "llm_proposal_costs"),
            "INSERT INTO {tmp} (id, proposal_id, phase, model, prompt_tokens, "  # noqa: S608
            "completion_tokens, cost_cents, ts) "
            f"SELECT id, proposal_id, phase, model, prompt_tokens, "
            f"completion_tokens, {cst}, ts FROM llm_proposal_costs",
        )


def _workstation_v1_json_rebuilds(conn: sqlite3.Connection) -> None:
    if _table_exists_main(conn, "forecasts"):
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='forecasts'"
        ).fetchone()
        ddl_txt = str(sql_row[0] or "") if sql_row is not None else ""
        if "'canonical'" not in ddl_txt or "json_valid" not in ddl_txt:
            _rebuild_table(
                conn,
                "forecasts",
                _table_ddl_for("workstation", "forecasts"),
                "INSERT INTO {tmp} (id, fixture_id, track, model_version, issued_at, "
                "content_hash, payload, strategy_version_id) "
                "SELECT id, fixture_id, track, model_version, issued_at, content_hash, "
                "payload, strategy_version_id FROM forecasts",
            )

    for tbl, cols_csv in (
        (
            "anchor_sentinel_weekly",
            "id, iso_year, iso_week, axis, status, n_fixtures, "
            "metrics_json, note, computed_at",
        ),
        (
            "auto_paper_runs",
            "business_date, anchor_label, strategy, ran_at, candidates, bets, "
            "slips, zero_note, detail_json",
        ),
    ):
        if _table_exists_main(conn, tbl):
            sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            if sql_row is not None and "json_valid" not in str(sql_row[0] or ""):
                _rebuild_table(
                    conn,
                    tbl,
                    _table_ddl_for("workstation", tbl),
                    f"INSERT INTO {{tmp}} ({cols_csv}) "  # noqa: S608
                    f"SELECT {cols_csv} FROM {tbl}",
                )


def _upgrade_workstation_v1_to_v2(
    conn: sqlite3.Connection, layout: StorageLayout | None
) -> None:
    _workstation_v1_additive_cols(conn)
    _workstation_v1_money_rebuilds(conn)
    _workstation_v1_json_rebuilds(conn)

    # Relocate 4 high-churn derived tables to catalog (fail closed if rows exist
    # and catalog is absent or not yet upgraded to v2).
    non_empty_relocated: list[str] = []
    for tbl in RELOCATED_TO_CATALOG_TABLES:
        if _table_exists_main(conn, tbl):
            has_row = conn.execute(f'SELECT 1 FROM "{tbl}" LIMIT 1').fetchone()  # noqa: S608
            if has_row is not None:
                non_empty_relocated.append(tbl)
    if non_empty_relocated:
        if layout is None or not layout.catalog_db_path.is_file():
            raise RuntimeError(
                f"Cannot relocate non-empty tables {non_empty_relocated} without "
                "an initialized catalog.sqlite"
            )
        cat_conn = connect_domain("catalog", layout.catalog_db_path, readonly=False)
        try:
            missing_in_cat = [
                tbl
                for tbl in non_empty_relocated
                if not _table_exists_main(cat_conn, tbl)
            ]
            if missing_in_cat:
                raise RuntimeError(
                    f"catalog.sqlite must be migrated to v2 before relocating "
                    f"{missing_in_cat}"
                )
            for tbl in non_empty_relocated:
                cur = conn.execute(f'SELECT * FROM "{tbl}"')  # noqa: S608
                rows = cur.fetchall()
                if rows:
                    col_names = [d[0] for d in cur.description or ()]
                    cols_sql = ", ".join(f'"{col}"' for col in col_names)
                    marks = ", ".join("?" for _ in col_names)
                    cat_conn.executemany(
                        f'INSERT OR IGNORE INTO "{tbl}" ({cols_sql}) VALUES ({marks})',  # noqa: S608
                        [tuple(r) for r in rows],
                    )
                    cat_conn.commit()
        finally:
            cat_conn.close()
    for tbl in RELOCATED_TO_CATALOG_TABLES:
        conn.execute(f'DROP TABLE IF EXISTS "{tbl}"')

    _archive_and_drop_retired(conn, layout)


def _upgrade_reference_v1_to_v2(
    conn: sqlite3.Connection, layout: StorageLayout | None
) -> None:
    # 1. Export reference.hist_matches -> lake/silver/fdhist/hist_matches/compact.parquet
    if _table_exists_main(conn, "hist_matches"):
        if layout is not None:
            dest = (
                layout.lake_dir
                / "silver"
                / "fdhist"
                / "hist_matches"
                / "compact.parquet"
            )
            _archive_table_to_parquet(conn, "hist_matches", dest)
        conn.execute("DROP TABLE IF EXISTS hist_matches")

    # 2. Archive & drop retired zombie tables in reference.
    _archive_and_drop_retired(conn, layout)

    # 3. Rebuild compact dictionary tables as STRICT, WITHOUT ROWID.
    if _table_exists_main(conn, "markets"):
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='markets'"
        ).fetchone()
        if sql_row is not None and "WITHOUT ROWID" not in str(sql_row[0] or "").upper():
            _rebuild_table(
                conn,
                "markets",
                _table_ddl_for("reference", "markets"),
                "INSERT INTO {tmp} (code, name, kind) SELECT code, name, kind FROM markets",
            )
    if _table_exists_main(conn, "selections"):
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='selections'"
        ).fetchone()
        if sql_row is not None and "WITHOUT ROWID" not in str(sql_row[0] or "").upper():
            _rebuild_table(
                conn,
                "selections",
                _table_ddl_for("reference", "selections"),
                "INSERT INTO {tmp} (market_code, code, label) "
                "SELECT market_code, code, label FROM selections",
            )
    # 4. Seed canonical reference.venues master table (v4 Ex-C9).
    from goalx_backend.data.venues import seed_canonical_venues  # noqa: PLC0415

    seed_canonical_venues(conn)


def _upgrade_catalog_v1_to_v2(
    conn: sqlite3.Connection, layout: StorageLayout | None
) -> None:
    # Ensure v1 additive catalog pieces are in place.
    for table, col, ddl in (
        ("srct_remat_state", "pending_repairs", "TEXT NOT NULL DEFAULT '[]'"),
        ("srct_remat_state", "repair_seq", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if _table_exists_main(conn, table):
            cols = _table_columns(conn, table)
            if col not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    # Drop leftover staging table from any interrupted v1 additive migration.
    conn.execute("DROP TABLE IF EXISTS public_shares__new")
    if _table_exists_main(conn, "public_shares"):
        sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='public_shares'"
        ).fetchone()
        if sql_row is not None and "'measured'" not in str(sql_row[0] or ""):
            _rebuild_table(
                conn,
                "public_shares",
                _table_ddl_for("catalog", "public_shares"),
                "INSERT INTO {tmp} (id, pool_period_id, match_seq, selection_code, share, "
                "origin, source, captured_at, meta) "
                "SELECT id, pool_period_id, match_seq, selection_code, share, "
                "origin, source, captured_at, meta FROM public_shares",
            )
    conn.execute(_RAG_FTS_TABLE_DDL)
    conn.execute(_SRCT_PLAYER_IMPACT_TABLE_DDL)
    for tbl in RELOCATED_TO_CATALOG_TABLES:
        conn.execute(_table_ddl_for("catalog", tbl))
    _archive_and_drop_retired(conn, layout)


def _backup_before_v2_upgrade(layout: StorageLayout) -> None:
    """Create and verify a core RPO=0 backup snapshot before any v1 -> v2 mutation."""
    need_backup = False
    for domain in ALL_STORAGE_DOMAINS:
        db_file = layout.db_path(domain)
        if not db_file.is_file():
            continue
        ro = connect_domain(domain, db_file, readonly=True)
        try:
            uv = read_user_version(ro)
        finally:
            ro.close()
        if uv == 1:
            need_backup = True
            break
    if not need_backup:
        return
    storage_backup.backup_workstation(layout, profile="core", force=True)


def _apply_domain_migration_body(
    conn: sqlite3.Connection,
    domain: StorageDomain,
    current: int,
    layout: StorageLayout | None,
) -> None:
    if current == 1:
        if domain == "workstation":
            _upgrade_workstation_v1_to_v2(conn, layout)
        elif domain == "reference":
            _upgrade_reference_v1_to_v2(conn, layout)
        else:
            _upgrade_catalog_v1_to_v2(conn, layout)
    apply_domain_tables(conn, domain)
    if domain == "reference":
        seed_reference_defaults(conn)
    elif domain == "workstation":
        seed_workstation_defaults(conn)


def _migrate_domain(
    conn: sqlite3.Connection,
    domain: StorageDomain,
    *,
    layout: StorageLayout | None = None,
    skip_backup: bool = False,
) -> int:
    target = DOMAIN_SCHEMA_VERSIONS[domain]
    current = validate_pre_migration_version(conn, target=target)
    if current == target:
        return target
    if current == 1 and layout is not None and not skip_backup:
        _backup_before_v2_upgrade(layout)
    fk_was_on = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    if fk_was_on:
        conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _apply_domain_migration_body(conn, domain, current, layout)
            apply_domain_indexes_and_triggers(conn, domain)
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_issues:
                raise sqlite3.IntegrityError(
                    f"{domain}.sqlite v2 migration failed "
                    f"foreign_key_check: {fk_issues[:5]}"
                )
            record_domain_version(conn, domain)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        if fk_was_on:
            conn.execute("PRAGMA foreign_keys = ON")
    return target


def migrate_workstation(
    conn: sqlite3.Connection,
    *,
    layout: StorageLayout | None = None,
    skip_backup: bool = False,
) -> int:
    """Initialize or upgrade ``workstation.sqlite`` to pure STRICT Schema v2."""
    return _migrate_domain(conn, "workstation", layout=layout, skip_backup=skip_backup)


def migrate_reference(
    conn: sqlite3.Connection,
    *,
    layout: StorageLayout | None = None,
    skip_backup: bool = False,
) -> int:
    """Initialize or upgrade ``reference.sqlite`` to pure STRICT Schema v2."""
    return _migrate_domain(conn, "reference", layout=layout, skip_backup=skip_backup)


def migrate_catalog(
    conn: sqlite3.Connection,
    *,
    layout: StorageLayout | None = None,
    skip_backup: bool = False,
) -> int:
    """Initialize or upgrade ``catalog.sqlite`` to pure STRICT Schema v2."""
    return _migrate_domain(conn, "catalog", layout=layout, skip_backup=skip_backup)


def migrate_combined_v2_test_db(conn: sqlite3.Connection) -> int:
    """Initialize pure STRICT v2 DDL (all three domains) on a single test DB."""
    target = WORKSTATION_SCHEMA_VERSION
    current = validate_pre_migration_version(conn, target=target)
    if current == target:
        return target
    if current != 0:
        raise UnsupportedHistoricalSchemaVersionError(
            current_version=current, required_version=target
        )
    started_tx = not conn.in_transaction
    if started_tx:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for domain in ("reference", "workstation", "catalog"):
            apply_domain_tables(conn, domain)
        seed_reference_defaults(conn)
        seed_workstation_defaults(conn)
        for domain in ("reference", "workstation", "catalog"):
            apply_domain_indexes_and_triggers(conn, domain)
        record_domain_version(conn, "workstation")
        if started_tx:
            conn.commit()
    except BaseException:
        if started_tx:
            conn.rollback()
        raise
    return target


def init_storage_v2(layout: StorageLayout) -> dict[StorageDomain, int]:
    """Create five-domain dirs and initialize/upgrade all three STRICT SQLite DBs."""
    layout.ensure_dirs()
    # Backup ONCE before any domain transitions 1 -> 2.
    _backup_before_v2_upgrade(layout)
    versions: dict[StorageDomain, int] = {}
    # Migrate catalog BEFORE workstation so relocated derived tables copy cleanly.
    order: tuple[StorageDomain, ...] = ("catalog", "reference", "workstation")
    for domain in order:
        conn = connect_domain(domain, layout.db_path(domain))
        try:
            versions[domain] = _migrate_domain(
                conn, domain, layout=layout, skip_backup=True
            )
        finally:
            conn.close()
    return versions


def find_unindexed_foreign_keys(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Return ``(table, fk_column)`` pairs lacking a leading index in ``conn``."""
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM pragma_table_list "
            "WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
    ]
    missing: list[tuple[str, str]] = []
    for tbl in tables:
        fks = conn.execute(f'PRAGMA foreign_key_list("{tbl}")').fetchall()
        if not fks:
            continue
        leading_cols: set[str] = set()
        for idx in conn.execute(f'PRAGMA index_list("{tbl}")').fetchall():
            idx_name = str(idx[1])
            info = conn.execute(f'PRAGMA index_info("{idx_name}")').fetchall()
            if info:
                first = min(info, key=lambda r: int(r[0]))
                if first[2] is not None:
                    leading_cols.add(str(first[2]))
        # Single-column INTEGER PRIMARY KEY (rowid alias) or PK prefix also indexes FKs.
        pk_cols = sorted(
            (int(r[5]), str(r[1]))
            for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()
            if int(r[5]) > 0
        )
        if pk_cols:
            leading_cols.add(pk_cols[0][1])
        seen: set[str] = set()
        for fk in fks:
            from_col = str(fk[3])
            if (
                int(fk[1]) == 0
                and from_col not in leading_cols
                and from_col not in seen
            ):
                missing.append((tbl, from_col))
                seen.add(from_col)
    return missing


def verify_strict_tables(conn: sqlite3.Connection) -> list[str]:
    """Return any user table names that were not created with ``STRICT``."""
    rows = conn.execute(
        "SELECT name FROM pragma_table_list "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND strict = 0 "
        "ORDER BY name"
    ).fetchall()
    return [str(row[0]) for row in rows]
