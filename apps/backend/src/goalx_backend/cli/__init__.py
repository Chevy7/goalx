"""
goalx 命令行入口：迁移与一次性采集/训练/预测任务。

与 Prefect flows 对应的命令调用 goalx_backend.tasks 的同一实现（证据
契约只有一份）；无 flow 对应的运维命令（回测/校准/报表）直接用
task_conn 壳。日常定时采集走 Prefect deployments；本 CLI 覆盖初始化与
手工补跑：

    uv run python -m goalx_backend.cli migrate
    uv run python -m goalx_backend.cli ingest-jingcai
    uv run python -m goalx_backend.cli reprocess-sporttery
    uv run python -m goalx_backend.cli ingest-odds
    uv run python -m goalx_backend.cli ingest-hist
    uv run python -m goalx_backend.cli settle
    uv run python -m goalx_backend.cli sync-draw-results
    uv run python -m goalx_backend.cli train-models [--bootstrap N]
    uv run python -m goalx_backend.cli forecast [--date YYYY-MM-DD]
    uv run python -m goalx_backend.cli align-report
    uv run python -m goalx_backend.cli accuracy-score
    uv run python -m goalx_backend.cli pool-sync
    uv run python -m goalx_backend.cli understat-sync [--seasons 2021 2022 ...]
    uv run python -m goalx_backend.cli xg-compare --seasons 2022 2023 2024 2025 2026
    uv run python -m goalx_backend.cli srct-collect --date YYYY-MM-DD
    uv run python -m goalx_backend.cli srct-night [--no-window] [--request-cap N]
    uv run python -m goalx_backend.cli srct-night --list
    uv run python -m goalx_backend.cli srct-shift [--no-window] [--request-cap N]
    uv run python -m goalx_backend.cli jc-collect --match-id 1234567 [--match-id …]
    uv run python -m goalx_backend.cli srct-silver
    uv run python -m goalx_backend.cli srct-odds
    uv run python -m goalx_backend.cli srct-gate
    uv run python -m goalx_backend.cli srct-backfill-lineup [--apply] [--sids ID ...]
    uv run python -m goalx_backend.cli archive-538
    uv run python -m goalx_backend.cli gold-build
    uv run python -m goalx_backend.cli edge-scan [--scanner s1] [--face decade]
    uv run python -m goalx_backend.cli version-register --estimator E \
        --calibration C --params P --label L
    uv run python -m goalx_backend.cli version-promote --id 1 --to live-paper \
        --reason "过门放量"
    uv run python -m goalx_backend.cli hypothesis-mark --h-id H4 --to supported \
        --reason "滞后案例率 63.6% 远超门（人裁）"
    uv run python -m goalx_backend.cli contraction-set --level L1 --reason "主钟触发"
    uv run python -m goalx_backend.cli contraction-read
    uv run python -m goalx_backend.cli proposal-register <提案文件> \
        [--proposal-id P-… --h-id H9]
    uv run python -m goalx_backend.cli monthly-read  # 月读报告（vision 票 04）：
    # 八节只读报告落语料树 reports/monthly/；裁定动作走上方人 CLI，报告只读
    uv run python -m goalx_backend.cli shadow-retrain  # 影子重训拍（vision 票 07）：
    # 漂移 PSI/月度兜底→重训独立目录→注册 shadow→同流量双写；永无自动晋升
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from functools import partial

from goalx_backend import datasets
from goalx_backend import tasks as tasks
from goalx_backend.cli.corpus import (
    _cmd_core15_coverage_audit,
    _cmd_corpus_report,
    _cmd_decade_context,
    _cmd_e2e_corpus,
    _cmd_elo_build,
    _cmd_gold_build,
    _cmd_gold_repair_diff,
    _cmd_hhad_replay,
    _cmd_jc_hhad_gold,
    _cmd_prematch_standings,
    _cmd_rag_embed,
    _cmd_research_backfill,
    _cmd_six_axes_derive,
    _cmd_six_axes_report,
    _cmd_srct_gate,
    _cmd_srct_tenure_silver,
    completeness_report,
)
from goalx_backend.cli.evaluation import (
    _cmd_accuracy_score,
    _cmd_backtest,
    _cmd_baseline_compare,
    _cmd_baseline_replay_audit,
    _cmd_book_close_align,
    _cmd_bucket_reaudit,
    _cmd_calibrate_haircut,
    _cmd_clv_decade,
    _cmd_clv_reconcile,
    _cmd_decade_skill,
    _cmd_delay_audit,
    _cmd_drift_replay_report,
    _cmd_edge_scan,
    _cmd_forecast,
    _cmd_guardrail_report,
    _cmd_haircut_decade,
    _cmd_market_lambda_report,
    _cmd_model_layers,
    _cmd_pbo_feasibility,
    _cmd_pool_replay_report,
    _cmd_price_edge_audit,
    _cmd_signal_attribution,
    _cmd_ticket_funnel,
    _cmd_train_models,
    _cmd_unlock_report,
    _cmd_xg_compare,
)
from goalx_backend.cli.governance import (
    _cmd_contraction_read,
    _cmd_contraction_set,
    _cmd_hypothesis_mark,
    _cmd_pricing_confirm,
    _cmd_proposal_register,
    _cmd_quality_gate_evaluate,
    _cmd_quant_audit,
    _cmd_version_promote,
    _cmd_version_register,
)
from goalx_backend.cli.identity import (
    _cmd_align_report,
    _cmd_cutover_recompute,
    _cmd_draw_results_publish_time,
    _cmd_identity_adjudicate,
    _cmd_identity_at,
    _cmd_identity_audit,
    _cmd_identity_closure,
    _cmd_identity_impact,
    _cmd_identity_recompute,
    _cmd_identity_variant,
    _cmd_jc_srct_identity,
    _cmd_mapping_audit,
    _cmd_mapping_sync,
    _cmd_official_reconcile,
    _cmd_repair_sale_status,
    _cmd_set_alias,
    _cmd_srct_identity_dispositions,
    _cmd_srct_identity_reconcile,
    _cmd_srct_restore_audit,
    _cmd_srct_stoploss_report,
    _cmd_srct_tenure_reconcile,
    _cmd_srct_tenure_replay,
)
from goalx_backend.cli.ingest_feeds import (
    _cmd_archive_538,
    _cmd_clubelo_elo,
    _cmd_guardian_news_funnel,
    _cmd_guardian_news_pilot,
    _cmd_guardian_status,
    _cmd_ingest_hist,
    _cmd_ingest_jingcai,
    _cmd_ingest_odds,
    _cmd_jc_audit,
    _cmd_jc_backfill,
    _cmd_jc_collect,
    _cmd_jc_menu,
    _cmd_jc_menu_baseline,
    _cmd_jc_raw_coverage,
    _cmd_jc_sale_timeline,
    _cmd_jc_settlement_audit,
    _cmd_jc_silver,
    _cmd_news_pit_beat,
    _cmd_news_signal,
    _cmd_pool_backfill,
    _cmd_propline_backfill_verified,
    _cmd_propline_capture,
    _cmd_propline_verify_bind,
    _cmd_reprocess_sporttery,
    _cmd_standings_watermark,
    _cmd_tm_coach_crosscheck,
    _cmd_tm_coach_report,
    _cmd_tm_player_bridge,
    _cmd_tm_snapshot_sync,
    _cmd_venues_extract,
    _cmd_zucai_goals4_heal,
)
from goalx_backend.cli.ingest_srct import (
    _cmd_srct_backfill_lineup,
    _cmd_srct_collect,
    _cmd_srct_day_catalog,
    _cmd_srct_endpoint_census,
    _cmd_srct_freeze_baseline,
    _cmd_srct_held_classify,
    _cmd_srct_market,
    _cmd_srct_odds,
    _cmd_srct_odds_recollect,
    _cmd_srct_odds_silver_diff,
    _cmd_srct_odds_time_audit,
    _cmd_srct_results,
    _cmd_srct_silver,
)
from goalx_backend.cli.ops import (
    _cmd_audit_ledger,
    _cmd_calibration_refresh,
    _cmd_freshness_shadow,
    _cmd_frozen_reconcile,
    _cmd_funnel_report,
    _cmd_ledger_digest,
    _cmd_migrate,
    _cmd_migrate_storage_v2,
    _cmd_morning_check,
    _cmd_multiline_bounds,
    _cmd_ops,
    _cmd_ops_alert_check,
    _cmd_ops_backup_core,
    _cmd_ops_deploy_macos,
    _cmd_ops_relocate_rag_embeddings,
    _cmd_ops_restore_core,
    _cmd_ops_verify_backup,
    _cmd_seed_demo,
    _cmd_settle,
    _cmd_sync_draw_results,
    _cmd_watchdog,
)
from goalx_backend.cli.parser_core import register_parser_core
from goalx_backend.cli.parser_corpus import register_parser_corpus
from goalx_backend.cli.parser_research import register_parser_research
from goalx_backend.config import get_settings
from goalx_backend.tasks import corpus_anchor as corpus_anchor
from goalx_backend.tasks import task_conn as task_conn


def build_parser() -> argparse.ArgumentParser:
    """Construct the flat GoalX CLI ArgumentParser across all domain groups."""
    parser = argparse.ArgumentParser(prog="goalx", description="GoalX 量化工作站命令行")
    sub = parser.add_subparsers(dest="command", required=True)
    register_parser_core(sub)
    register_parser_research(sub)
    register_parser_corpus(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI 入口。"""
    args = build_parser().parse_args(argv)
    handlers: dict[str, Callable[[], None]] = {
        "migrate": _cmd_migrate,
        "venues-extract": _cmd_venues_extract,
        "ingest-jingcai": _cmd_ingest_jingcai,
        "reprocess-sporttery": _cmd_reprocess_sporttery,
        "ingest-odds": _cmd_ingest_odds,
        "propline-capture": _cmd_propline_capture,
        "ingest-hist": _cmd_ingest_hist,
        "settle": _cmd_settle,
        "funnel-report": lambda: _cmd_funnel_report(args),
        "freshness-shadow-day": lambda: _cmd_freshness_shadow(args),
        "multiline-bounds-report": _cmd_multiline_bounds,
        "frozen-reconcile": _cmd_frozen_reconcile,
        "guardian-news-funnel": lambda: _cmd_guardian_news_funnel(args),
        "sync-draw-results": _cmd_sync_draw_results,
        "official-reconcile": _cmd_official_reconcile,
        "audit-ledger": _cmd_audit_ledger,
        "ledger-digest": lambda: _cmd_ledger_digest(args),
        "train-models": lambda: _cmd_train_models(args),
        "forecast": lambda: _cmd_forecast(args),
        "align-report": _cmd_align_report,
        "accuracy-score": _cmd_accuracy_score,
        "set-alias": lambda: _cmd_set_alias(args),
        "backtest": lambda: _cmd_backtest(args),
        "research-backfill": _cmd_research_backfill,
        "baseline-compare": _cmd_baseline_compare,
        "unlock-report": _cmd_unlock_report,
        "market-lambda-report": _cmd_market_lambda_report,
        "haircut-decade": _cmd_haircut_decade,
        "guardrail-report": lambda: _cmd_guardrail_report(args),
        "decade-skill-report": lambda: _cmd_decade_skill(args),
        "clv-decade-report": lambda: _cmd_clv_decade(args),
        "book-close-align": lambda: _cmd_book_close_align(args),
        "jc-srct-identity": lambda: _cmd_jc_srct_identity(args),
        "srct-stoploss-report": lambda: _cmd_srct_stoploss_report(args),
        "srct-day-catalog": lambda: _cmd_srct_day_catalog(args),
        "srct-identity-reconcile": lambda: _cmd_srct_identity_reconcile(args),
        "srct-identity-dispositions": lambda: _cmd_srct_identity_dispositions(args),
        "ops-alert-check": lambda: _cmd_ops_alert_check(args),
        "ops": lambda: _cmd_ops(args),
        "migrate-storage-v2": lambda: _cmd_migrate_storage_v2(args),
        "srct-restore-audit": lambda: _cmd_srct_restore_audit(args),
        "identity-adjudicate": lambda: _cmd_identity_adjudicate(args),
        "identity-variant": lambda: _cmd_identity_variant(args),
        "propline-verify-bind": lambda: _cmd_propline_verify_bind(args),
        "propline-backfill-verified": lambda: _cmd_propline_backfill_verified(args),
        "jc-settlement-audit": lambda: _cmd_jc_settlement_audit(args),
        "zucai-goals4-heal": lambda: _cmd_zucai_goals4_heal(args),
        "srct-freeze-baseline": lambda: _cmd_srct_freeze_baseline(args),
        "jc-hhad-gold": lambda: _cmd_jc_hhad_gold(args),
        "hhad-replay": lambda: _cmd_hhad_replay(args),
        "signal-attribution-report": lambda: _cmd_signal_attribution(args),
        "model-layers-report": lambda: _cmd_model_layers(args),
        "guardian-news-pilot": lambda: _cmd_guardian_news_pilot(args),
        "news-signal-report": lambda: _cmd_news_signal(args),
        "bucket-reaudit": lambda: _cmd_bucket_reaudit(args),
        "calibrate-haircut": _cmd_calibrate_haircut,
        "clv-reconcile": _cmd_clv_reconcile,
        "pool-backfill": lambda: _cmd_pool_backfill(args),
        "xg-compare": lambda: _cmd_xg_compare(args),
        "pbo-feasibility": lambda: _cmd_pbo_feasibility(args),
        "corpus-report": lambda: _cmd_corpus_report(args),
        "pool-replay-report": lambda: _cmd_pool_replay_report(args),
        "drift-replay-report": lambda: _cmd_drift_replay_report(args),
        "srct-collect": lambda: _cmd_srct_collect(args),
        "srct-results": lambda: _cmd_srct_results(args),
        "elo-build": lambda: _cmd_elo_build(args),
        "gold-build": lambda: _cmd_gold_build(args),
        "gold-repair-diff": lambda: _cmd_gold_repair_diff(args),
        "srct-silver": lambda: _cmd_srct_silver(args),
        "srct-odds": lambda: _cmd_srct_odds(args),
        "srct-market": lambda: _cmd_srct_market(args),
        "srct-gate": lambda: _cmd_srct_gate(args),
        "srct-backfill-lineup": lambda: _cmd_srct_backfill_lineup(args),
        "delay-audit": lambda: _cmd_delay_audit(args),
        "price-edge-audit": lambda: _cmd_price_edge_audit(args),
        "edge-scan": lambda: _cmd_edge_scan(args),
        "morning-check": _cmd_morning_check,
        "watchdog": lambda: _cmd_watchdog(args),
        "calibration-refresh": lambda: _cmd_calibration_refresh(args),
        "news-pit-beat": lambda: _cmd_news_pit_beat(args),
        "guardian-status": _cmd_guardian_status,
        "rag-embed": lambda: _cmd_rag_embed(args),
        "repair-sale-status": lambda: _cmd_repair_sale_status(args),
        "jc-collect": lambda: _cmd_jc_collect(args),
        "jc-silver": lambda: _cmd_jc_silver(args),
        "jc-backfill": lambda: _cmd_jc_backfill(args),
        "jc-audit": lambda: _cmd_jc_audit(args),
        "mapping-sync": lambda: _cmd_mapping_sync(args),
        "mapping-audit": lambda: _cmd_mapping_audit(args),
        "identity-audit": lambda: _cmd_identity_audit(args),
        "identity-impact": lambda: _cmd_identity_impact(args),
        "identity-at": lambda: _cmd_identity_at(args),
        "identity-closure": _cmd_identity_closure,
        "baseline-replay-audit": lambda: _cmd_baseline_replay_audit(args),
        "core15-coverage-audit": lambda: _cmd_core15_coverage_audit(args),
        "draw-results-publish-time": lambda: _cmd_draw_results_publish_time(args),
        "srct-held-classify": lambda: _cmd_srct_held_classify(args),
        "standings-watermark": lambda: _cmd_standings_watermark(args),
        "srct-odds-silver-diff": lambda: _cmd_srct_odds_silver_diff(args),
        "srct-endpoint-census": lambda: _cmd_srct_endpoint_census(args),
        "srct-odds-time-audit": lambda: _cmd_srct_odds_time_audit(args),
        "jc-menu": lambda: _cmd_jc_menu(args),
        "jc-menu-baseline": lambda: _cmd_jc_menu_baseline(args),
        "ticket-funnel": lambda: _cmd_ticket_funnel(args),
        "jc-sale-timeline": lambda: _cmd_jc_sale_timeline(args),
        "jc-raw-coverage": lambda: _cmd_jc_raw_coverage(args),
        "srct-odds-recollect": lambda: _cmd_srct_odds_recollect(args),
        "identity-recompute": lambda: _cmd_identity_recompute(args),
        "cutover-recompute": lambda: _cmd_cutover_recompute(args),
        "clubelo-elo": lambda: _cmd_clubelo_elo(args),
        "tm-coach-report": _cmd_tm_coach_report,
        "tm-coach-crosscheck": lambda: _cmd_tm_coach_crosscheck(args),
        "tm-snapshot-sync": lambda: _cmd_tm_snapshot_sync(args),
        "tm-player-bridge": lambda: _cmd_tm_player_bridge(args),
        "srct-tenure-silver": _cmd_srct_tenure_silver,
        "srct-tenure-reconcile": lambda: _cmd_srct_tenure_reconcile(args),
        "srct-tenure-replay": lambda: _cmd_srct_tenure_replay(args),
        "prematch-standings": lambda: _cmd_prematch_standings(args),
        "decade-context": lambda: _cmd_decade_context(args),
        "six-axes-derive": _cmd_six_axes_derive,
        "six-axes-report": _cmd_six_axes_report,
        "archive-538": lambda: _cmd_archive_538(args),
        "seed-demo": _cmd_seed_demo,
        "e2e-corpus": _cmd_e2e_corpus,
        "version-register": lambda: _cmd_version_register(args),
        "version-promote": lambda: _cmd_version_promote(args),
        "quality-gate-evaluate": lambda: _cmd_quality_gate_evaluate(args),
        "hypothesis-mark": lambda: _cmd_hypothesis_mark(args),
        "contraction-set": lambda: _cmd_contraction_set(args),
        "contraction-read": _cmd_contraction_read,
        "proposal-register": lambda: _cmd_proposal_register(args),
        "pricing-confirm": lambda: _cmd_pricing_confirm(args),
        "quant-audit": lambda: _cmd_quant_audit(args),
    }
    # 注册数据集命令（票 02 起）：dispatch 与手写面向同一 tasks 函数；
    # cli=False 记录不派生（official-reconcile 手写 handler 带 pending_manual 走查）
    from goalx_backend.cli.runtime import guard_retired_dataset_cli  # noqa: PLC0415

    def _run_dataset_spec(s: datasets.DatasetSpec) -> None:
        guard_retired_dataset_cli(s.command)
        datasets.run_cli(s, args)

    for spec in datasets.cli_specs():
        handlers[spec.command] = partial(_run_dataset_spec, spec)
    handlers[args.command]()
    return 0


