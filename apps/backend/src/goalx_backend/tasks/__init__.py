"""
Shared task implementations subpackage (split from monolith ``tasks.py``).

``cli``, ``flows``, ``schedules``, ``datasets``, and ``api`` share a single
implementation per task; this package root re-exports every public symbol,
constant, and test-referenced helper for 100% backward compatibility.
"""

from __future__ import annotations

import time as time

from goalx_backend.betting import funnel as funnel_mod
from goalx_backend.betting import probes as probes
from goalx_backend.config import get_settings
from goalx_backend.data import corpus_duckdb as corpus_duckdb
from goalx_backend.data import jc_hhad_gold as jc_hhad_gold
from goalx_backend.data import jc_srct_identity as jc_srct_identity
from goalx_backend.data import mapping as mapping
from goalx_backend.data.ingest import oddsapi as oddsapi
from goalx_backend.data.ingest import sporttery as sporttery
from goalx_backend.data.ingest import srct_asof as srct_asof
from goalx_backend.data.ingest import srct_prematch as srct_prematch
from goalx_backend.data.ingest import srct_remat as srct_remat
from goalx_backend.data.ingest import srct_shift as srct_shift
from goalx_backend.data.ingest import srct_silver as srct_silver
from goalx_backend.data.ingest import uniform as uniform
from goalx_backend.data.ingest.shell import polite_client
from goalx_backend.db import connect
from goalx_backend.tasks._shared import (
    _JC_SILVER_CRON as _JC_SILVER_CRON,
)
from goalx_backend.tasks._shared import (
    _SENTINEL_BUSY_TIMEOUT_MS as _SENTINEL_BUSY_TIMEOUT_MS,
)
from goalx_backend.tasks._shared import (
    _SRCT_ODDS_SILVER as _SRCT_ODDS_SILVER,
)
from goalx_backend.tasks._shared import (
    _SRCT_UNIVERSE_SILVER as _SRCT_UNIVERSE_SILVER,
)
from goalx_backend.tasks._shared import (
    _duck_backlog as _duck_backlog,
)
from goalx_backend.tasks._shared import (
    _in_child_process as _in_child_process,
)
from goalx_backend.tasks._shared import (
    _next_run as _next_run,
)
from goalx_backend.tasks._shared import (
    _record_publication as _record_publication,
)
from goalx_backend.tasks._shared import (
    _run_segment_in_child as _run_segment_in_child,
)
from goalx_backend.tasks._shared import (
    _segment_in_child_or_defer as _segment_in_child_or_defer,
)
from goalx_backend.tasks._shared import (
    corpus_anchor,
    task_conn,
)
from goalx_backend.tasks.evaluation import (
    all_history_funnel_report,
    anchor_sentinel_weekly,
    auto_paper,
    baseline_freeze,
    core15_coverage_audit,
    edge_digest_week,
    edge_scan_day,
    forecast_daily,
    freshness_shadow_day,
    frozen_reconcile,
    funnel_day,
    h8_drift_weekly,
    lottery_ann_weekly,
    m3_evaluation,
    monthly_read_run,
    odds_time_audit,
    pricing_confirm,
    quarterly_light_sweep,
    record_control_events,
    settlement_sweep,
    shadow_retrain_beat,
    standings_watermark_report,
    standings_watermark_view,
    ticket_funnel_report,
    weekly_agent_batch,
    weekly_train,
)
from goalx_backend.tasks.identity import (
    _DEFAULT_MAPPING_SYNC as _DEFAULT_MAPPING_SYNC,
)
from goalx_backend.tasks.identity import (
    _INPUT_RULE_FROZEN as _INPUT_RULE_FROZEN,
)
from goalx_backend.tasks.identity import (
    _INPUT_SILVER_SRCT_ODDS as _INPUT_SILVER_SRCT_ODDS,
)
from goalx_backend.tasks.identity import (
    DISPOSITION_EXCLUDE,
    DISPOSITION_FOLLOW,
    DISPOSITION_MANUAL,
    OUT_OF_WINDOW_SAMPLES,
    ImpactReader,
    baseline_replay_audit,
    cutover_recompute_audit,
    identity_adjudication_queue,
    identity_at,
    identity_closure,
    identity_impact,
    identity_inventory_audit,
    identity_observe_run,
    identity_recompute_audit,
    identity_reconcile_run,
    mapping_audit,
    mapping_sync,
)
from goalx_backend.tasks.identity import (
    _cutover_backtest as _cutover_backtest,
)
from goalx_backend.tasks.identity import (
    _identity_reconcile_run as _identity_reconcile_run,
)
from goalx_backend.tasks.identity import (
    _lifecycle_rows as _lifecycle_rows,
)
from goalx_backend.tasks.identity import (
    _live_mapping_rows as _live_mapping_rows,
)
from goalx_backend.tasks.identity import (
    _materialize_catalog as _materialize_catalog,
)
from goalx_backend.tasks.identity import (
    _recompute_in_snapshot as _recompute_in_snapshot,
)
from goalx_backend.tasks.identity import (
    _runs_of_day as _runs_of_day,
)
from goalx_backend.tasks.identity import (
    _snapshot_db as _snapshot_db,
)
from goalx_backend.tasks.identity import (
    _srct_en_alias_pairs as _srct_en_alias_pairs,
)
from goalx_backend.tasks.identity import (
    _untrusted_consumer_links as _untrusted_consumer_links,
)
from goalx_backend.tasks.ingest import (
    TRACK2_CATCHUP_HOURS,
    anchor_sentinel_capture,
    clubelo_elo_for_team,
    clubelo_sync,
    compact_silver,
    corpus_layer_diff,
    draw_results_publish_time_audit,
    draw_results_sync,
    eu_odds_closing,
    eu_odds_snapshot,
    fd_history_import,
    fotmob_sync,
    guardian_status,
    guardian_sync,
    intel_collection,
    jingcai_snapshot,
    news_pit_beat,
    odds_anchor_dense,
    official_results_reconcile,
    polymarket_shadow_sync,
    pool_backfill,
    pool_snapshot,
    propline_capture,
    scout_line,
    six_axes_derive,
    six_axes_report,
    srcb_collect,
    srct_endpoint_census,
    srct_held_classify,
    srct_night_run,
    srct_pre_salestop_fastlane,
    srct_shift_run,
    srct_tenure_coach_replay,
    srct_tenure_silver_rebuild,
    srct_tenure_sync,
    srct_tenure_two_source_report,
    tm_coach_crosscheck,
    tm_coach_report,
    tm_coach_sync,
    track2_snapshots,
    understat_sync,
    weather_sync,
)
from goalx_backend.tasks.ingest import (
    _capture_track2_fixture as _capture_track2_fixture,
)
from goalx_backend.tasks.ingest import (
    _srct_shift_post_beat_worker as _srct_shift_post_beat_worker,
)
from goalx_backend.tasks.materialize import (
    _DEFAULT_SRCT_REMAT_RUN as _DEFAULT_SRCT_REMAT_RUN,
)
from goalx_backend.tasks.materialize import (
    _gold_rebuild_gold_worker as _gold_rebuild_gold_worker,
)
from goalx_backend.tasks.materialize import (
    _gold_rebuild_segments as _gold_rebuild_segments,
)
from goalx_backend.tasks.materialize import (
    gold_rebuild,
    jc_silver_next_run_at,
    jc_silver_rebuild,
    morning_materialize_run,
    player_impact_remat_run,
    srct_deep_silver_run,
    srct_remat_run,
)
from goalx_backend.tasks.ops import (
    core_backup,
)

