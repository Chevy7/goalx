"""表→归属域的规范登记（ADR-0008）：SQL 归属执法测试消费。"""

from __future__ import annotations

OWNERS: dict[str, set[str]] = {
    "data": {
        "fixtures",
        "teams",
        "team_aliases",
        "competitions",
        "venues",
        "match_codes",
        # 票 77：跨源场次映射物化（data/mapping.py）
        "source_match_links",
        # srct-identity-followup 批 1：链接版本留痕（data/mapping.py；DDL v73）
        "source_match_link_events",
        # srct-identity-followup 批 2d：策略产物发布账（data/publications.py；DDL v74）
        "build_publications",
        # 续修规格：复审时点队名绑定冻结快照（data/identity_audit 只读；DDL v73）
        "team_alias_freeze",
        # srct-identity-repair 批 0：身份不可用名单（data/identity_exclusions.py）
        "identity_exclusions",
        # srct-identity-repair 批 1：PropLine 显式验证绑定审计账
        # （data/ingest/propline.py；DDL 在 migrations v66）
        "propline_verified_binds",
        # srct-identity-repair 批 3：哨兵行级隔离 + 整对阻断定点解除
        # （data/identity_exclusions.py；DDL 在 migrations v70）
        "quote_snapshot_exclusions",
        "quote_source_rescinds",
        # duckdb 表函数（非 sqlite 表）：语料 parquet 读归 data 域
        # （gold_repair 差分读 gold parquet；corpus_duckdb 建视图同族）
        "read_parquet",
        "json_each",  # SQLite table-valued parameter expansion in data readers
        "pragma_table_list",  # SQLite table-valued schema catalog check in data/venues
        "evidence",  # separate append-only research ledger
        "odds_snapshots",
        "sale_statuses",
        # 票 08：新鲜度双口径影子测量（data/quote_evidence.py）
        "freshness_shadow",
        # measure-07：同步报价账本（data/price_ledger.py，A 线仪器）
        "price_deviation_ledger",
        "quote_observations",
        "had_quote_confirmations",
        "parlay_formula_tables",
        "quote_confirmations",
        "draw_results",
        "draw_result_revisions",
        "draw_sync_runs",
        "hist_matches",
        "cost_ledger",
        # 票 43：彩池域表归 data/pool.py
        "pool_periods",
        "pool_states",
        # srct-identity-repair 批 2：期级状态隔离登记（data/pool.py，v69）
        "pool_state_quarantine",
        "public_shares",
        "pool_matches",
        "pool_sync_runs",
        # 票 44：官方赛果事实源观测 + 对账 + 覆盖维表（reconcile/uniform）
        "uniform_result_observations",
        "draw_reconciliation_runs",
        "source_coverage",
        # 票 45：Understat xG 特征层（ingest/understat.py）
        "understat_matches",
        "understat_sync_runs",
        # 票 74：clubelo Elo 评级层（ingest/clubelo.py）
        "elo_ratings",
        # 票 49 采集先行：源B欧指变化时序（ingest/srcb.py）
        "srcb_change_rows",
        "srcb_change_runs",
        # 票 55 切片 11：CorpusStore 语料树 checkpoint（data/corpus_store.py，
        # 语料树独立 SQLite，不进运行面 migrations）
        "raw_artifacts",
        "corrupt_archive_quarantine",
        "dataset_watermarks",
        "ops_alert_events",
        # 票 55 切片 13：夜班台账（日级状态 + 每夜摘要，同 checkpoint 库）
        "srct_day_status",
        # 票 18：老季深度判定（同 checkpoint 库，跨夜不重探）
        "srct_season_depth",
        # PR#125：月度探针账本（同 checkpoint 库，任一月正证据即升全深）
        "srct_season_probe_months",
        # 票 65 当期班：sid 建档（联赛/开球/scope 资格）
        "srct_shift_matches",
        # 票 71 JC 当期拍：matchId 建档（kickoff/收口旗）
        "jc_shift_matches",
        # 票 67 JC 回填日账（done 日不重枚举）
        "jc_backfill_days",
        "srct_deep_backfill_days",
        # 票 55/56 切片 14/15：corpus.duckdb 银层四视图（data 包建视图并查询）
        "fixture_universe",
        # Ticket 06: APAC 独立完场深度视图（不混入欧洲 15 赛分母）
        "apac_fixture_universe",
        # quant-data-repair 票 04：源T 盘口与分析页银层视图（已持有项盘点只读）
        "market_quote",
        "match_analysis",
        # srct-identity-repair 批 1：全赛事日页目录视图（同上）
        "day_catalog",
        "xg_observation",
        "odds_change_event",
        "bookmaker",
        "srct_night_summaries",
        # feature-mining 票 36：JC 银层事件视图（ingest/jc_silver.py 物化，
        # data/jc_hhad_features.py 特征面只读消费）
        "jc_sp_change_event",
        # autoresearch 票 18：detail 银层视图（data/coach_crosscheck 只读消费）
        "match_detail",
        # 票 78：自算 Elo 逐场赛前值（ingest/elo_silver.py 物化）
        "elo_self",
        # 票 05：独立内生主裁判与客旅休整特征视图（data/endogenous_features.py 物化）
        "endogenous_match_features",
        # Wave A: 源T 深度 8 表 / FotMob / Open-Meteo / Polymarket 只读影子视图
        "srct_half_stats",
        "srct_match_events",
        "srct_lineups_deep",
        "prematch_news",
        "srct_injuries_deep",
        "srct_player_ratings",
        "srct_player_impact",
        "srct_day_halftime",
        "srct_odds_entities",
        "srct_analysis_deep",
        "fotmob_expected_lineups",
        "fotmob_injuries",
        "fotmob_xg",
        "prematch_weather_forecast",
        "polymarket_markets",
        "polymarket_orderbooks",
        "polymarket_trades",
        # 票 79：卫报语料游标状态机 + 500/日请求账本（checkpoint 库）
        "guardian_sync_state",
        "guardian_request_days",
        # autoresearch 票 17：新闻 PIT 前向夜拍游标 + 逐拍摘要
        # （ingest/news_pit.py，同 checkpoint 库）
        "news_pit_state",
        "news_pit_beats",
        # edge-deep 票 13（U11）：lottery.gov.cn 公告列表页周拍
        # （ingest/lottery_gov.py，逐拍摘要 + 已知条目 diff 账，同 checkpoint 库）
        "lottery_gov_beats",
        "lottery_gov_entries",
        # 2026-09-30：bronze sid 索引 + 文件锚台账（解析层防重 O(1) 载体）
        "bronze_sids",
        "bronze_sid_backfill",
        # 票 11：增量物化状态（水位+计数护栏快照；DDL 在 corpus_store，
        # 消费方 data/ingest/srct_remat.py）
        "srct_remat_state",
        # odds-read-switch 票 03：remat 互斥锁 + live 锚定分区 sidecar
        "srct_remat_lock",
        # srct-identity-repair 票 11：锁接管审计（append-only，同锁属主）
        "srct_remat_lock_takeovers",
        "srct_live_sid_partitions",
        # backtest-decade A4：行政判赛排除表（data/hygiene.py 单一取数口）
        "admin_match_exclusions",
        # backtest-decade B：gold 特征面（data/gold.py 物化，语料树 parquet）
        "match_features",
        # autoresearch 票 18：TM 教练任职层 + 换帅事件派生面
        # （ingest/tm_coach.py 采集；data/coach_changes.py 派生重建）
        "tm_coach_tenures",
        "tm_club_seasons",
        "coach_change_events",
        "coach_change_samples",
        "tm_coach_sync_runs",
        # vision-build 票 09：六轴 ② 阵型族条件面 + ④ 底蕴硬层四因子
        # （data/formations.py + data/pedigree.py 派生重建）
        "formation_family_facet",
        "club_pedigree",
        "face_derive_state",
        # mining-loop 票 09：源T 任期/队籍 silver 两表（data/srct_tenure_silver
        # 全量重建；票 10 身份切换的读缝底座，v61）
        "srct_coach_tenures",
        "srct_club_seasons",
        # edge-deep 票 12（E-48 H13 先行）：赛前积分榜派生面
        # （data/prematch_standings.rebuild 全量重建，票 29 设计稿，v63）
        "prematch_standings",
        # feature-mining 票 05：书商×每场收盘对齐件（data/close_alignment.py，
        # 研究库面——DDL 在 migrations RESEARCH_MIGRATIONS v2，infra 例外）
        "book_close_alignment",
        "book_close_state",
        # feature-mining 票 06：JC SP↔源T sid 历史身份对齐件
        # （data/jc_srct_identity.py，研究库面——DDL 在 RESEARCH_MIGRATIONS
        # v7，infra 例外同上）
        "jc_srct_identity",
        "jc_srct_name_variants",
        "jc_srct_identity_state",
        # srct-identity-repair 批 1：JC↔全赛事目录身份面 v2（同属主；
        # DDL 在 RESEARCH_MIGRATIONS v8）
        "jc_srct_catalog",
        "jc_srct_catalog_variants",
        "jc_srct_catalog_state",
        # srct-identity-repair 批 5：人工裁决通道（append-only；同属主，
        # DDL 在 RESEARCH_MIGRATIONS v9；v1 桥 v7 三表冻结退役不再重建）
        "jc_identity_adjudications",
        # 4,349 miss LLM 映射机制：手动名变体持久供给（append-only；同
        # 属主，DDL 在 RESEARCH_MIGRATIONS v10；消费口=resolver pair_hits
        # 别名展开，同族未来场次自然自动链）
        "jc_srct_manual_variants",
        # feature-mining 票 08：A1 dcaribou 冻结快照 bronze 八表 + run 台账
        # （ingest/tm_snapshot.py 采集；研究库 RESEARCH_MIGRATIONS v4）
        "tm_snap_players",
        "tm_snap_player_valuations",
        "tm_snap_competitions",
        "tm_snap_clubs",
        "tm_snap_games",
        "tm_snap_appearances",
        "tm_snap_transfers",
        "tm_snap_game_lineups",
        "tm_snap_runs",
        # feature-mining 票 08：身份桥 v1（data/tm_player_identity.py；
        # 源T pid ↔ 快照 player_id 确定性链接 + 人工队列 + 账，研究库）
        "tm_club_links",
        "tm_club_bridge_queue",
        "tm_player_links",
        "tm_player_bridge_queue",
        "tm_player_bridge_runs",
        # feature-mining 票 07：十年 as-of 四件套（研究库三表，
        # data/decade_context.rebuild 全量重建，research v3）
        "decade_match_context",
        "decade_team_schedule",
        "decade_derive_state",
    },
    "modelling": {"forecasts", "forecast_coverage"},
    "evaluation": {
        "backtest_runs",
        "backtest_predictions",
        "backtest_bets",
        "backtest_metrics",
        # qdr2 折留痕：walk-forward 训练折账（evaluation/backtest.py 写口；
        # 研究库 RESEARCH_MIGRATIONS v13，append-only）
        "backtest_folds",
        "haircut_calibrations",
        # auto-paper 票 01：决策锚基准冻结（evaluation/baseline_freeze.py）
        "market_baseline_snapshots",
        # auto-paper 票 02：前瞻准确率评分行（evaluation/accuracy.py）
        "forecast_scores",
        # autoresearch 票 01/04：探索轨发现台账 + 扫描器观测留痕
        # （evaluation/edge_scan.py）
        "edge_findings",
        "edge_observations",
        # autoresearch 票 34：断点哨兵周级留痕（evaluation/anchor_sentinel.py）
        "anchor_sentinel_weekly",
        # vision-build 票 02：假设注册表两表（evaluation/hypothesis_registry.py）
        "hypothesis_registry",
        "hypothesis_attempts",
        # vision-build 票 08：收缩双钟两账（evaluation/contraction.py）
        "contraction_transitions",
        "contraction_clock_readings",
        # vision-build 票 03：周批 agent 三账（evaluation/weekly_agent.py；
        # 锚账写口在 contraction.ensure_exploration_anchor）
        "llm_proposal_costs",
        "weekly_agent_state",
        "exploration_clock_anchor",
        # vision-build 票 04 缝回填：四信号触发史账（evaluation/
        # contraction.py 属主——读口 B.3/晨检；写口=月读 record_rescan_signals）
        "rescan_signal_events",
        # vision-build 票 06 / v4 Ticket 04：RAG 检索表（evaluation/rag.py 属主）
        "rag_embeddings",
        "rag_fts",
        # vision-build 票 07：影子重训触发台账（evaluation/shadow.py 属主：
        # 写口=run_shadow_retrain_beat；读口=月读⑤ retrain_event_counts）
        "shadow_retrain_events",
        # vision-build 票 11：challenger 质量门两账（evaluation/quality_gate.py
        # 属主：冻结面写口=freeze_gate_spec（注册拍）；门账写口=
        # evaluate_quality_gate（人 CLI）；读口=promote 硬门+晨检 26 项+月读⑤）
        "quality_gate_specs",
        "quality_gate_events",
    },
    "betting": {
        "bets",
        "bet_legs",
        "clv_records",
        # Ticket 11: 线下体彩店执行回执与跌破红线弃单账（append-only, STRICT）
        "bet_execution_receipts",
        # MD-03: 单场人工研判笔记（RPO=0, append-only, STRICT, workstation.sqlite）
        "fixture_notes",
        # auto-paper 票 03：auto 锚执行台账（写口=probes auto-v2；史行含已退役 auto-v1）
        "auto_paper_runs",
        "bet_slips",
        "bet_price_timeline",
        "combinations",
        "pool_picks",
        "settlements",
        "settlement_revisions",
        "bankroll_events",
        "funnel_days",
        "funnel_fixture_days",
        "track2_snapshots",
        "frozen_decisions",
        "frozen_decision_divergences",
        # vision-build 票 01：策略版本状态机两表（betting/versioning.py）
        "strategy_versions",
        "version_transitions",
    },
    # 票 09/11：LLM 线域（M3）——divergences 脚手架表移交 llm
    "llm": {"intel_observations", "divergences", "review_items", "blind_reviews"},
}

# 未登记表 = migrations 播种（markets/selections 种子），无归属包写它们；
# ev_assessments 脚手架已 DROP（票 48：派生信号不落表）。