__all__ = [
    "_cmd_accuracy_score",
    "_cmd_align_report",
    "_cmd_archive_538",
    "_cmd_audit_ledger",
    "_cmd_backtest",
    "_cmd_baseline_compare",
    "_cmd_baseline_replay_audit",
    "_cmd_book_close_align",
    "_cmd_bucket_reaudit",
    "_cmd_calibrate_haircut",
    "_cmd_calibration_refresh",
    "_cmd_clubelo_elo",
    "_cmd_clv_decade",
    "_cmd_clv_reconcile",
    "_cmd_contraction_read",
    "_cmd_contraction_set",
    "_cmd_core15_coverage_audit",
    "_cmd_corpus_report",
    "_cmd_cutover_recompute",
    "_cmd_decade_context",
    "_cmd_decade_skill",
    "_cmd_delay_audit",
    "_cmd_draw_results_publish_time",
    "_cmd_drift_replay_report",
    "_cmd_e2e_corpus",
    "_cmd_edge_scan",
    "_cmd_elo_build",
    "_cmd_forecast",
    "_cmd_freshness_shadow",
    "_cmd_frozen_reconcile",
    "_cmd_funnel_report",
    "_cmd_gold_build",
    "_cmd_gold_repair_diff",
    "_cmd_guardian_news_funnel",
    "_cmd_guardian_news_pilot",
    "_cmd_guardian_status",
    "_cmd_guardrail_report",
    "_cmd_haircut_decade",
    "_cmd_hhad_replay",
    "_cmd_hypothesis_mark",
    "_cmd_identity_adjudicate",
    "_cmd_identity_at",
    "_cmd_identity_audit",
    "_cmd_identity_closure",
    "_cmd_identity_impact",
    "_cmd_identity_recompute",
    "_cmd_identity_variant",
    "_cmd_ingest_hist",
    "_cmd_ingest_jingcai",
    "_cmd_ingest_odds",
    "_cmd_jc_audit",
    "_cmd_jc_backfill",
    "_cmd_jc_collect",
    "_cmd_jc_hhad_gold",
    "_cmd_jc_menu",
    "_cmd_jc_menu_baseline",
    "_cmd_jc_raw_coverage",
    "_cmd_jc_sale_timeline",
    "_cmd_jc_settlement_audit",
    "_cmd_jc_silver",
    "_cmd_jc_srct_identity",
    "_cmd_ledger_digest",
    "_cmd_mapping_audit",
    "_cmd_mapping_sync",
    "_cmd_market_lambda_report",
    "_cmd_migrate",
    "_cmd_migrate_storage_v2",
    "_cmd_model_layers",
    "_cmd_morning_check",
    "_cmd_multiline_bounds",
    "_cmd_news_pit_beat",
    "_cmd_news_signal",
    "_cmd_official_reconcile",
    "_cmd_ops",
    "_cmd_ops_alert_check",
    "_cmd_ops_backup_core",
    "_cmd_ops_deploy_macos",
    "_cmd_ops_relocate_rag_embeddings",
    "_cmd_ops_restore_core",
    "_cmd_ops_verify_backup",
    "_cmd_pbo_feasibility",
    "_cmd_pool_backfill",
    "_cmd_pool_replay_report",
    "_cmd_prematch_standings",
    "_cmd_price_edge_audit",
    "_cmd_pricing_confirm",
    "_cmd_propline_backfill_verified",
    "_cmd_propline_capture",
    "_cmd_propline_verify_bind",
    "_cmd_proposal_register",
    "_cmd_quality_gate_evaluate",
    "_cmd_quant_audit",
    "_cmd_rag_embed",
    "_cmd_repair_sale_status",
    "_cmd_reprocess_sporttery",
    "_cmd_research_backfill",
    "_cmd_seed_demo",
    "_cmd_set_alias",
    "_cmd_settle",
    "_cmd_signal_attribution",
    "_cmd_six_axes_derive",
    "_cmd_six_axes_report",
    "_cmd_srct_backfill_lineup",
    "_cmd_srct_collect",
    "_cmd_srct_day_catalog",
    "_cmd_srct_endpoint_census",
    "_cmd_srct_freeze_baseline",
    "_cmd_srct_gate",
    "_cmd_srct_held_classify",
    "_cmd_srct_identity_dispositions",
    "_cmd_srct_identity_reconcile",
    "_cmd_srct_market",
    "_cmd_srct_odds",
    "_cmd_srct_odds_recollect",
    "_cmd_srct_odds_silver_diff",
    "_cmd_srct_odds_time_audit",
    "_cmd_srct_restore_audit",
    "_cmd_srct_results",
    "_cmd_srct_silver",
    "_cmd_srct_stoploss_report",
    "_cmd_srct_tenure_reconcile",
    "_cmd_srct_tenure_replay",
    "_cmd_srct_tenure_silver",
    "_cmd_standings_watermark",
    "_cmd_sync_draw_results",
    "_cmd_ticket_funnel",
    "_cmd_tm_coach_crosscheck",
    "_cmd_tm_coach_report",
    "_cmd_tm_player_bridge",
    "_cmd_tm_snapshot_sync",
    "_cmd_train_models",
    "_cmd_unlock_report",
    "_cmd_venues_extract",
    "_cmd_version_promote",
    "_cmd_version_register",
    "_cmd_watchdog",
    "_cmd_xg_compare",
    "_cmd_zucai_goals4_heal",
    "build_parser",
    "completeness_report",
    "get_settings",
    "main",
]