__all__ = [
    "DISPOSITION_EXCLUDE",
    "DISPOSITION_FOLLOW",
    "DISPOSITION_MANUAL",
    "OUT_OF_WINDOW_SAMPLES",
    "TRACK2_CATCHUP_HOURS",
    "ImpactReader",
    "all_history_funnel_report",
    "anchor_sentinel_capture",
    "anchor_sentinel_weekly",
    "auto_paper",
    "baseline_freeze",
    "baseline_replay_audit",
    "clubelo_elo_for_team",
    "clubelo_sync",
    "compact_silver",
    "connect",
    "core15_coverage_audit",
    "core_backup",
    "corpus_anchor",
    "corpus_layer_diff",
    "cutover_recompute_audit",
    "draw_results_publish_time_audit",
    "draw_results_sync",
    "edge_digest_week",
    "edge_scan_day",
    "eu_odds_closing",
    "eu_odds_snapshot",
    "fd_history_import",
    "forecast_daily",
    "fotmob_sync",
    "freshness_shadow_day",
    "frozen_reconcile",
    "funnel_day",
    "funnel_mod",
    "get_settings",
    "gold_rebuild",
    "guardian_status",
    "guardian_sync",
    "h8_drift_weekly",
    "identity_adjudication_queue",
    "identity_at",
    "identity_closure",
    "identity_impact",
    "identity_inventory_audit",
    "identity_observe_run",
    "identity_recompute_audit",
    "identity_reconcile_run",
    "intel_collection",
    "jc_silver_next_run_at",
    "jc_silver_rebuild",
    "jingcai_snapshot",
    "lottery_ann_weekly",
    "m3_evaluation",
    "mapping_audit",
    "mapping_sync",
    "monthly_read_run",
    "morning_materialize_run",
    "news_pit_beat",
    "odds_anchor_dense",
    "odds_time_audit",
    "official_results_reconcile",
    "player_impact_remat_run",
    "polite_client",
    "polymarket_shadow_sync",
    "pool_backfill",
    "pool_snapshot",
    "pricing_confirm",
    "propline_capture",
    "quarterly_light_sweep",
    "record_control_events",
    "scout_line",
    "settlement_sweep",
    "shadow_retrain_beat",
    "six_axes_derive",
    "six_axes_report",
    "srcb_collect",
    "srct_deep_silver_run",
    "srct_endpoint_census",
    "srct_held_classify",
    "srct_night_run",
    "srct_pre_salestop_fastlane",
    "srct_remat_run",
    "srct_shift_run",
    "srct_tenure_coach_replay",
    "srct_tenure_silver_rebuild",
    "srct_tenure_sync",
    "srct_tenure_two_source_report",
    "standings_watermark_report",
    "standings_watermark_view",
    "task_conn",
    "ticket_funnel_report",
    "tm_coach_crosscheck",
    "tm_coach_report",
    "tm_coach_sync",
    "track2_snapshots",
    "understat_sync",
    "weather_sync",
    "weekly_agent_batch",
    "weekly_train",
]
