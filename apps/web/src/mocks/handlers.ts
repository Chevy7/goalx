import { HttpResponse, http } from "msw";
import type { components } from "../api/generated/schema";
import type {
	BacktestRun,
	Bankroll,
	Bet,
	DrawResultView,
	DrawSyncStatus,
	EvidenceSummary,
	FixtureEvidence,
	FixtureResearch,
	GoalsFixture,
	PoolMatch,
	PoolPeriod,
	PoolPeriodDetail,
	Slip,
	TodayFixture,
	ValidationProgress,
} from "../api/types";
import { COLD_SHARE_MAX, POOL_RETURN_RATE } from "../components/pool-slots";
import { beijingBusinessDate } from "../lib/ui";
import { filterSettledHistoryBets, summarizeBets } from "./bets-summary";

type StatusResponse = components["schemas"]["StatusResponse"];

/** 深层只读视图（as const 字面量对 schema 可变数组字段的桥）；只用于 satisfies 锚点。 */
type DeepReadonly<T> = {
	readonly [K in keyof T]: T[K] extends (infer U)[]
		? readonly DeepReadonly<U>[]
		: T[K] extends object
			? DeepReadonly<T[K]>
			: T[K];
};

export const statusFixture = {
	app_name: "goalx-backend",
	app_version: "0.1.0",
	environment: "testing",
} as const satisfies DeepReadonly<StatusResponse>;

function hoursFromNow(hours: number): string {
	return new Date(Date.now() + hours * 3_600_000).toISOString();
}

function minutesAgoIso(minutes: number): string {
	return new Date(Date.now() - minutes * 60_000).toISOString();
}

function daysAgoIso(days: number): string {
	return new Date(Date.now() - days * 86_400_000).toISOString();
}

/**
 * 票 14 今日页 mock：时间相对 now 动态生成（原型 today-proto-data.ts 的场景思路），
 * 三场覆盖 可投+单固+偏差/样本少、可投+仅串关+过期报价、停售拒绝。
 * 票 wb-01：行内带 business_date；加一场"明天"场次（fixture 4，可投）驱动日期 Tab。
 * 票 39：books 分母三例——fixture 1 = 2（few_books+low_confidence 并打，验证合并
 * 显示位）、fixture 2 = 3（仅 low_confidence）、fixture 4 = 5（干净，不命中护栏）。
 */
export const todayFixture = [
	{
		fixture_id: 1,
		match_code: "周六001",
		competition: "英超",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: "周六001",
			business_date: beijingBusinessDate(Date.now()),
			is_single: true,
			sale_stop_utc: hoursFromNow(2.0),
			had_odds: { h: 1.92, d: 3.55, a: 3.7 },
		},
		home_team: "阿森纳",
		away_team: "切尔西",
		business_date: beijingBusinessDate(Date.now()),
		kickoff_utc: hoursFromNow(2.5),
		is_single: true,
		joined: true,
		jc_odds: { h: 1.92, d: 3.55, a: 3.7 },
		jc_updated_at: minutesAgoIso(8),
		books: 2,
		eu_prob: { h: 0.529, d: 0.248, a: 0.223 },
		ev: { h: 0.053, d: -0.12, a: -0.175 },
		flags: ["ev_deviation", "few_books", "low_confidence", "custom_flag"],
		had_quote: {
			as_of: minutesAgoIso(1),
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			jc_source_updated_at: minutesAgoIso(8),
			eu_books: 2,
		},
		stale_line: {
			as_of: minutesAgoIso(1),
			jc_last_move: minutesAgoIso(8),
			minutes_since_move: 8,
			drift: 0.081,
			drift_selection: "a",
			sharp_ref: "pinnacle",
		},
		lineup_confirmed: false,
		adverse_selection_trap: false,
		ev_interval: {
			selection: "h",
			market_code: "had",
			ev_point: 0.053,
			ev_lower: 0.012,
			ev_upper: 0.094,
			sigma_p: 0.014,
			eligible: true,
			adverse_selection_trap: false,
		},
	},
	{
		fixture_id: 2,
		match_code: "周六002",
		competition: "英超",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: "周六002",
			business_date: beijingBusinessDate(Date.now()),
			is_single: false,
			sale_stop_utc: hoursFromNow(1.0),
			had_odds: { h: 3.0, d: 3.4, a: 2.2 },
		},
		home_team: "利物浦",
		away_team: "曼城",
		business_date: beijingBusinessDate(Date.now()),
		kickoff_utc: hoursFromNow(1.5),
		is_single: false,
		joined: true,
		jc_odds: { h: 3.0, d: 3.4, a: 2.2 },
		jc_updated_at: minutesAgoIso(45),
		books: 3,
		eu_prob: { h: 0.32, d: 0.29, a: 0.39 },
		ev: { h: -0.01, d: -0.135, a: -0.171 },
		flags: ["low_confidence", "price_band_2_0_2_6"],
		had_quote: {
			as_of: minutesAgoIso(1),
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: false,
			jc_source_updated_at: minutesAgoIso(45),
			eu_books: 3,
		},
		lineup_confirmed: false,
		adverse_selection_trap: false,
	},
	{
		fixture_id: 3,
		match_code: "周六003",
		competition: "德乙",
		tier: "tier2",
		competition_liquidity_tier: "non_core",
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: "周六003",
			business_date: beijingBusinessDate(Date.now()),
			is_single: true,
			sale_stop_utc: minutesAgoIso(180),
			had_odds: { h: 2.1, d: 3.25, a: 3.15 },
		},
		home_team: "A 队",
		away_team: "B 队",
		business_date: beijingBusinessDate(Date.now()),
		kickoff_utc: minutesAgoIso(150), // 已完赛复盘行：复盘面 4 面全可命中（含 ou——真后端临场不投影 ou，未来场不得带该 flag）
		is_single: true,
		joined: true,
		jc_odds: { h: 2.1, d: 3.25, a: 3.15 },
		jc_updated_at: null,
		books: 0,
		eu_prob: null,
		ev: null,
		flags: ["price_band_2_0_2_6", "late_move_h:pos", "late_move24_h:pos", "ou_line_drift:pos"], // 主胜 2.1 段内 + 桶面复盘（含裁决③ ou 第 4 面，对齐真后端口径）
		had_quote: {
			as_of: minutesAgoIso(1),
			status: "rejected",
			reasons: ["sale_stopped"],
			sale_state: "stopped",
			single_eligible: true,
			jc_source_updated_at: null,
			eu_books: 0,
		},
		lineup_confirmed: false,
		adverse_selection_trap: false,
	},
	{
		fixture_id: 4,
		match_code: "周日004",
		competition: "西甲",
		tier: "tier2",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: "周日004",
			business_date: beijingBusinessDate(Date.now() + 86_400_000),
			is_single: true,
			sale_stop_utc: hoursFromNow(25.5),
			had_odds: { h: 2.4, d: 3.3, a: 2.8 },
		},
		home_team: "C 队",
		away_team: "D 队",
		business_date: beijingBusinessDate(Date.now() + 86_400_000),
		kickoff_utc: hoursFromNow(26),
		is_single: true,
		joined: true,
		jc_odds: { h: 2.4, d: 3.3, a: 2.8 },
		jc_updated_at: minutesAgoIso(20),
		books: 5,
		eu_prob: { h: 0.4, d: 0.27, a: 0.33 },
		ev: { h: -0.04, d: -0.109, a: -0.076 },
		flags: ["price_band_2_0_2_6"], // 主胜 2.4 段内（对齐真后端口径）
		had_quote: {
			as_of: minutesAgoIso(1),
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			jc_source_updated_at: minutesAgoIso(20),
			eu_books: 5,
		},
		lineup_confirmed: false,
		adverse_selection_trap: false,
	},
] as const satisfies readonly DeepReadonly<TodayFixture>[];

/** 票 07：六桶归因样例——与 todayFixture 单日三行同口径推导（映射见注）。 */
export const attributionFixture = {
	business_date: beijingBusinessDate(Date.now()),
	market_code: "had",
	as_of: minutesAgoIso(1),
	total: 3,
	buckets: [
		{ key: "not_on_sale", label: "未开售", count: 0, samples: [], reasons_seen: [] },
		{ key: "not_collected", label: "数据没采到", count: 0, samples: [], reasons_seen: [] },
		{ key: "eu_cut", label: "国际参考断供", count: 0, samples: [], reasons_seen: [] },
		{
			key: "evidence_unqualified",
			label: "有价但证据不合格",
			count: 0,
			samples: [],
			reasons_seen: [],
		},
		{
			key: "no_edge",
			label: "信息齐确实无优势",
			count: 1,
			samples: [
				{
					fixture_id: 2,
					match_code: "周六002",
					home_team: "利物浦",
					away_team: "曼城",
					kickoff_utc: hoursFromNow(1.5),
					reasons: [],
				},
			],
			reasons_seen: [],
		},
		{
			key: "missed_deadline",
			label: "有候选来不及执行",
			count: 0,
			samples: [],
			reasons_seen: [],
		},
	],
	window_closed: {
		key: "window_closed",
		label: "已停售/已开赛",
		count: 1,
		samples: [
			{
				fixture_id: 3,
				match_code: "周六003",
				home_team: "A 队",
				away_team: "B 队",
				kickoff_utc: minutesAgoIso(150),
				reasons: ["sale_stopped"],
			},
		],
		reasons_seen: ["sale_stopped"],
	},
	positive_candidates: {
		key: "positive_candidates",
		label: "信息齐且有正 EV 候选",
		count: 1,
		samples: [
			{
				fixture_id: 1,
				match_code: "周六001",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: hoursFromNow(2.5),
				reasons: [],
			},
		],
		reasons_seen: [],
	},
	board_coverage: [3, 3],
	corpus_reader: "ok",
	freshness_shadow: {
		n: 3,
		n_comparable: 3,
		rule_fresh: 2,
		observed_fresh: 3,
		rule_stale: 1,
		observed_stale: 0,
		divergent_rule_stale_observed_fresh: 1,
	},
	freshness_shadow_date: beijingBusinessDate(Date.now()),
	caliber: "六桶=报告措辞；桶判定与 quote_evidence 裁决原因一一对应。",
	empty_state_kind: "has_candidates",
	blocking_reasons: [],
	priced_fixture_count: 2,
	admitted_candidate_count: 1,
	best_ev_lower: 0.042,
	closest_threshold_gap: null,
} as const satisfies DeepReadonly<components["schemas"]["NoCandidateAttribution"]>;

export const kernelHealthFixture = {
	as_of: new Date().toISOString(),
	track: "canonical",
	markets: [
		{
			market: "had",
			sample_size: 42,
			ece: 0.021,
			rps_or_brier: 0.198,
			logloss: 0.94,
			calibration_bins: [],
			track_source: "canonical",
		},
		{
			market: "hhad",
			sample_size: 28,
			ece: 0.029,
			rps_or_brier: 0.212,
			logloss: 0.99,
			calibration_bins: [],
			track_source: "canonical",
		},
		{
			market: "ttg",
			sample_size: 16,
			ece: null,
			rps_or_brier: 0.114,
			logloss: 1.62,
			calibration_bins: [],
			track_source: "canonical",
		},
		{
			market: "crs",
			sample_size: 12,
			ece: null,
			rps_or_brier: 0.088,
			logloss: 2.31,
			calibration_bins: [],
			track_source: "canonical",
		},
		{
			market: "hafu",
			sample_size: 0,
			ece: null,
			rps_or_brier: null,
			logloss: null,
			calibration_bins: [],
			track_source: "canonical",
		},
	],
	interval_coverage: {
		empirical_coverage: null,
		nominal_coverage: 0.9,
		sample_size: 42,
		status: "accumulating",
	},
	clv_distribution: {
		sample_size: 36,
		mean_clv: 0.014,
		median_clv: 0.011,
		beat_rate: 0.611,
		buckets: [],
	},
	artifact_status: {
		artifact_version: "cal-2026-12-31",
		diagnostic_only: false,
		expires_at: hoursFromNow(24 * 14),
		remaining_hours: 24 * 14,
		status: "active",
	},
} as const satisfies DeepReadonly<components["schemas"]["PricingKernelHealthView"]>;

/**
 * 票 38 poolList 口径样例：比赛级 bettingSingle=0（is_single=false）但
 * poolList HAD 池 single=1 → 修正后 had_quote.single_eligible=true。
 * 复刻主库误记场次（2026-09-17 周四006 皇家社会 vs 伯恩茅斯）的修正后
 * 形状——徽章不应显示"仅串关"、组合引擎应纳入单关推荐。默认 handler 不
 * 返回它（不扰动既有计数断言），消费方用 server.use 覆盖注入。
 */
export const poolListTodayFixture = {
	fixture_id: 6,
	match_code: "周四006",
	competition: "西甲",
	tier: "tier1",
	competition_liquidity_tier: "tier1",
	trajectory_selection: "h",
	trajectory_market: "had",
	sporttery_listing: {
		match_code: "周四006",
		business_date: beijingBusinessDate(Date.now()),
		is_single: true,
		sale_stop_utc: hoursFromNow(2.0),
		had_odds: { h: 2.25, d: 3.25, a: 2.9 },
	},
	home_team: "皇家社会",
	away_team: "伯恩茅斯",
	business_date: beijingBusinessDate(Date.now()),
	kickoff_utc: hoursFromNow(3.5),
	is_single: false, // 比赛级关单关（bettingSingle=0）
	joined: true,
	jc_odds: { h: 2.05, d: 3.4, a: 3.6 },
	jc_updated_at: minutesAgoIso(12),
	books: 6,
	eu_prob: { h: 0.51, d: 0.25, a: 0.24 },
	ev: { h: 0.046, d: -0.15, a: -0.136 },
	flags: [],
	had_quote: {
		as_of: minutesAgoIso(1),
		status: "valid",
		reasons: [],
		sale_state: "on_sale",
		single_eligible: true, // poolList 池级单固（票 38 修正口径）
		jc_source_updated_at: minutesAgoIso(12),
		eu_books: 6,
	},
	lineup_confirmed: false,
	adverse_selection_trap: false,
} as const satisfies DeepReadonly<TodayFixture>;

export const betsFixture = [
	{
		id: 1,
		slip_id: null,
		mode: "paper",
		market_kind: "fixed",
		purchased: false,
		decision_stage: "draft",
		stake: 100,
		actual_stake: null,
		strategy_version: "manual-v1",
		placed_at: null,
		locked_at: null,
		created_at: "2026-09-12T10:00:00+00:00",
		status: "open",
		payout: null,
		profit: null,
		settled_at: null,
		price_source: "system_paper",
		legs: [
			{
				fixture_id: 1,
				market_code: "had",
				selection_code: "h",
				locked_odds: 6.5,
				actual_odds: null,
				goal_line: null,
				snapshot_id: 101,
			},
		],
		review: { locked_pre_kickoff: null, closing_present: false, forward: "excluded_unlocked" },
	},
	{
		id: 2,
		slip_id: 1,
		mode: "paper",
		market_kind: "fixed",
		purchased: true,
		decision_stage: "locked_paper",
		stake: 2,
		actual_stake: null,
		strategy_version: null,
		placed_at: "2026-09-12T19:00:00+00:00",
		locked_at: "2026-09-12T19:00:00+00:00",
		created_at: "2026-09-12T10:00:00+00:00",
		status: "won",
		payout: 28.6,
		profit: 26.6,
		settled_at: "2026-09-13T12:00:00+00:00",
		price_source: "system_paper",
		legs: [
			{
				fixture_id: 1,
				market_code: "had",
				selection_code: "h",
				locked_odds: 6.5,
				actual_odds: null,
				goal_line: null,
				snapshot_id: 102,
			},
			{
				fixture_id: 2,
				market_code: "had",
				selection_code: "a",
				locked_odds: 2.2,
				actual_odds: null,
				goal_line: null,
				snapshot_id: 103,
			},
		],
		review: { locked_pre_kickoff: true, closing_present: false, forward: "missing_closing" },
	},
	{
		id: 3,
		slip_id: null,
		mode: "live",
		market_kind: "fixed",
		purchased: false,
		decision_stage: "draft",
		stake: 50,
		actual_stake: null,
		strategy_version: null,
		placed_at: null,
		locked_at: null,
		created_at: "2026-09-12T11:00:00+00:00",
		// 票 10：未动真金建议=还挂着的 open 行（原 partial+settled_at null 是
		// 半途态怪行——结算后未回录建议不再是待办，不进建议段）
		status: "open",
		payout: null,
		profit: null,
		settled_at: null,
		price_source: "live_backfill",
		legs: [
			{
				fixture_id: 2,
				market_code: "hhad",
				selection_code: "a",
				locked_odds: 1.9,
				actual_odds: null,
				goal_line: -0.5,
				snapshot_id: null,
			},
		],
		review: { locked_pre_kickoff: null, closing_present: null, forward: "excluded_unlocked" },
	},
	{
		id: 4,
		slip_id: 2,
		mode: "live",
		market_kind: "fixed",
		purchased: true,
		decision_stage: "purchased_live",
		stake: 10,
		actual_stake: 12,
		strategy_version: null,
		placed_at: "2026-09-12T18:00:00+00:00",
		locked_at: "2026-09-12T18:00:00+00:00",
		created_at: "2026-09-12T11:30:00+00:00",
		status: "won",
		payout: 22.8,
		profit: 10.8,
		settled_at: "2026-09-13T12:00:00+00:00",
		price_source: "live_backfill",
		legs: [
			{
				fixture_id: 1,
				market_code: "had",
				selection_code: "h",
				locked_odds: 2,
				actual_odds: 1.9,
				goal_line: null,
				snapshot_id: null,
			},
		],
		review: { locked_pre_kickoff: true, closing_present: false, forward: "live_separate" },
	},
] as const satisfies readonly DeepReadonly<Bet>[];

/** auto-paper 票 04：纸面账户面（合成账=本票后端测试同款口径，票 13 归集计税后）。 */
export const paperAccountFixture = {
	initial_bankroll: 1000,
	strategies: [
		{
			strategy: "auto-v1",
			bets_n: 2,
			settled_n: 2,
			open_n: 0,
			stake_settled: 4,
			profit_settled: 0,
			realized_roi: 0,
			realized_roi_per_match: 0, // 两场 ROI +100%/−100% 跨场平均
			mean_decision_ev: 0.05,
			ev_realization_gap: -0.05,
			curve: [
				{ date: "2026-11-09", value: 1002 },
				{ date: "2026-11-10", value: 1000 },
			],
			max_drawdown: 2,
		},
		{
			strategy: "manual",
			bets_n: 2,
			settled_n: 1,
			open_n: 1,
			stake_settled: 10,
			profit_settled: 14990,
			realized_roi: 1499,
			realized_roi_per_match: 1499, // 单场单注，按场=等注
			mean_decision_ev: null,
			ev_realization_gap: null,
			curve: [{ date: "2026-11-09", value: 15990 }],
			max_drawdown: 0,
		},
	],
	total_bets_n: 4,
	total_profit_settled: 14990,
	bankroll_now: 15990,
	sample_sufficient: false,
	independent_exposures_n: 3, // 已结算非 void 注的去重场数（open 注不算）
	floating_stake_fixed: 5,
	floating_stake_pool: 4,
	per_market: [{ market: "ttg", bets_n: 3, profit: 14992 }],
	tax_total: 3001.2, // ¥6+¥15000 同期同游戏归集 15006 → 全额 20%
	profit_after_tax: 11990.8,
	daily_equity: [
		{
			date: "2026-11-09",
			pre_tax_pnl: 14992,
			tax_deducted: 3001.2,
			after_tax_pnl: 11990.8,
			pre_tax_equity: 15992,
			after_tax_equity: 12990.8,
		},
		{
			date: "2026-11-10",
			pre_tax_pnl: -2,
			tax_deducted: 0,
			after_tax_pnl: -2,
			pre_tax_equity: 15990,
			after_tax_equity: 12988.8,
		},
	],
};

/**
 * 票 20：事件时间相对 now 动态生成（今日页同思路）——余额迷你曲线的"近 30 天"
 * 窗口过滤不因测试日期推移而漂移；金额与余额断言不受影响。
 */
export const bankrollFixture = {
	balance: 5004.2,
	trading_net_pnl: 4.2,
	trading_max_drawdown: 0,
	trading_current_drawdown: 0,
	trading_curve: [{ date: beijingBusinessDate(Date.now() - 2 * 86_400_000), value: 4.2 }],
	attribution: {
		theoretical_ev: 1.5,
		slippage_delta: -0.4,
		clv_delta: 0.6,
		tax_total: 0,
		residual: 2.5,
		realized_net_pnl: 4.2,
		settled_n: 1,
		receipts_n: 1,
		clv_bets_n: 1,
	},
	events: [
		{
			id: 2,
			occurred_at: daysAgoIso(2),
			kind: "bet_payout",
			amount_cny: 4.2,
			balance_after: 5004.2,
			bet_id: 7,
			note: "settlement",
		},
		{
			id: 1,
			occurred_at: daysAgoIso(14),
			kind: "deposit",
			amount_cny: 5000,
			balance_after: 5000,
			bet_id: null,
			note: "初始资金",
		},
	],
} as const satisfies DeepReadonly<Bankroll>;

export const handlers = [
	http.get("*/api/v1/status", () => HttpResponse.json(statusFixture)),
	// 票 wb-01：days>1 返回多日窗口（含"明天"的 fixture 4）；无 days = 单日（3 场），
	// 与真实 API 同口径——单日消费方（总览/投注/历史）不看到跨日数据
	http.get("*/api/v1/fixtures/today", ({ request }) => {
		const days = Number(new URL(request.url).searchParams.get("days") ?? 1);
		const today = beijingBusinessDate(Date.now());
		const rows = days > 1 ? todayFixture : todayFixture.filter((row) => row.business_date === today);
		return HttpResponse.json(rows);
	}),
	// 票 07：六桶归因 mock——与 todayFixture 单日行同口径推导
	// （1=valid 正 EV 候选面；2=valid 无正 EV→无优势；3=停售→脚注面）
	http.get("*/api/v1/fixtures/today/attribution", () => HttpResponse.json(attributionFixture)),
	http.get("*/api/v1/validation/kernel-health", () => HttpResponse.json(kernelHealthFixture)),
	// 票 wb-06：建议仓位端点 mock——与后端 betting/staking.py 同规则的最小镜像
	// （EV≤0→¥0；paper flat 2% 截断 1–5% 下限 ¥2；live ¼Kelly 截断 1–cap%；
	//   特殊场景用 server.use 覆盖）。bankroll 恒用请求值（mock 无账本）。
	http.post("*/api/v1/stake-advice", async ({ request }) => {
		const body = (await request.json()) as {
			mode?: string;
			bankroll?: number;
			ev?: number;
			odds?: number;
			cap_fraction?: number;
		};
		const mode = body.mode === "live" ? "live" : "paper";
		const bankroll = typeof body.bankroll === "number" ? body.bankroll : 0;
		const ev = typeof body.ev === "number" ? body.ev : 0;
		const odds = typeof body.odds === "number" ? body.odds : 2;
		const cap = typeof body.cap_fraction === "number" ? body.cap_fraction : 0.05;
		if (ev <= 0) {
			return HttpResponse.json({
				stake: 0,
				tier: "ev_non_positive",
				fraction: null,
				full_kelly_fraction: null,
				capped: false,
				reason: `EV ${(ev * 100).toFixed(1)}% ≤ 0——建议不投（¥0）。EV 是诊断量非机会信号：无正期望时不给注额，防止“看系统有推荐再自己加码”。`,
			});
		}
		if (mode === "paper") {
			const stake =
				bankroll <= 0
					? 2
					: Math.round(Math.max(Math.min(Math.max(bankroll * 0.02, bankroll * 0.01), bankroll * 0.05), 2) * 100) / 100;
			return HttpResponse.json({
				stake,
				tier: "flat",
				fraction: bankroll > 0 ? Math.round((stake / bankroll) * 10000) / 10000 : null,
				full_kelly_fraction: null,
				capped: false,
				reason:
					bankroll <= 0
						? "纸面期一律 flat（红线）：资金池未入金——暂按竞彩最低注 ¥2 建议，入金后按 bankroll 1–5% 校准"
						: `纸面期一律 flat（红线）：bankroll × 2.0% 截断到 1–5% 区间 → ¥${stake.toFixed(2)}——比例策略（Kelly）在前瞻 skill 过线前不启用，保证验证指标无偏`,
			});
		}
		if (bankroll <= 0) {
			return HttpResponse.json({
				stake: 0,
				tier: "unfunded",
				fraction: null,
				full_kelly_fraction: null,
				capped: false,
				reason:
					"真金建议 = ¼ fractional Kelly（f* = EV/(odds−1) 取 1/4，单注 1–5% 截断），但资金池未入金——暂无注额建议（入金后按比例校准）",
			});
		}
		const full = ev / (odds - 1);
		const quarter = full * 0.25;
		const fraction = Math.min(Math.max(quarter, 0.01), cap);
		const stake = Math.round(Math.max(bankroll * fraction, 2) * 100) / 100;
		return HttpResponse.json({
			stake,
			tier: "quarter_kelly",
			fraction: Math.round((stake / bankroll) * 10000) / 10000,
			full_kelly_fraction: Math.round(full * 10000) / 10000,
			capped: quarter > cap,
			reason: `真金 ¼ fractional Kelly：f* = EV/(odds−1) = ${(full * 100).toFixed(1)}%，取 1/4 = ${(quarter * 100).toFixed(1)}%${
				quarter > cap ? `，已按单注上限 ${(cap * 100).toFixed(0)}% 截断` : ""
			} → ¥${stake.toFixed(2)}；单注硬区间 1%–${(cap * 100).toFixed(0)}%（竞彩最低 ¥2）`,
		});
	}),
	// iterate 票 10：缺省面=列表（服务端有界 100，fixture 短无需截）；honors
	// mode/only_open 查询参——only_open 面=待办/结算判定集合不有界
	http.get("*/api/v1/bets", ({ request }) => {
		const params = new URL(request.url).searchParams;
		let rows = [...betsFixture];
		const mode = params.get("mode");
		if (mode === "paper" || mode === "live") {
			rows = rows.filter((bet) => bet.mode === mode);
		}
		if (params.get("only_open") === "true") {
			rows = rows.filter((bet) => bet.status === "open");
		}
		return HttpResponse.json(rows);
	}),
	http.get("*/api/v1/bets/summary", ({ request }) => {
		const sp = new URL(request.url).searchParams;
		const compMap = new Map(todayFixture.map((f) => [f.fixture_id, f.competition]));
		return HttpResponse.json(
			summarizeBets(
				betsFixture,
				{
					mode: (sp.get("mode") as "paper" | "live" | null) ?? undefined,
					start_date: sp.get("start_date") ?? undefined,
					end_date: sp.get("end_date") ?? undefined,
					competition: sp.get("competition") ?? undefined,
					market_code: sp.get("market_code") ?? undefined,
					strategy_version: sp.get("strategy_version") ?? undefined,
					slip_form: (sp.get("slip_form") as "all" | "single" | "parlay" | null) ?? undefined,
					status: (sp.get("status") as "all" | "won" | "lost" | "void" | null) ?? undefined,
				},
				compMap,
			),
		);
	}),
	http.get("*/api/v1/bets/history", ({ request }) => {
		const sp = new URL(request.url).searchParams;
		const compMap = new Map(todayFixture.map((f) => [f.fixture_id, f.competition]));
		const filtered = filterSettledHistoryBets(
			betsFixture,
			{
				mode: (sp.get("mode") as "paper" | "live" | null) ?? undefined,
				start_date: sp.get("start_date") ?? undefined,
				end_date: sp.get("end_date") ?? undefined,
				competition: sp.get("competition") ?? undefined,
				market_code: sp.get("market_code") ?? undefined,
				strategy_version: sp.get("strategy_version") ?? undefined,
				slip_form: (sp.get("slip_form") as "all" | "single" | "parlay" | null) ?? undefined,
				status: (sp.get("status") as "all" | "won" | "lost" | "void" | null) ?? undefined,
			},
			compMap,
		);
		const limit = Number(sp.get("limit") ?? 50);
		const offset = Number(sp.get("offset") ?? 0);
		return HttpResponse.json({
			total: filtered.length,
			offset,
			limit,
			items: filtered.slice(offset, offset + limit),
		});
	}),
	http.post("*/api/v1/bets/:betId/cancel", async ({ params, request }) => {
		const betId = Number(params["betId"]);
		const body = (await request.json().catch(() => ({}))) as { reason?: string | null };
		const found = betsFixture.find((b) => b.id === betId);
		if (!found) return HttpResponse.json({ detail: `bet ${betId} 不存在` }, { status: 404 });
		if (found.purchased || found.status !== "open") {
			return HttpResponse.json({ detail: `注单 #${betId} 已锁定或已结算，禁止作废` }, { status: 409 });
		}
		return HttpResponse.json({
			...found,
			status: "cancelled",
			cancelled_at: new Date().toISOString(),
			cancel_reason: body.reason ?? null,
		});
	}),
	http.get("*/api/v1/draw-results/pending", () => HttpResponse.json([])),
	http.post("*/api/v1/bankroll/withdrawals", async ({ request }) => {
		const body = (await request.json()) as { amount_cny?: number; note?: string | null };
		const amount = typeof body.amount_cny === "number" ? body.amount_cny : 0;
		if (!(amount > 0)) {
			return HttpResponse.json({ detail: "出金金额必须大于 0" }, { status: 400 });
		}
		if (amount > bankrollFixture.balance) {
			return HttpResponse.json(
				{ detail: `出金金额 ¥${amount.toFixed(2)} 超出当前可用真金余额 ¥${bankrollFixture.balance.toFixed(2)}` },
				{ status: 422 },
			);
		}
		const balanceAfter = Number((bankrollFixture.balance - amount).toFixed(2));
		return HttpResponse.json(
			{
				event: {
					id: 100,
					occurred_at: new Date().toISOString(),
					kind: "withdraw",
					amount_cny: -amount,
					balance_after: balanceAfter,
					bet_id: null,
					note: body.note ?? null,
				},
				balance: balanceAfter,
			},
			{ status: 201 },
		);
	}),
	http.post("*/api/v1/costs", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["CostEntryCreatePayload"];
		return HttpResponse.json(
			{
				id: 901,
				occurred_at: body.occurred_at ?? new Date().toISOString(),
				category: body.category,
				units: body.units ?? 0,
				amount_cny: body.amount_cny ?? 0,
				note: body.note ?? null,
			},
			{ status: 201 },
		);
	}),
	http.post("*/api/v1/bet-slips", () =>
		HttpResponse.json(
			{
				id: 1,
				mode: "paper",
				placed_at: "2026-09-12T19:00:00+00:00",
				note: null,
				created_at: "2026-09-12T19:00:00+00:00",
				bet_count: 1,
				stake_total: 100,
				profit_total: 0,
			},
			{ status: 201 },
		),
	),
	http.post("*/api/v1/settlements/run", () =>
		HttpResponse.json({ settled: 1, still_open: 0, won: 1, lost: 0, void: 0 }),
	),
	http.post("*/api/v1/draw-results", () => HttpResponse.json({ imported: 1 }, { status: 201 })),
	http.get("*/api/v1/bankroll", () => HttpResponse.json(bankrollFixture)),
	http.get("*/api/v1/paper-account", () => HttpResponse.json(paperAccountFixture)),
	// 票 20：入金端点 mock（无状态：按当前 fixture 余额 + 载荷金额回 201；
	// 需要"提交后刷新"闭环的测试在用例内用 server.use 覆盖为有状态版本）
	http.post("*/api/v1/bankroll/deposits", async ({ request }) => {
		const body = (await request.json()) as { amount_cny?: number; note?: string | null };
		const amount = typeof body.amount_cny === "number" ? body.amount_cny : 0;
		if (!(amount > 0)) {
			return HttpResponse.json({ detail: "入金金额必须大于 0" }, { status: 400 });
		}
		const balanceAfter = bankrollFixture.balance + amount;
		return HttpResponse.json(
			{
				event: {
					id: 99,
					occurred_at: new Date().toISOString(),
					kind: "deposit",
					amount_cny: amount,
					balance_after: balanceAfter,
					bet_id: null,
					note: body.note ?? null,
				},
				balance: balanceAfter,
			},
			{ status: 201 },
		);
	}),
];

export const slipsFixture = [
	{
		id: 1,
		mode: "paper",
		placed_at: "2026-09-12T19:00:00+00:00",
		note: null,
		created_at: "2026-09-12T19:00:00+00:00",
		bet_count: 1,
		stake_total: 100,
		profit_total: 0,
		combination_count: 0,
		pool_stake_total: 0,
		quarantined_combinations: 0,
	},
	// 池票行（票 07 回读样本）：bet_count/stake_total 恒 0，组合口径才有事实
	{
		id: 2,
		mode: "paper",
		placed_at: null,
		note: null,
		created_at: "2026-09-18T07:00:00+00:00",
		bet_count: 0,
		stake_total: 0,
		profit_total: 0,
		combination_count: 10,
		pool_stake_total: 20,
		quarantined_combinations: 0,
	},
	// 全隔离池票（correctness F1 回归）：活口径组合 0 但隔离行在——仍按池票呈现
	{
		id: 3,
		mode: "paper",
		placed_at: null,
		note: null,
		created_at: "2026-09-19T07:00:00+00:00",
		bet_count: 0,
		stake_total: 0,
		profit_total: 0,
		combination_count: 0,
		pool_stake_total: 0,
		quarantined_combinations: 1,
	},
] as const satisfies readonly DeepReadonly<Slip>[];

export const drawResultsFixture = [
	{
		fixture_id: 1,
		home_goals: 3,
		away_goals: 1,
		half_home_goals: null,
		half_away_goals: null,
		void: false,
		void_reason: null,
		source: "manual",
		published_at: null,
	},
] as const satisfies readonly DeepReadonly<DrawResultView>[];

/** 票 42：赛果同步状态 mock——上次同步带待人工清单（not_finished/stored_differs）。 */
export const drawSyncFixture = {
	last_run: {
		source: "sporttery.cn",
		observed_at: "2026-09-18T05:30:00+00:00",
		business_dates: ["2026-09-16"],
		pages: 1,
		fetched: 16,
		imported: 12,
		unchanged: 3,
		unmatched: 0,
		pending_manual: [
			{ business_date: "2026-09-16", code: "周三014", reason: "not_finished" },
			{ business_date: "2026-09-16", code: "周三009", reason: "stored_differs" },
		],
	},
	pending_results: 2,
} as const satisfies DeepReadonly<DrawSyncStatus>;

/**
 * 票 wb-02 研究页 mock：fixture 1 的逐书赔率（两家全三向 + 一家缺一向）、
 * 去水共识、模型概率/EV；pinnacle 主胜 1.60（隐含 62.5%）相对共识 53% 偏高
 * ≥5pp → 琥珀高亮的可断言场景。时间相对 now。
 * 票 39：完整三向 book 实为 3 家（avg/bet365/pinnacle，late_missing 缺 d）→
 * 共识分母 3 <4，low_confidence 为 true（研究页低置信标注的可断言场景）。
 */
export const researchFixture = {
	fixture_id: 1,
	match_code: "周六001",
	business_date: beijingBusinessDate(Date.now()),
	competition: "英超",
	tier: "tier1",
	competition_liquidity_tier: "tier1",
	home_team: "阿森纳",
	away_team: "切尔西",
	kickoff_utc: hoursFromNow(2.5),
	is_single: true,
	joined: true,
	jc_odds: { h: 1.92, d: 3.55, a: 3.7 },
	jc_updated_at: minutesAgoIso(8),
	books: [
		{
			book: "odds_api:avg",
			tier_group: "other",
			odds: { h: 1.9, d: 3.6, a: 3.8 },
			captured_at: minutesAgoIso(4),
		},
		{
			book: "odds_api:bet365",
			tier_group: "mainstream",
			odds: { h: 1.88, d: 3.7, a: 3.9 },
			captured_at: minutesAgoIso(4),
		},
		{
			book: "odds_api:pinnacle",
			tier_group: "sharp",
			odds: { h: 1.6, d: 4.4, a: 5.4 },
			captured_at: minutesAgoIso(4),
		},
		{
			book: "odds_api:late_missing",
			tier_group: "other",
			odds: { h: 1.95, d: null, a: 3.75 },
			captured_at: minutesAgoIso(4),
		},
	],
	consensus: { books: 3, low_confidence: true, probability: { h: 0.53, d: 0.25, a: 0.22 } },
	model: {
		model_version: "dc-demo",
		issued_at: minutesAgoIso(30),
		probability: { h: 0.58, d: 0.24, a: 0.18 },
		ev: { h: 0.1136, d: -0.146, a: -0.334 },
	},
	had_quote: {
		as_of: minutesAgoIso(1),
		status: "valid",
		reasons: [],
		sale_state: "on_sale",
		single_eligible: true,
		jc_source_updated_at: minutesAgoIso(8),
		// 票 08 五时钟（观测 2 分钟前/价格 8 分钟未变/销售 5 分钟确认/
		// 欧赔 4 分钟观测/两源同刻）
		jc_age_seconds: 8 * 60,
		jc_observed_at: minutesAgoIso(2),
		jc_observed_age_seconds: 2 * 60,
		sale_observed_at: minutesAgoIso(5),
		sale_age_seconds: 5 * 60,
		eu_age_seconds: 4 * 60,
		pair_gap_seconds: 0,
		eu_books: 3,
	},
	half_npxg_card: {
		lineup_status: "pending_75m",
		home_h1_npxg: null,
		home_h2_npxg: null,
		away_h1_npxg: null,
		away_h2_npxg: null,
		home_red_minutes: 0,
		away_red_minutes: 0,
		injuries: [],
		weather_summary: null,
	},
	polymarket_shadow: [],
} as const satisfies DeepReadonly<FixtureResearch>;

/**
 * 票 wb-05 进球玩法页 mock：与后端 demo 种子同思路——fixture 2 带模型
 * （λ 1.4/1.3 矩阵口径，ttg s2 价 4.50 → 模型 EV≈+10.3% 驱动组合非空），
 * fixture 1 无模型（概率/EV 空缺的诚实多数态），fixture 3 停售（禁用路径）。
 * ttg/crs 概率由 λ 的独立 Poisson 乘积推导（与矩阵同口径的 mock 近似）。
 */
const GOALS_TTG_PROBS = [0.0672, 0.1815, 0.245, 0.2205, 0.1488, 0.0804, 0.0362, 0.0206];
const GOALS_TTG_ODDS = [11.0, 4.1, 4.5, 3.4, 5.0, 9.0, 20.0, 35.0];
const CRS_CODES: string[] = [
	"0:0",
	"0:1",
	"0:2",
	"0:3",
	"0:4",
	"0:5",
	"1:0",
	"1:1",
	"1:2",
	"1:3",
	"1:4",
	"1:5",
	"2:0",
	"2:1",
	"2:2",
	"2:3",
	"2:4",
	"2:5",
	"3:0",
	"3:1",
	"3:2",
	"3:3",
	"4:0",
	"4:1",
	"4:2",
	"5:0",
	"5:1",
	"5:2",
	"h_other",
	"d_other",
	"a_other",
];

function pois(k: number, lam: number): number {
	let f = 1;
	for (let i = 2; i <= k; i += 1) f *= i;
	return (Math.exp(-lam) * lam ** k) / f;
}

function crsProb(code: string): number {
	if (code === "h_other" || code === "d_other" || code === "a_other") return 0.006;
	const [h, a] = code.split(":").map(Number) as [number, number];
	return pois(h, 1.4) * pois(a, 1.3);
}

function round4(value: number): number {
	return Math.round(value * 10000) / 10000;
}

function goalsPLower(prob: number): number {
	const se = Math.sqrt((prob * (1 - prob)) / 420);
	return round4(Math.max(0, prob - 0.85 * se));
}

function goalsTtgBlock(model: boolean, odds: number[], sale: "on_sale" | "stopped", single: boolean | null) {
	return {
		selections: GOALS_TTG_PROBS.map((probability, i) => {
			const pLower = model ? goalsPLower(probability) : null;
			return {
				code: String(i),
				odds: odds[i] ?? null,
				probability: model ? round4(probability) : null,
				ev: model && odds[i] ? round4(probability * odds[i] - 1) : null,
				p_lower: pLower,
				ev_lower: pLower !== null && odds[i] ? round4(pLower * odds[i] - 1) : null,
			};
		}),
		single_eligible: single,
		sale_state: sale,
		updated_at: minutesAgoIso(8),
	};
}

function goalsCrsBlock(model: boolean, sale: "on_sale" | "stopped", single: boolean | null) {
	return {
		selections: CRS_CODES.map((code) => {
			const rawP = crsProb(code);
			const odds = code.endsWith("_other") ? 90 : Math.round((0.75 / rawP) * 100) / 100;
			const probability = model ? round4(rawP) : null;
			const pLower = model ? goalsPLower(rawP) : null;
			return {
				code,
				odds,
				probability,
				ev: model ? round4(rawP * odds - 1) : null,
				p_lower: pLower,
				ev_lower: pLower !== null ? round4(pLower * odds - 1) : null,
			};
		}),
		single_eligible: single,
		sale_state: sale,
		updated_at: minutesAgoIso(8),
	};
}

export const goalsMarketFixture = [
	{
		fixture_id: 1,
		match_code: "周六001",
		business_date: beijingBusinessDate(Date.now()),
		competition: "英超",
		tier: "tier1",
		home_team: "阿森纳",
		away_team: "切尔西",
		kickoff_utc: hoursFromNow(2.5),
		ttg: goalsTtgBlock(false, [10.5, 3.9, 3.05, 3.5, 5.2, 9.8, 17.5, 34.0], "on_sale", true),
		crs: goalsCrsBlock(false, "on_sale", true),
		model_version: null,
		issued_at: null,
	},
	{
		fixture_id: 2,
		match_code: "周六002",
		business_date: beijingBusinessDate(Date.now()),
		competition: "英超",
		tier: "tier1",
		home_team: "利物浦",
		away_team: "曼城",
		kickoff_utc: hoursFromNow(3),
		ttg: goalsTtgBlock(true, GOALS_TTG_ODDS, "on_sale", true),
		crs: goalsCrsBlock(true, "on_sale", true),
		model_version: "dc-demo",
		issued_at: minutesAgoIso(30),
	},
	{
		fixture_id: 3,
		match_code: "周六003",
		business_date: beijingBusinessDate(Date.now()),
		competition: "德乙",
		tier: "tier2",
		home_team: "A 队",
		away_team: "B 队",
		kickoff_utc: hoursFromNow(5),
		ttg: goalsTtgBlock(false, [10.0, 3.7, 3.0, 3.5, 5.3, 10.0, 18.0, 33.0], "stopped", null),
		crs: goalsCrsBlock(false, "stopped", null),
		model_version: null,
		issued_at: null,
	},
] as const satisfies readonly DeepReadonly<GoalsFixture>[];

export const backtestRunsFixture = [
	{
		id: 7,
		label: "m2-smoke",
		status: "done",
		created_at: "2026-09-13T10:00:00+00:00",
		finished_at: "2026-09-13T10:05:00+00:00",
		summary: {
			predictions: 4200,
			bets: 96,
			staked: 4500,
			profit: -120,
			roi: -0.027,
			roi_stake_weighted: -0.027,
			skipped: {},
		},
		overall_metrics: {
			n: 4200,
			rps_model: 0.2031,
			rps_market: 0.2029,
			skill_rps: 0.001,
			dm_p: 0.42,
			brier_model: 0.58,
			brier_market: 0.578,
		},
	},
] as const satisfies readonly DeepReadonly<BacktestRun>[];

export const validationProgressFixture = {
	conditions: [
		{
			key: "clv_beat",
			label: "纸面 CLV beat ≥60% 且 ≥200 唯一注",
			achieved: false,
			current: "beat=58.0% @ 11 唯一注",
			target: "≥60% @ ≥200 唯一注",
		},
		{
			key: "market_skill",
			label: "前瞻对市场 skill ≥ 0 (RPS, ≥30 场)",
			achieved: false,
			current: "dc-demo: n=5 skill=+0.0120(样本不足)",
			target: "≥ 0",
		},
		{
			key: "review_errors",
			label: "复核无系统性错误",
			achieved: false,
			current: "无复核记录(未评估)",
			target: "无系统性错误",
		},
		{
			key: "full_season",
			label: "整赛季纸面样本覆盖",
			achieved: false,
			current: "11 唯一注 / 2026-09-01~2026-09-12(覆盖未验收)",
			target: "一个完整销售赛季的窗口覆盖",
		},
	],
	paper: { bets: 12, unique_bets: 11, legs: 14, fixtures: 10, staked: 600, profit: -12 },
	live: { bets: 0, unique_bets: 0, legs: 0, fixtures: 0, staked: 0, profit: 0 },
	unpurchased_open: 2,
	yield_curve: Array.from({ length: 12 }, (_, i) => ({
		index: i + 1,
		cumulative_yield: -0.02 + 0.004 * i,
		rolling_yield: -0.03 + 0.005 * i,
	})),
	yield_curve_mode: "paper",
	clv: {
		singles: {
			paper: { n_bets: 9, beat_rate: 0.56, avg_clv: 0.01 },
			live: { n_bets: 0, beat_rate: null, avg_clv: null },
		},
		parlay2: {
			paper: { n_bets: 2, beat_rate: 0.5, avg_clv: 0.02 },
			live: { n_bets: 0, beat_rate: null, avg_clv: null },
		},
		independence_assumed: true,
		close_basis_note:
			"pinnacle 主锚 → betfair_ex 辅(back 价扣佣金, 默认 2%) → consensus fallback；legacy = 分层前共识口径行(历史不重算)；mixed = 串关跨基准",
		by_close_basis: {
			pinnacle: {
				legs: 6,
				bets: 5,
				groups: { single: { paper: { n_bets: 4, beat_rate: 0.75, avg_clv: 0.012 } } },
			},
			consensus: {
				legs: 2,
				bets: 1,
				groups: { single: { paper: { n_bets: 1, beat_rate: 0, avg_clv: -0.004 } } },
			},
			legacy: {
				legs: 6,
				bets: 5,
				groups: {
					single: { paper: { n_bets: 4, beat_rate: 0.5, avg_clv: 0.008 } },
					parlay2: { paper: { n_bets: 1, beat_rate: 0, avg_clv: -0.01 } },
				},
			},
			mixed: { legs: 0, bets: 1, note: "串关两腿基准不同，腿级见 clv_records.close_basis" },
		},
		denominator: {
			settled_bets: 12,
			legs: 14,
			no_close_bets: 1,
			unsupported_bets: 0,
			raw_bets: 12,
			reconciled_bets: 11,
			unique_bets: 11,
			deduped_duplicates: 0,
			fixtures: 10,
		},
		by_minutes_bucket_single: {},
		regression: { n: 9, slope: 3.2, r_squared: 0.4, note: "singles only" },
	},
	forward: {
		rule: "latest_forecast_before_kickoff_v1",
		track: "ml",
		coverage: { settled_fixtures: 8, no_forecast: 2, post_kickoff_only: 0, no_market_baseline: 1, scored: 5 },
		groups: {
			"dc-demo": {
				n: 5,
				rps_model: 0.198,
				rps_market: 0.201,
				skill_rps: 0.012,
				dm_stat: 0.4,
				dm_p: 0.69,
				dm_p_exploratory: true,
				brier_model: 0.58,
				brier_market: 0.581,
				logloss_model: 1.02,
				logloss_market: 1.03,
				ece_h: 0.03,
				ece_d: 0.02,
				ece_a: 0.04,
				insufficient_samples: true,
				n_fixtures: 5,
			},
		},
	},
	latest_run: backtestRunsFixture[0],
	independent_exposures_n: 11,
	active_stage: "live-paper",
	breakers: [
		{ key: "clv", label: "CLV 显著衰减 (50 注窗)", status: "monitoring", detail: "滚动窗样本累积中 (11/50 注)" },
		{ key: "drawdown", label: "账户最大回撤 (>10%)", status: "ok", detail: "账户自高点回撤 1.2% ≤ 10% 阈值" },
		{ key: "sentinel", label: "断点哨兵与锚点健康", status: "ok", detail: "尖锐锚周级对账正常 (1/1 轴)" },
	],
	strategies: [
		{
			version_id: 1,
			label: "auto-v2",
			estimator_version: "dc-v1",
			calibration_version: "isotonic-v1",
			params_version: "kelly-v1",
			state: "live-paper",
			created_at: "2026-09-01T10:00:00+00:00",
			last_transition_at: "2026-09-05T10:00:00+00:00",
			last_actor: "human:operator",
			last_reason: "初始纸面准入审签",
			bets_n: 12,
			settled_n: 11,
			profit_settled: -12,
			clv_n: 11,
			mean_clv: 0.0118,
		},
		{
			version_id: 2,
			label: "auto-v3-shadow",
			estimator_version: "dc-xgblend-v2",
			calibration_version: "isotonic-v1",
			params_version: "kelly-v2",
			state: "shadow",
			created_at: "2026-09-10T08:00:00+00:00",
			last_transition_at: "2026-09-10T08:00:00+00:00",
			last_actor: "trigger:shadow-retrain",
			last_reason: "注册",
			bets_n: 0,
			settled_n: 0,
			profit_settled: 0,
			clv_n: 0,
			mean_clv: null,
		},
	],
} as const satisfies DeepReadonly<ValidationProgress>;

handlers.push(
	// 票 wb-05：进球玩法读模型（与今日页同口径——单日默认、days>1 放行全窗）
	http.get("*/api/v1/markets/goals", () => HttpResponse.json(goalsMarketFixture)),
	// 票 wb-02：研究页读模型（fixture 1 有逐书/共识/模型；其他 id 404）
	http.get("*/api/v1/fixtures/:id/research", ({ params }) => {
		if (Number(params["id"]) !== 1) {
			return HttpResponse.json({ detail: "fixture not found" }, { status: 404 });
		}
		return HttpResponse.json(researchFixture);
	}),
	http.get("*/api/v1/bet-slips", () => HttpResponse.json(slipsFixture)),
	http.get("*/api/v1/draw-results", () => HttpResponse.json(drawResultsFixture)),
	http.get("*/api/v1/draw-sync/status", () => HttpResponse.json(drawSyncFixture)),
	http.post("*/api/v1/draw-sync/run", () => HttpResponse.json(drawSyncFixture)),
	http.post("*/api/v1/bets", () => HttpResponse.json(betsFixture[1], { status: 201 })),
	http.get("*/api/v1/backtest/runs", () => HttpResponse.json(backtestRunsFixture)),
	http.get("*/api/v1/validation/progress", () => HttpResponse.json(validationProgressFixture)),
	http.post("*/api/v1/validation/promote", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["StrategyPromoteRequest"];
		return HttpResponse.json(
			{
				version_id: body.version_id,
				label: "auto-v2",
				from_state: "candidate",
				to_state: body.to_state,
				actor: `human:${body.actor_name ?? "operator"}`,
				reason: body.reason,
			} satisfies components["schemas"]["StrategyPromoteResultView"],
			{ status: 201 },
		);
	}),
	http.get("*/api/v1/costs/summary", () =>
		HttpResponse.json({
			since: null,
			total_cny: 12.5,
			credits_used: 38,
			items: [
				{ category: "odds_api_credit", units: 38, amount_cny: 0, entries: 19 },
				{ category: "llm_api", units: 25, amount_cny: 12.5, entries: 3 },
			],
		}),
	),
	http.post("*/api/v1/draw-results/preview", () =>
		HttpResponse.json({
			results: [
				{
					fixture_id: 1,
					is_correction: true,
					previous: { fixture_id: 1, home_goals: 3, away_goals: 1, void: 0 },
					replacement: { fixture_id: 1, home_goals: 0, away_goals: 1, void: false },
				},
			],
			affected_bets: [
				{
					bet_id: 2,
					mode: "paper",
					purchased: true,
					status_current: "won",
					payout_current: 28.6,
					status_projected: "lost",
					payout_projected: 0,
					delta_payout: -28.6,
				},
			],
		}),
	),
);

// --- 票 43：彩池期次/分布（14场任9 页） ---
// 三向（code h/d/a 对应官方池码 3/1/0）：概率优先 model、退化 euro_devig；
// 份额/估计赔率/EV 链路同后端口径（odds = 0.65/share，ev = p×odds−1）。
type PoolSelectionArgs = {
	code: "h" | "d" | "a";
	label: string;
	prob: number;
	probSource: "model" | "euro_devig";
	share: number;
};

const poolSelection = ({ code, label, prob, probSource, share }: PoolSelectionArgs) => {
	const odds = Number((POOL_RETURN_RATE / share).toFixed(2));
	return {
		code,
		label,
		prob,
		prob_source: probSource,
		share,
		share_source: "measured",
		implied_odds: odds,
		ev: Number((prob * odds - 1).toFixed(4)),
	};
};

const poolMatchFixture = (seq: number, home: string, away: string, league: string) => {
	// 份额形态：主热偏置 + 平局低注；场 2/5 为冷门样本（客胜份额 18%<25% 且
	// p/s = 0.34/0.18 ≈ 1.89 压过基础向主胜 0.48/0.34 ≈ 1.41 → 搏冷标记落客胜，
	// 票 12 因子化判定——与后端 cold_candidates 同口径）
	const [shareH, shareD, shareA] = seq === 2 || seq === 5 ? [0.34, 0.24, 0.18] : [0.5, 0.28, 0.42];
	const [probH, probD, probA] = seq === 2 || seq === 5 ? [0.48, 0.22, 0.34] : [0.45, 0.27, 0.33];
	const source = seq % 3 === 2 ? "model" : "euro_devig";
	return {
		probability_identified: false,
		match_seq: seq,
		source_match_id: String(1331800 + seq),
		league,
		kickoff_utc: `2026-09-20T1${seq % 10}:00:00Z`,
		home_team: home,
		away_team: away,
		fixture_id: null,
		selections: [
			poolSelection({ code: "h", label: "胜", prob: probH, probSource: source, share: shareH }),
			poolSelection({ code: "d", label: "平", prob: probD, probSource: source, share: shareD }),
			poolSelection({ code: "a", label: "负", prob: probA, probSource: source, share: shareA }),
		],
	};
};

const poolTeams: Array<[string, string]> = [
	["阿森纳", "切尔西"],
	["利物浦", "曼城"],
	["拜仁", "多特"],
	["维拉", "热刺"],
	["纽卡斯尔", "西汉姆"],
	["巴萨", "塞维利亚"],
	["马竞技", "贝蒂斯"],
	["国米", "拉齐奥"],
	["尤文", "佛罗伦萨"],
	["AC米兰", "罗马"],
	["日尔曼", "里昂"],
	["摩纳哥", "马赛"],
	["本菲卡", "波尔图"],
	["阿贾克斯", "埃因霍温"],
];
const poolLeagues = [
	"英超",
	"英超",
	"德甲",
	"英超",
	"英超",
	"西甲",
	"西甲",
	"意甲",
	"意甲",
	"意甲",
	"法甲",
	"法甲",
	"葡超",
	"荷甲",
];

export const poolPeriodsFixture = [
	{
		period_no: "26999",
		sales_deadline: "2026-09-20T12:30:00Z",
		match_count: 14,
		first_kickoff: "2026-09-20T10:00:00Z",
		last_kickoff: "2026-09-21T02:45:00Z",
		shares_captured_at: "2026-09-18T06:30:00Z",
		state: null,
		status: "on_sale",
		pool_regime: "dormant",
		effective_return_ratio: null,
		bonus_yuan: null,
	},
	{
		period_no: "26998",
		sales_deadline: "2026-09-17T12:30:00Z",
		match_count: 14,
		first_kickoff: "2026-09-16T10:00:00Z",
		last_kickoff: "2026-09-17T02:45:00Z",
		shares_captured_at: "2026-09-16T06:30:00Z",
		state: null,
		status: "finished",
		pool_regime: "dormant",
		effective_return_ratio: null,
		bonus_yuan: null,
	},
] as const satisfies readonly DeepReadonly<PoolPeriod>[];

export const poolPeriodDetailFixture = {
	period_no: "26999",
	pool_period_id: 1,
	sales_deadline: "2026-09-20T12:30:00Z",
	matches: poolTeams.map(([home, away], i) => poolMatchFixture(i + 1, home, away, poolLeagues[i] ?? "英超")),
	state: null,
	shares_captured_at: "2026-09-18T06:30:00Z",
	caliber:
		"概率 = 模型（映射场次有赛前 Forecast 时）或期次页三向欧指去水；份额 = 实测人气（源B 停采前存量）或 JC 官方赔率去水隐含代理（share_source=diagnostic_proxy_share 标注，非实测；官方仅开奖后 published 数据）；估计派彩赔率 = 返奖率 65% ÷ 份额（抽水折算）；EV = 概率 × 估计赔率 − 1（缺份额不可算），份额为代理时 EV 门槛不放宽、读数自带投影不确定性，未建模 price impact 与分彩风险。",
	pool_regime: "dormant",
	effective_return_ratio: null,
	bonus_yuan: null,
	share_snapshot_count: 1,
	share_drift: {},
	state_is_pre_sale_safe: false,
} satisfies PoolPeriodDetail;

// --- 票 10：goals4 四场进球 mock 面（联合=格聚合可验） ---
// 已知 2×2 矩阵片段（与后端 test_pool_goals4 同型）：主0=0.2/主1=0.3/主2=0.4/主3=0.1
// 客0=0.25/客1=0.3/客2=0.35/客3=0.1；joint 格值显式钉死（h1a1=0.2 ≠ 0.3×0.3 连乘）
const GOALS4_BANDS: Record<string, number> = {
	h0: 0.2,
	h1: 0.3,
	h2: 0.4,
	h3: 0.1,
	a0: 0.25,
	a1: 0.3,
	a2: 0.35,
	a3: 0.1,
};
const GOALS4_JOINT: Record<string, Record<string, number>> = {
	h0: { a0: 0.1, a1: 0.1, a2: 0.0, a3: 0.0 },
	h1: { a0: 0.1, a1: 0.2, a2: 0.0, a3: 0.0 },
	h2: { a0: 0.05, a1: 0.0, a2: 0.35, a3: 0.0 },
	h3: { a0: 0.0, a1: 0.0, a2: 0.0, a3: 0.1 },
};
const goals4BandLabel = (code: string) =>
	`${code.startsWith("h") ? "主" : "客"}${["0球", "1球", "2球", "3+球"][Number(code[1])]}`;

export const goals4PeriodsFixture = [
	{
		period_no: "26226",
		sales_deadline: "2026-11-06T12:30:00Z",
		match_count: 4,
		first_kickoff: "2026-11-06T10:00:00Z",
		last_kickoff: "2026-11-06T14:00:00Z",
		shares_captured_at: null,
		state: null,
		status: "on_sale",
		pool_regime: "dormant",
		effective_return_ratio: null,
		bonus_yuan: null,
	},
] as const satisfies readonly DeepReadonly<PoolPeriod>[];

export const goals4PeriodDetailFixture = {
	period_no: "26226",
	pool_period_id: 41,
	sales_deadline: "2026-11-06T12:30:00Z",
	matches: (
		[
			["亚特兰大", "帕尔马"],
			["拉齐奥", "热那亚"],
			["都灵", "科莫"],
			["卡利亚里", "维罗纳"],
		] as [string, string][]
	).map(([home, away], i) => ({
		probability_identified: false,
		match_seq: i + 1,
		source_match_id: `204244${i + 1}`,
		league: "意甲",
		kickoff_utc: "2026-11-06T10:00:00Z",
		home_team: home,
		away_team: away,
		fixture_id: null,
		selections: Object.entries(GOALS4_BANDS).map(([code, prob]) => ({
			code,
			label: goals4BandLabel(code),
			prob,
			prob_source: "model",
			share: null,
			share_source: "none",
			implied_odds: null,
			ev: null,
		})),
		goals4_joint: GOALS4_JOINT,
	})),
	state: null,
	shares_captured_at: null,
	caliber:
		"四场进球每场主/客各选一档（0/1/2/3+球）；档位概率 = 模型边际，同场主客联合 = 比分矩阵格聚合（非边际连乘）；跨场独立假设沿用池票现状并披露；份额无源时估计派彩赔率与 EV 不可算。",
	pool_regime: "dormant",
	effective_return_ratio: null,
	bonus_yuan: null,
	share_snapshot_count: 0,
	share_drift: {},
	state_is_pre_sale_safe: false,
} satisfies PoolPeriodDetail;

/** 池票预览/创建请求体（支持 ttt14/pick9 复式胆拖与 goals4）。 */
type PoolSlipBody = {
	market_code?: string;
	stake_per_combination?: number;
	picks: { match_seq: number; selection_code: string }[];
	bankers?: number[];
};

function wdlPoolPreviewCount(body: PoolSlipBody): number {
	const market = body.market_code ?? "pick9";
	const byMatch = new Map<number, Set<string>>();
	for (const pick of body.picks) {
		const set = byMatch.get(pick.match_seq) ?? new Set<string>();
		set.add(pick.selection_code);
		byMatch.set(pick.match_seq, set);
	}
	if (market === "ttt14") {
		if (byMatch.size !== 14) return 0;
		let total = 1;
		for (const set of byMatch.values()) total *= set.size;
		return total;
	}
	if (byMatch.size < 9) return 0;
	const bankerSet = new Set(body.bankers ?? []);
	if (bankerSet.size > 8) return 0;
	let bankerProd = 1;
	for (const b of bankerSet) {
		const set = byMatch.get(b);
		if (!set) return 0;
		bankerProd *= set.size;
	}
	const floatSizes = [...byMatch.entries()].filter(([seq]) => !bankerSet.has(seq)).map(([, set]) => set.size);
	const chooseK = 9 - bankerSet.size;
	let dp = new Array<number>(chooseK + 1).fill(0);
	dp[0] = 1;
	for (const size of floatSizes) {
		const next = [...dp];
		for (let c = 0; c < chooseK; c += 1) {
			next[c + 1] = (next[c + 1] ?? 0) + (dp[c] ?? 0) * size;
		}
		dp = next;
	}
	return bankerProd * (dp[chooseK] ?? 0);
}

const goals4PreviewCount = (picks: PoolSlipBody["picks"]): number => {
	const byMatch = new Map<number, Set<string>>();
	for (const pick of picks) {
		const set = byMatch.get(pick.match_seq) ?? new Set<string>();
		set.add(pick.selection_code);
		byMatch.set(pick.match_seq, set);
	}
	if (byMatch.size !== 4) return 0;
	let count = 1;
	for (const codes of byMatch.values()) {
		const homes = [...codes].filter((c) => c.startsWith("h"));
		const aways = [...codes].filter((c) => c.startsWith("a"));
		if (homes.length === 0 || aways.length === 0 || homes.length + aways.length !== codes.size) {
			return 0;
		}
		count *= homes.length * aways.length;
	}
	return count;
};

const poolSyncStatusFixture = {
	last_run: {
		source: "okooo.com",
		observed_at: "2026-09-18T06:30:00Z",
		period_nos: ["26999"],
		pages: 4,
		matches: 14,
		share_rows: 42,
		missing_shares: 0,
	},
	period_count: 2,
};

/**
 * 冷门口径文案（票 12）：逐字镜像后端 betting/pool_strategy.py 的
 * COLD_CALIBER_TEXT——该模块是单源，改口径须两侧同步。
 */
const COLD_CALIBER_TEXT =
	"变体 = 基础票按「单处替换的整票 EV 增益」降序贪心替换 1..N 处" +
	"（冷选项 = 份额 <25% 且替换后整票 EV 增益为正——单腿弱负 EV 可凭" +
	"连乘转正，与整票 EV 列同口径；份额可为 JC 隐含投影 P0，" +
	"冷判定随之带投影不确定性）；" +
	"命中概率 = 各场概率连乘；估计派彩赔率 = 返奖率 65% ÷ 各场份额连乘" +
	"（单次抽水近似，未建模分彩与 price impact）；EV = 概率 × 赔率 − 1。";

/** 冷替换候选（票 12）：与后端 cold_candidates 同形状的最小面。 */
type ColdCandidate = { gain: number; seq: number; from: string; to: string };

/** 按 match_seq 定位场次视图（mock 内三处同形导航的单源）。 */
const matchOf = (matches: PoolMatch[], seq: number) => matches.find((m) => m.match_seq === seq);

/** 按 seq+code 定位选项视图（后端 by_seq[seq] → code 扫描的镜像导航）。 */
const selOf = (matches: PoolMatch[], seq: number, code: string) =>
	matchOf(matches, seq)?.selections.find((s) => s.code === code);

/**
 * 后端 betting/pool_strategy.py cold_candidates 的镜像（票 12：web 不能
 * import python——该模块是单源，改口径须两侧同步）。冷选项 = 份额
 * <COLD_SHARE_MAX 且 r = p/s 压过基础向（该场基础票选项）——增益>0 ⟺
 * r_to > r_from；gain = POOL_RETURN_RATE × ∏p/∏s × (r_to/r_from − 1)
 * （对基础票单处替换后的整票 EV 增益）。任一基础腿缺概率/份额 →
 * 整票增益不可证 → 无候选（诚实降级，不退回单腿口径排序）。排序镜像
 * Python 元组降序（gain → seq → from → to）：同增益时大场号在前。
 */
function poolColdCandidates(matches: PoolMatch[], basePicks: Record<string, string>): ColdCandidate[] {
	let probProd = 1;
	let shareProd = 1;
	for (const [seqStr, code] of Object.entries(basePicks)) {
		const sel = selOf(matches, Number(seqStr), code);
		const prob = sel?.prob ?? null;
		const share = sel?.share ?? null;
		if (prob === null || share === null || share <= 0) return [];
		probProd *= prob;
		shareProd *= share;
	}
	const candidates: ColdCandidate[] = [];
	for (const [seqStr, fromCode] of Object.entries(basePicks)) {
		const seq = Number(seqStr);
		const fromSel = selOf(matches, seq, fromCode);
		const fromProb = fromSel?.prob ?? null;
		const fromShare = fromSel?.share ?? null;
		if (fromProb === null || fromShare === null || fromShare <= 0) continue;
		const fromRatio = fromProb / fromShare;
		for (const sel of matchOf(matches, seq)?.selections ?? []) {
			const share = sel.share ?? null;
			const prob = sel.prob ?? null;
			if (sel.code === fromCode || share === null || share <= 0) continue;
			if (share >= COLD_SHARE_MAX || prob === null) continue;
			const ratioGain = prob / share - fromRatio;
			if (ratioGain <= 0) continue;
			candidates.push({
				gain: Number((POOL_RETURN_RATE * (probProd / shareProd) * (ratioGain / fromRatio)).toFixed(6)),
				seq,
				from: fromCode,
				to: sel.code,
			});
		}
	}
	return candidates.sort(
		(a, b) => b.gain - a.gain || b.seq - a.seq || b.from.localeCompare(a.from) || b.to.localeCompare(a.to),
	);
}

handlers.push(
	http.get("*/api/v1/pool/periods", ({ request }) =>
		HttpResponse.json(
			new URL(request.url).searchParams.get("market_code") === "goals4" ? goals4PeriodsFixture : poolPeriodsFixture,
		),
	),
	http.get("*/api/v1/pool/periods/:periodNo", ({ params, request }) => {
		if (new URL(request.url).searchParams.get("market_code") === "goals4") {
			if (params["periodNo"] !== "26226") {
				return HttpResponse.json({ detail: "period not found" }, { status: 404 });
			}
			return HttpResponse.json(goals4PeriodDetailFixture);
		}
		if (params["periodNo"] !== "26999") {
			return HttpResponse.json({ detail: "period not found" }, { status: 404 });
		}
		return HttpResponse.json(poolPeriodDetailFixture);
	}),
	http.get("*/api/v1/pool-sync/status", () => HttpResponse.json(poolSyncStatusFixture)),
	http.post("*/api/v1/pool/cold-variants", async ({ request }) => {
		const body = (await request.json()) as { coldness?: number; base_picks?: Record<string, string> };
		const coldness = body.coldness ?? 2;
		// 与后端 cold_variants 镜像（票 12）：基础票缺省 = 各场最高概率
		// （default_base_picks），请求带 base_picks 时以其为准（同 api/pool.py
		// 端点）；贪心 = 候选按整票 EV 增益降序、各场至多一处替换，
		// 输出冷度 1..N 变体（mock 只服务前端测试：fixture 场 2/5 为冷门样本）。
		const matches = poolPeriodDetailFixture.matches;
		let basePicks: Record<string, string> = {};
		if (body.base_picks) {
			basePicks = body.base_picks;
		} else {
			for (const match of matches) {
				const best = match.selections.reduce((acc, sel) => ((sel.prob ?? 0) > (acc.prob ?? 0) ? sel : acc));
				basePicks[String(match.match_seq)] = best.code;
			}
		}
		const baseSel = (seq: number, code: string) => selOf(matches, seq, code);
		const candidates = poolColdCandidates(matches, basePicks);
		const ticket = (picks: Record<string, string>, swaps: ColdCandidate[]) => {
			let prob = 1;
			let shareProd = 1;
			for (const [seqStr, code] of Object.entries(picks)) {
				const sel = baseSel(Number(seqStr), code);
				prob *= sel?.prob ?? 0;
				shareProd *= sel?.share ?? 1;
			}
			const odds = POOL_RETURN_RATE / shareProd;
			return {
				picks,
				swaps: swaps.map((s) => ({
					match_seq: s.seq,
					from_code: s.from,
					to_code: s.to,
					ev_gain: Number(s.gain.toFixed(4)),
				})),
				hit_prob: Number(prob.toFixed(6)),
				est_odds: Number(odds.toFixed(2)),
				ev: Number((prob * odds - 1).toFixed(4)),
				share_source: "measured",
				valuation_model: "legacy_heuristic",
				actuarial: null,
			};
		};
		const variants = [];
		const taken: ColdCandidate[] = [];
		for (const candidate of candidates) {
			if (taken.length >= coldness) break;
			if (taken.some((swap) => swap.seq === candidate.seq)) continue;
			taken.push(candidate);
			const picks = { ...basePicks };
			for (const swap of taken) picks[String(swap.seq)] = swap.to;
			variants.push(ticket(picks, taken));
		}
		return HttpResponse.json({
			period_no: "26999",
			base: ticket(basePicks, []),
			variants,
			caliber: COLD_CALIBER_TEXT,
		});
	}),
	http.post("*/api/v1/pool/evaluate-slip", async ({ request }) => {
		const body = (await request.json()) as {
			market_code?: "ttt14" | "pick9";
			picks?: Record<string, string[]>;
			estimated_sales_amount?: number;
			rollover_in?: number;
			bonus_1?: number;
			multiple?: number;
		};
		const game = body.market_code ?? "ttt14";
		const sales = body.estimated_sales_amount ?? 40_000_000;
		const rollover = body.rollover_in ?? 0;
		const bonus1 = body.bonus_1 ?? 0;
		const multiple = body.multiple ?? 1;
		const picks = body.picks ?? {};
		const combos =
			game === "ttt14"
				? Object.values(picks).reduce((acc, codes) => acc * Math.max(1, codes.length), 1)
				: Math.max(1, Object.values(picks).length - 8);
		const stake = combos * multiple * 2;
		const fund1Base = (game === "ttt14" ? 0.448 : 0.64) * sales + rollover;
		const fund2Base = game === "ttt14" ? 0.192 * sales : 0;
		const boost = (rollover + bonus1) / Math.max(1, sales);
		const tier1Exp = stake * (0.25 + 0.5 * boost);
		const tier2Exp = game === "ttt14" ? stake * 0.12 : 0;
		const preTax = tier1Exp + tier2Exp;
		return HttpResponse.json({
			game,
			valuation_model: "actuarial",
			estimation_method: combos > 5000 ? "importance_sampling" : "exact",
			share_source: "measured",
			combination_count: combos,
			multiple,
			stake,
			fund_1_base: fund1Base,
			fund_1_bonus: bonus1,
			fund_2_base: fund2Base,
			fund_2_bonus: 0,
			tier1_hit_prob: 0.0001,
			tier2_only_hit_prob: game === "ttt14" ? 0.002 : 0,
			tier1_expected_payout: Number(tier1Exp.toFixed(4)),
			tier2_expected_payout: Number(tier2Exp.toFixed(4)),
			expected_pre_tax_return: Number(preTax.toFixed(4)),
			expected_tax_withheld: 0,
			expected_after_tax_return: Number(preTax.toFixed(4)),
			roi: Number(((preTax - stake) / Math.max(1, stake)).toFixed(6)),
			downside_quantiles: { p05: 0, p25: 0, p50: 0, p75: 0, p95: 0 },
			ev_sensitivity_low: null,
			ev_sensitivity_high: null,
			tier1_states_evaluated: combos,
			tier2_states_evaluated: game === "ttt14" ? combos * 28 : 0,
		});
	}),
	http.post("*/api/v1/pool/optimize-wheel", async ({ request }) => {
		const body = (await request.json()) as {
			period_no?: string;
			market_code?: "ttt14" | "pick9";
			budget_yuan?: number;
			min_hamming_distance?: number;
			hotpot_min_pre_tax_multiple?: number;
			rollover_in?: number;
		};
		const game = body.market_code ?? "pick9";
		const budget = body.budget_yuan ?? 64;
		const minH = body.min_hamming_distance ?? 2;
		const rollover = body.rollover_in ?? 0;
		const positiveEv = rollover > 0;
		return HttpResponse.json({
			period_no: body.period_no ?? "26999",
			market_code: game,
			annotations: [
				{
					match_seq: 1,
					verdict: "neutral",
					recommended_double_codes: null,
					recommended_digit_code: null,
					p_h: 0.14,
					p_d: 0.18,
					p_a: 0.68,
					s_h: 0.06,
					s_d: 0.08,
					s_a: 0.86,
					r_h: 2.333,
					r_d: 2.25,
					r_a: 0.791,
					draw_overbuy_pp: -0.1,
					expected_total_goals: 2.9,
					is_ghost_favorite: true,
					selection_prob: 0.93,
					reason: "虚热鬼场(a: p=68%/s=86%, r=0.79)",
				},
				{
					match_seq: 3,
					verdict: "anti_draw_split_30",
					recommended_double_codes: ["h", "a"],
					recommended_digit_code: "30",
					p_h: 0.41,
					p_d: 0.21,
					p_a: 0.38,
					s_h: 0.35,
					s_d: 0.32,
					s_a: 0.33,
					r_h: 1.171,
					r_d: 0.656,
					r_a: 1.152,
					draw_overbuy_pp: 0.11,
					expected_total_goals: 3.25,
					is_ghost_favorite: false,
					selection_prob: 0.56,
					reason: "开放低平局且散户防平超买，建议排平 30",
				},
			],
			pick9_skeleton:
				game === "pick9"
					? {
							evaluated_subsets: 2002,
							elapsed_ms: 1.8,
							ghost_favorite_seqs: [1],
							steady_match_seqs: [2, 3, 4, 5, 6, 8, 9, 10, 12],
							steady_picks: {
								"2": "h",
								"3": "h",
								"4": "h",
								"5": "h",
								"6": "h",
								"8": "h",
								"9": "h",
								"10": "h",
								"12": "h",
							},
							steady_hit_prob: 0.0021,
							steady_value_ratio: 2.45,
							steady_crowding_score: 3.12,
							top_candidates: [],
							offensive_skeleton: {
								upset_match_seq: 1,
								upset_code: "h",
								upset_value_ratio: 2.333,
								match_seqs: [1, 2, 3, 4, 5, 6, 8, 9, 10],
								picks: {
									"1": "h",
									"2": "h",
									"3": "h",
									"4": "h",
									"5": "h",
									"6": "h",
									"8": "h",
									"9": "h",
									"10": "h",
								},
								hit_prob: 0.0005,
								value_ratio: 3.1,
							},
						}
					: null,
			wheel: {
				game,
				budget_yuan: budget,
				total_units: Math.floor(budget / 2),
				total_stake: Math.floor(budget / 2) * 2,
				min_hamming_constraint: minH,
				min_pairwise_hamming: minH,
				hotpot_min_pre_tax_multiple: body.hotpot_min_pre_tax_multiple ?? 15,
				hotpot_filtered_count: 4,
				tickets: [
					{
						picks: {
							"2": "h",
							"3": "a",
							"4": "h",
							"5": "h",
							"6": "h",
							"8": "h",
							"9": "h",
							"10": "h",
							"12": "h",
						},
						multiple: 1,
						stake: 2,
						hit_prob: 0.0009,
						expected_unit_pre_tax_payout: 28000,
					},
				],
				expected_pre_tax_return: positiveEv ? 140 : 40,
				expected_tax_withheld: positiveEv ? 22 : 2,
				expected_after_tax_return: positiveEv ? 118 : 38,
				roi: positiveEv ? 0.84 : -0.406,
				expected_log_utility: positiveEv ? 0.004 : -0.002,
				baseline_compound_log_utility: positiveEv ? 0.002 : -0.003,
				baseline_compound_after_tax_return: positiveEv ? 92 : 30,
				baseline_compound_stake: budget,
				log_utility_gain_vs_compound: positiveEv ? 0.002 : 0.001,
				positive_ev: positiveEv,
				advisory_only_warning: positiveEv ? null : "本期税后负期望（仅限探针/观望）",
				share_source: "measured",
				estimation_method: "exact",
				skeleton_match_seqs: [2, 3, 4, 5, 6, 8, 9, 10, 12],
			},
		});
	}),
	http.post("*/api/v1/pool-sync/run", () => HttpResponse.json(poolSyncStatusFixture)),
	http.post("*/api/v1/pool/target-plan", async ({ request }) => {
		const body = (await request.json()) as { risk?: string; target_amount?: number };
		const risk = body.risk ?? "balanced";
		const target = body.target_amount ?? 10000;
		// 与后端同口径的简化反推（mock 只服务前端测试）
		const basePicks: Record<string, string> = {};
		const maxProb: Record<string, number> = {};
		for (const match of poolPeriodDetailFixture.matches) {
			const best = match.selections.reduce((acc, sel) => ((sel.prob ?? 0) > (acc.prob ?? 0) ? sel : acc));
			basePicks[String(match.match_seq)] = best.code;
			maxProb[String(match.match_seq)] = best.prob ?? 0;
		}
		const selOf = (seq: string, code: string) =>
			poolPeriodDetailFixture.matches.find((m) => String(m.match_seq) === seq)?.selections.find((s) => s.code === code);
		const estimate = (picks: Record<string, string>) => {
			let prob = 1;
			let shareProd = 1;
			for (const [seq, code] of Object.entries(picks)) {
				prob *= selOf(seq, code)?.prob ?? 0;
				shareProd *= selOf(seq, code)?.share ?? 1;
			}
			return { prob, odds: POOL_RETURN_RATE / shareProd };
		};
		const ticketOf = (picks: Record<string, string>, swaps: ColdCandidate[]) => {
			const { prob, odds } = estimate(picks);
			return {
				picks,
				swaps: swaps.map((s) => ({
					match_seq: s.seq,
					from_code: s.from,
					to_code: s.to,
					ev_gain: Number(s.gain.toFixed(4)),
				})),
				hit_prob: Number(prob.toFixed(6)),
				est_odds: Number(odds.toFixed(2)),
				ev: Number((prob * odds - 1).toFixed(4)),
				share_source: "measured",
				valuation_model: "legacy_heuristic",
				actuarial: null,
			};
		};
		if (risk === "steady") {
			const t = ticketOf(basePicks, []);
			return HttpResponse.json({
				period_no: "26999",
				risk,
				ticket: t,
				est_payout_per_unit: Number((t.est_odds * 2).toFixed(2)),
				suggested_units: Math.ceil(target / (t.est_odds * 2)),
				target_reached: t.est_odds * 2 >= target,
				note: "稳档：14 场全稳票，不做冷替换（派彩不足目标时如实告知）。",
				caliber: "估计派彩随最终池变，不承诺目标达成。",
			});
		}
		const top9 = Object.keys(maxProb)
			.sort((a, b) => (maxProb[b] ?? 0) - (maxProb[a] ?? 0))
			.slice(0, 9);
		const picks: Record<string, string> = {};
		for (const seq of top9) picks[seq] = basePicks[seq] ?? "h";
		// 冷替换镜像后端 target_plan（票 12）：候选按整票 EV 增益降序，限入选场
		// （top9），中档至多 1 处、搏档至多 3 处——增益符号与生成器同因子化口径。
		const maxSwaps = risk === "bold" ? 3 : 1;
		const swaps: ColdCandidate[] = [];
		for (const candidate of poolColdCandidates(poolPeriodDetailFixture.matches, basePicks)) {
			if (swaps.length >= maxSwaps) break;
			if (!(String(candidate.seq) in picks)) continue;
			picks[String(candidate.seq)] = candidate.to;
			swaps.push(candidate);
		}
		const t = ticketOf(picks, swaps);
		return HttpResponse.json({
			period_no: "26999",
			risk,
			ticket: t,
			est_payout_per_unit: Number((t.est_odds * 2).toFixed(2)),
			suggested_units: Math.ceil(target / (t.est_odds * 2)),
			target_reached: t.est_odds * 2 >= target,
			note: `${risk === "bold" ? "搏" : "中"}档：任9 贪心选场${
				swaps.length ? ` + ${swaps.length} 处冷替换抬派彩` : "（无整票增益冷门可换）"
			}。`,
			caliber: "估计派彩随最终池变，不承诺目标达成。",
		});
	}),
	http.post("*/api/v1/pool-slips/preview", async ({ request }) => {
		const body = (await request.json()) as PoolSlipBody;
		const market = body.market_code ?? "pick9";
		const stake = body.stake_per_combination ?? 2;
		if (market === "goals4") {
			const count = goals4PreviewCount(body.picks);
			return HttpResponse.json({
				market_code: "goals4",
				combination_count: count,
				stake_per_combination: stake,
				total_stake: count * stake,
				combinations_sha256: "preview-goals4-fixture",
			});
		}
		const count = wdlPoolPreviewCount(body);
		return HttpResponse.json({
			market_code: market,
			combination_count: count,
			stake_per_combination: stake,
			total_stake: count * stake,
			combinations_sha256: `preview-${market}-fixture`,
		});
	}),
	http.post("*/api/v1/pool-slips", async ({ request }) => {
		const body = (await request.json()) as PoolSlipBody;
		const market = body.market_code ?? "pick9";
		const count = market === "goals4" ? goals4PreviewCount(body.picks) : wdlPoolPreviewCount(body);
		const stake = body.stake_per_combination ?? 2;
		return HttpResponse.json(
			{
				id: 901,
				mode: "paper",
				placed_at: null,
				note: null,
				created_at: "2026-09-18T07:00:00Z",
				bet_count: 0,
				stake_total: 0,
				profit_total: 0,
				combination_count: count,
				pool_stake_total: count * stake,
				quarantined_combinations: 0,
				pool_market_code: market,
				pool_settlement_status: "pending_results",
			},
			{ status: 201 },
		);
	}),
	http.post("*/api/v1/pool-states", async ({ request }) => {
		const body = (await request.json()) as { period_no?: string; market_code?: string };
		return HttpResponse.json(
			{
				period_no: body.period_no ?? "26999",
				market_code: body.market_code ?? "ttt14",
				imported: true,
				settled_slips: 0,
			},
			{ status: 201 },
		);
	}),
);

// --- 票 14：证据面（证据卡/证据链/复核/盲评） ---
// 场 1 = analyst 已复核全链路（fused+情报+JS+已路由）；场 2 = scout 已跑；
// 场 6 = 无情报无产出（诚实降级可断言样本）；其余场 = 未桥接降级同款。
export const evidenceSummaryFixture = {
	period_no: "26999",
	market_code: "ttt14",
	generated_at: minutesAgoIso(2),
	caliber:
		"证据卡 = 已存证工件渲染：情报条目带来源与采集时点；概率 = 融合线（fused，未生成时退 LLM 轨 scout/analyst 产出）；无情报场次不出概率，仅展示官方份额（不装懂）。",
	matches: [
		{
			match_seq: 1,
			fixture_id: 1,
			home_team: "阿森纳",
			away_team: "切尔西",
			league: "英超",
			kickoff_utc: hoursFromNow(2.5),
			forecast: {
				track: "fused",
				h: 0.48,
				d: 0.25,
				a: 0.27,
				issued_at: minutesAgoIso(40),
				model_version: "leap:w=0.5",
				rationale: null,
				analyst: false,
			},
			intel_count: 2,
			intels: [
				{
					kind: "form",
					text: "阿森纳（Arsenal）近6轮 WWDWLD（进9失6）",
					source: "fdhist:E0",
					collected_at: minutesAgoIso(180),
				},
				{
					kind: "formation",
					text: "萨卡（腿筋）缺阵；厄德高在复出名单",
					source: "okooo formation",
					collected_at: minutesAgoIso(120),
				},
			],
			divergence: { js: 0.072, routed: true },
			state: "analyst_done",
		},
		{
			match_seq: 2,
			fixture_id: 2,
			home_team: "利物浦",
			away_team: "曼城",
			league: "英超",
			kickoff_utc: hoursFromNow(3),
			forecast: {
				track: "llm",
				h: 0.36,
				d: 0.28,
				a: 0.36,
				issued_at: minutesAgoIso(55),
				model_version: "glm:glm-5.3-flash",
				rationale: "双强对位平局权重上调",
				analyst: false,
			},
			intel_count: 1,
			intels: [
				{
					kind: "h2h",
					text: "近6次同联赛交锋：利物浦 3 胜 2 平 1 负",
					source: "fdhist:E0",
					collected_at: minutesAgoIso(180),
				},
			],
			divergence: { js: 0.014, routed: false },
			state: "scout_done",
		},
		{
			match_seq: 6,
			fixture_id: null,
			home_team: "加的夫城",
			away_team: "诺维奇",
			league: "英冠",
			kickoff_utc: hoursFromNow(5),
			forecast: null,
			intel_count: 0,
			intels: [],
			divergence: { js: null, routed: false },
			state: "no_intel",
		},
	],
} as const satisfies DeepReadonly<EvidenceSummary>;

export const fixtureEvidenceFixture = {
	fixture_id: 1,
	generated_at: minutesAgoIso(2),
	caliber: "证据链 = 已存证工件渲染（三轨对照/情报时间线/复核状态）。",
	tracks: {
		ml: {
			track: "ml",
			h: 0.53,
			d: 0.24,
			a: 0.23,
			issued_at: minutesAgoIso(240),
			model_version: "dc-demo",
			rationale: null,
			analyst: false,
		},
		llm: {
			track: "llm",
			h: 0.45,
			d: 0.25,
			a: 0.3,
			issued_at: minutesAgoIso(20),
			model_version: "glm:glm-5.3",
			rationale: "萨卡缺阵削弱主队胜率，analyst 复核上调负概率",
			analyst: true,
		},
		fused: {
			track: "fused",
			h: 0.48,
			d: 0.25,
			a: 0.27,
			issued_at: minutesAgoIso(15),
			model_version: "leap:w=0.5",
			rationale: null,
			analyst: false,
		},
	},
	divergence: { js: 0.072, routed: true },
	intels: evidenceSummaryFixture.matches[0].intels,
	reviews: [
		{
			route: "pre_match",
			status: "open",
			verdict: null,
			js_value: 0.072,
			created_at: minutesAgoIso(30),
			decided_at: null,
		},
	],
	event_triggers: ["cross_source_divergence"],
} as const satisfies DeepReadonly<FixtureEvidence>;

export const reviewQueueFixture = {
	items: [
		{
			id: 7,
			fixture_id: 1,
			home_team: "阿森纳",
			away_team: "切尔西",
			competition: "英超",
			kickoff_utc: hoursFromNow(2.5),
			route: "pre_match",
			js_value: 0.072,
			status: "open",
			created_at: minutesAgoIso(30),
			tracks: fixtureEvidenceFixture.tracks,
			intels: evidenceSummaryFixture.matches[0].intels,
			final_score: "2:1",
		},
	],
} as const satisfies DeepReadonly<components["schemas"]["ReviewQueueView"]>;

handlers.push(
	http.get("*/api/v1/pool/periods/:periodNo/evidence-summary", ({ params }) => {
		if (params["periodNo"] !== "26999") {
			return HttpResponse.json({ detail: "period not found" }, { status: 404 });
		}
		return HttpResponse.json(evidenceSummaryFixture);
	}),
	http.get("*/api/v1/fixtures/:id/evidence", ({ params }) => {
		if (Number(params["id"]) !== 1) {
			return HttpResponse.json({ detail: "fixture not found" }, { status: 404 });
		}
		return HttpResponse.json(fixtureEvidenceFixture);
	}),
	http.get("*/api/v1/review/queue", () => HttpResponse.json(reviewQueueFixture)),
	http.post("*/api/v1/review/items/:itemId/verdict", () => HttpResponse.json({ recorded: true })),
	http.post("*/api/v1/blind-reviews", () => HttpResponse.json({ recorded: true })),
	// v4 Ticket 04：原生 SSE 追问帧（delta / done / error）
	http.post("*/api/v1/fixtures/:id/ask", async ({ request }) => {
		const body = (await request.json()) as {
			question?: string;
			messages?: Array<{ role?: string; content?: string }>;
		};
		const last = body.question ?? body.messages?.at(-1)?.content ?? "";
		const sse =
			'data: {"type":"delta","delta":"依据伤停情报，"}\n\n' +
			'data: {"type":"delta","delta":"主队胜率承压。证据弱点：情报仅一条，时点为昨日。"}\n\n' +
			'data: {"type":"done","recorded_at":"2026-09-26T10:00:00+00:00"}\n\n';
		if (last === "触发错误") {
			return new HttpResponse('data: {"type":"error","message":"GLM 不可达"}\n\n', {
				headers: { "content-type": "text/event-stream" },
			});
		}
		return new HttpResponse(sse, { headers: { "content-type": "text/event-stream" } });
	}),
);

// --- Ticket 10: /api/v1/ops/* MSW handlers ---
const opsHistoryState: Array<components["schemas"]["AdjudicationRecordView"]> = [];

export function resetOpsMockState(): void {
	opsHistoryState.length = 0;
}

handlers.push(
	http.get("*/api/v1/ops/sentinel", () =>
		HttpResponse.json({
			checked_at: "2026-12-25T12:00:00+00:00",
			overall_status: "degraded",
			headline: "哨兵降级 · 1 项待查 · 待裁 2",
			degraded_reasons: ["night_summary_unavailable"],
			pending_adjudications: 2,
			findings: [],
			publications: [
				{
					dataset: "srct_silver_remat",
					status: "built",
					ran_at: "2026-12-25T08:15:00+00:00",
					note: "ok",
					inputs: { reads: 100, new: 4 },
					backlog: {},
				},
			],
			watermarks: [
				{
					job_key: "srct-remat",
					last_started_at: "2026-12-25T08:14:00+00:00",
					last_succeeded_at: "2026-12-25T08:15:00+00:00",
					last_status: "ok",
					last_error: null,
					missed_runs: 0,
					updated_at: "2026-12-25T08:15:00+00:00",
				},
			],
			quarantine: { status: "ok", total: 1, bronze_count: 1, raw_count: 0, recent: [] },
			disk: { path: "/tmp/corpus", free_gib: 82.4, total_gib: 256.0, threshold_gib: 25.0, status: "ok" },
			calibration: {
				status: "missing",
				diagnostic_only: true,
				artifact_version: null,
				sha256: null,
				expires_at: null,
				remaining_hours: null,
				reason: "calibration_missing",
			},
			channels: { macos_enabled: true, smtp_configured: false },
			recent_alerts: [],
		} satisfies components["schemas"]["OpsSentinelView"]),
	),
	http.get("*/api/v1/ops/anchors", () =>
		HttpResponse.json({
			status: "ok",
			degraded_reason: null,
			checked_at: "2026-12-25T12:00:00+00:00",
			book_columns: [
				{ key: "cid177", raw_id: "cid177", display_name: "平博 1X2 (Pinnacle)" },
				{ key: "cid47", raw_id: "cid47", display_name: "平博亚盘 (Pinnacle AH)" },
				{ key: "propline", raw_id: "propline:pinnacle", display_name: "PropLine 平博直连" },
				{ key: "jc", raw_id: "sporttery", display_name: "中国竞彩官方" },
			],
			weekly_axes: [
				{
					axis: "coverage_anchor",
					iso_year: 2026,
					iso_week: 52,
					status: "ok",
					n_fixtures: 24,
					metrics: { rate: 0.96 },
					computed_at: "2026-12-25T08:50:00+00:00",
				},
			],
			competitions: [
				{
					competition: "英超",
					fixtures_n: 10,
					identity_linked_n: 10,
					cid177_quoted_n: 10,
					cid177_pct: 100.0,
					cid47_pct: 90.0,
					propline_pct: 80.0,
					jc_pct: 100.0,
				},
			],
		} satisfies components["schemas"]["AnchorMatrixView"]),
	),
	http.get("*/api/v1/ops/identity/ledger", () =>
		HttpResponse.json({
			status: "ok",
			degraded_reason: null,
			through_day: "2026-12-24",
			consecutive_green: 5,
			target_days: 7,
			weekend_covered: true,
			closure_ready: false,
			recompute_consistent: true,
			cutover_status: "pending_recompute",
			days: Array.from({ length: 14 }, (_, idx) => {
				const day = `2026-12-${String(11 + idx).padStart(2, "0")}`;
				return { day, present: idx >= 9, green: idx >= 9, problems: idx >= 9 ? [] : ["ledger_missing"], gates: {} };
			}),
		} satisfies components["schemas"]["IdentityLedgerWindowView"]),
	),
	http.get("*/api/v1/ops/adjudications", () =>
		HttpResponse.json({
			status: "ok",
			degraded_reason: null,
			items: [
				{
					jc_match_id: "109882",
					sid: "500109",
					league_jc: "欧冠",
					league_srct: "欧冠",
					season: "2026-2027",
					home_jc: "拜仁",
					away_jc: "阿森纳",
					home_srct: "阿森纳",
					away_srct: "拜仁",
					last_change_date: "2026-12-25",
					kickoff_date: "2026-12-25",
					status: "linked",
					cause: null,
					score_check: "mismatch",
					strict: false,
					pool_order: "reversed",
					score_reversed: true,
					orientation_swap: false,
					orientation_conflict: false,
					jc_score: "0:2",
					srct_score: "2:0",
					orientation_confirm_blocked: false,
					orientation_block_reason: null,
					active_rulings: {},
				},
				{
					jc_match_id: "200001",
					sid: "500201",
					league_jc: "英超",
					league_srct: "英超",
					season: "2026-2027",
					home_jc: "阿森纳",
					away_jc: "切尔西",
					home_srct: "阿森纳",
					away_srct: "切尔西",
					last_change_date: "2026-12-25",
					kickoff_date: "2026-12-25",
					status: "linked",
					cause: null,
					score_check: "ok",
					strict: true,
					pool_order: null,
					score_reversed: false,
					orientation_swap: false,
					orientation_conflict: false,
					jc_score: "2:1",
					srct_score: "2:1",
					orientation_confirm_blocked: true,
					orientation_block_reason: "行自身名字与非对称比分均否认换向，禁止施加矛盾方向裁决",
					active_rulings: {},
				},
			],
			history: [...opsHistoryState].reverse(),
		} satisfies components["schemas"]["AdjudicationQueueView"]),
	),
	http.post("*/api/v1/ops/adjudications", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["AdjudicationCreateRequest"];
		if (body.subject === "200001" && body.kind === "catalog_orientation" && body.decision === "confirm") {
			return HttpResponse.json({ detail: "行自身名字与非对称比分均否认换向，禁止施加矛盾方向裁决" }, { status: 409 });
		}
		const rec: components["schemas"]["AdjudicationRecordView"] = {
			id: opsHistoryState.length + 1,
			subject: body.subject,
			kind: body.kind,
			decision: body.decision,
			sid: body.sid ?? null,
			reason: body.reason,
			evidence_ref: body.evidence_ref,
			decided_by: body.decided_by ?? "operator",
			decided_at: "2026-12-25T12:05:00+00:00",
			supersedes: body.supersedes ?? null,
		};
		opsHistoryState.push(rec);
		return HttpResponse.json(rec, { status: 201 });
	}),
	http.post("*/api/v1/ops/alerts/test", async ({ request }) => {
		const body = (await request.json()) as { dry_run?: boolean };
		return HttpResponse.json({
			fingerprint: "ops_self_test",
			dry_run: Boolean(body.dry_run),
			macos_delivery: body.dry_run ? "dry_run" : "sent",
			email_delivery: "skipped_unconfigured",
			recorded_at: "2026-12-25T12:06:00+00:00",
		} satisfies components["schemas"]["TestAlertResponse"]);
	}),
	http.post("*/api/v1/ops/recover/:action", ({ params }) => {
		const action = (params["action"] as components["schemas"]["OpsRecoveryResultView"]["action"]) ?? "run_settlement";
		return HttpResponse.json({
			action,
			status: "executed",
			coalesced: false,
			duration_ms: 38,
			message: `手动恢复动作 ${action} 执行完成`,
			ran_at: "2026-12-25T12:10:00+00:00",
			summary: {},
		} satisfies components["schemas"]["OpsRecoveryResultView"]);
	}),
);

// --- Ticket 11: Tax cliff, Baker-McHale portfolio Kelly & execution receipts ---

let executionReceiptsState: components["schemas"]["BetExecutionReceiptView"][] = [];

export function resetBetExecutionMockState(): void {
	executionReceiptsState = [];
}

import { demoProbability } from "./valuations";
export function mockEvaluateTaxCliff(
	body: components["schemas"]["TaxCliffRequest"],
): components["schemas"]["TaxCliffEvaluation"] {
	const jointOdds = body.leg_odds.reduce((acc, o) => acc * o, 1);
	const basePrize = Math.max(2, Math.round(2 * jointOdds * 100) / 100);
	const mult = body.stake >= 2 ? Math.floor(body.stake / 2) : 0;
	const grossPrize = Math.round(basePrize * mult * 100) / 100;
	const existing = body.same_group_existing_prize ?? 0;
	const combinedGross = Math.round((grossPrize + existing) * 100) / 100;
	const effUnit = Math.max(jointOdds, basePrize / 2);
	const remaining = Math.max(0, 10_000 - existing);
	const cap = Math.floor(Math.floor(remaining / effUnit) / 2) * 2;
	const zone: "tax_free" | "dead_zone" | "above_cliff" =
		combinedGross <= 10_000 ? "tax_free" : combinedGross <= 12_500 ? "dead_zone" : "above_cliff";
	const tax = combinedGross <= 10_000 ? 0 : Math.round(combinedGross * 0.2 * 100) / 100;
	const existingTax = existing <= 10_000 ? 0 : Math.round(existing * 0.2 * 100) / 100;
	const incTax = Math.round((tax - existingTax) * 100) / 100;
	const netAfterTax = Math.round((grossPrize - incTax) * 100) / 100;
	const p = body.conservative_prob ?? null;
	const preTaxEv = p !== null ? (body.stake > 0 ? p * (grossPrize / body.stake) - 1 : p * jointOdds - 1) : null;
	const afterTaxEv = p !== null ? (body.stake > 0 ? p * (netAfterTax / body.stake) - 1 : p * jointOdds - 1) : null;
	const floor =
		p !== null && p > 0 ? Math.ceil((zone === "tax_free" ? 1 / p : 1 / (p * 0.8)) * 100 - 1e-12) / 100 : null;
	return {
		joint_odds: Number(jointOdds.toFixed(4)),
		base_ticket_prize: basePrize,
		gross_prize: grossPrize,
		same_group_existing_prize: existing,
		combined_gross_prize: combinedGross,
		tax_free_threshold: 10_000,
		dead_zone_upper_prize: 12_500,
		tax_free_stake_cap: cap,
		zone,
		estimated_tax: incTax,
		combined_net_payout: Math.round((combinedGross - tax) * 100) / 100,
		net_payout_after_tax: netAfterTax,
		pre_tax_ev: preTaxEv !== null ? Number(preTaxEv.toFixed(4)) : null,
		after_tax_ev: afterTaxEv !== null ? Number(afterTaxEv.toFixed(4)) : null,
		blocked_by_default: zone === "dead_zone",
		allow_cross_cliff_override: zone === "above_cliff" && (afterTaxEv === null || afterTaxEv > 0),
		walk_away_odds_floor: floor,
		warning_message:
			zone === "dead_zone"
				? `触发 20% 全额偶然所得税（预估扣税 ¥${incTax.toFixed(2)}），税后实得降至 ¥${netAfterTax.toFixed(2)}。建议吸附免税上限 ¥${cap}。`
				: zone === "above_cliff"
					? `已跨过 ¥12,500 税阶恢复线（预估扣税 ¥${incTax.toFixed(2)}），须显式确认跨阶扣税风险。`
					: null,
		cap_notes: [],
	};
}

handlers.push(
	http.post("*/api/v1/tax-cliff/evaluate", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["TaxCliffRequest"];
		return HttpResponse.json(mockEvaluateTaxCliff(body));
	}),
	http.get("*/api/v1/bets/tax-group-exposure", () =>
		HttpResponse.json({
			tax_free_threshold: 10000,
			open_tax_group_exposure: {},
			groups: [],
			open_bets: [],
		} satisfies components["schemas"]["TaxGroupExposureView"]),
	),
	http.post("*/api/v1/bets/ticket-valuation", async ({ request }) => {
		const { legs, stake, mode } = (await request.json()) as components["schemas"]["TicketQuoteRequest"];
		const p = demoProbability(legs);
		if (p === null) return HttpResponse.json({ detail: "估值版本已过期" }, { status: 409 });
		const cliff = mockEvaluateTaxCliff({
			leg_odds: legs.map((l) => l.quoted_odds),
			stake,
			same_group_existing_prize: 0,
			conservative_prob: p,
		});
		return HttpResponse.json({
			valuation_ids: legs.map((l) => l.valuation_id),
			cliff,
			p_lower: p,
			p_hat: p,
			sigma_p: 0,
			after_tax_lower: cliff.after_tax_ev ?? -1,
			dependence_low: 0,
			dependence_high: 0,
			dependence_assumption: "synthetic",
			rule_version: "test",
			fee_yuan: 0,
			tax_group: mode,
			reasons: cliff.zone !== "tax_free" ? ["tax_exposure_blocked"] : [],
		} satisfies components["schemas"]["Joint"]);
	}),
	http.post("*/api/v1/portfolio-kelly/recommend", async ({ request }) => {
		const body = (await request.json()) as components["schemas"]["PortfolioKellyRequest"];
		const allocations = body.tickets.map((t) => {
			const jOdds = t.legs.reduce((acc, o) => acc * o.quoted_odds, 1);
			const pCons = demoProbability(t.legs) ?? 0;
			const evLower = pCons * jOdds - 1;
			const cap = Math.floor(Math.floor(10_000 / jOdds) / 2) * 2;
			const stake = evLower > 0 ? Math.min(cap, Math.floor(Math.floor(5004.2 * 0.02) / 2) * 2) : 0;
			return {
				ticket_id: t.ticket_id,
				tax_group: "mock",
				correlation_group: t.ticket_id,
				joint_odds: Number(jOdds.toFixed(4)),
				p_conservative: Number(pCons.toFixed(4)),
				effective_ev_lower: Number(evLower.toFixed(4)),
				baker_mchale_shrink: 1,
				tax_free_stake_cap: cap,
				recommended_stake: stake,
				merged_group_gross_prize: Number((stake * jOdds).toFixed(2)),
				dead_zone_blocked: false,
			};
		});
		const totalStake = allocations.reduce((acc, a) => acc + a.recommended_stake, 0);
		return HttpResponse.json({
			bankroll: 5004.2,
			total_stake: totalStake,
			expected_tax: 0,
			expected_after_tax_log_growth: 0.0021,
			method: "exact_joint",
			allocations,
		} satisfies components["schemas"]["PortfolioKellyResponse"]);
	}),
	http.get("*/api/v1/bets/execution-receipts", () => HttpResponse.json(executionReceiptsState)),
	http.post("*/api/v1/bets/:betId/execution-receipt", async ({ params, request }) => {
		const betId = Number(params["betId"]);
		if (executionReceiptsState.some((r) => r.bet_id === betId)) {
			return HttpResponse.json({ detail: `bet ${betId} 已存在执行回执` }, { status: 409 });
		}
		const body = (await request.json()) as components["schemas"]["ExecutionReceiptCreate"];
		const decisionJointOdds = 4.0172;
		const slippage = Number((body.terminal_odds - decisionJointOdds).toFixed(4));
		const rec: components["schemas"]["BetExecutionReceiptView"] = {
			id: executionReceiptsState.length + 1,
			bet_id: betId,
			slip_id: body.outcome === "purchased" ? 10 + executionReceiptsState.length : null,
			outcome: body.outcome,
			decision_joint_odds: decisionJointOdds,
			walk_away_floor: body.walk_away_floor ?? null,
			terminal_odds: body.terminal_odds,
			slippage_odds: slippage,
			slippage_ev_delta: Number((0.27 * slippage).toFixed(4)),
			printed_stake: body.printed_stake ?? null,
			printed_at: body.printed_at ?? "2026-12-25T13:00:00Z",
			bankroll_delta: body.outcome === "purchased" && body.printed_stake ? -body.printed_stake : 0,
			note: body.note ?? null,
			recorded_at: "2026-12-25T13:00:05Z",
		};
		executionReceiptsState.push(rec);
		return HttpResponse.json(rec, { status: 201 });
	}),
	http.get("*/api/v1/polymarket/shadow", () => HttpResponse.json([])),
	http.get("*/api/v1/polymarket/markout-lab", () =>
		HttpResponse.json({
			status: "insufficient_tape",
			market_id: null,
			as_of: "2026-12-31T10:00:00+00:00",
			cancel_latency_seconds: 2.0,
			reaction_delay_seconds: 2.0,
			recorded_frame_count: 0,
			recorded_trade_count: 0,
			maker: {
				mode: "maker",
				fill_count: 0,
				sniped_fills: 0,
				turnover_usdc: 0,
				mean_markout_10s: null,
				cumulative_markout_10s_usdc: 0,
				mean_markout_60s: null,
				cumulative_markout_60s_usdc: 0,
				mean_markout_close: null,
				cumulative_markout_close_usdc: 0,
			},
			taker: {
				mode: "taker",
				fill_count: 0,
				sniped_fills: 0,
				turnover_usdc: 0,
				mean_markout_10s: null,
				cumulative_markout_10s_usdc: 0,
				mean_markout_60s: null,
				cumulative_markout_60s_usdc: 0,
				mean_markout_close: null,
				cumulative_markout_close_usdc: 0,
			},
			auto_pulls: [],
			auto_pull_counts: {
				lineup_window_auto_pull: 0,
				sharp_velocity_auto_pull: 0,
			},
			fills: [],
			note: "尚无已录制 Polymarket L2 订单簿或逐笔成交磁带（零密钥只读等待录制）",
		}),
	),
	http.get("*/api/v1/fixtures/:fixtureId/venue-routing", ({ params }) => {
		const fixtureId = Number(params["fixtureId"]);
		return HttpResponse.json({
			fixture_id: fixtureId,
			match_code: "周四001",
			home_team: "主队",
			away_team: "客队",
			competition: "英超",
			kickoff_utc: "2026-12-31T20:00:00+00:00",
			as_of: "2026-12-31T10:00:00+00:00",
			recommended_primary_venue: "none",
			summary_reason: "三大场域暂无明显可执行正边际信号，保持观望",
			jingcai: {
				listed: true,
				sale_state: "on_sale",
				is_single: false,
				business_date: "2026-12-31",
				had_odds: { h: 2.0, d: 3.3, a: 3.5 },
				hhad_goal_line: null,
				hhad_odds: null,
				best_ev_lower: null,
				best_selection: null,
				cross_pool_route: null,
				cross_pool_advantage_yuan: null,
				parlay_advice: "非单固需 2串1 配腿",
				note: "在售",
			},
			pool: {
				listed: false,
				games: [],
				period_no: null,
				match_seq: null,
				share_source: null,
				p_over_s: null,
				anti_draw_verdict: null,
				recommended_digit_code: null,
				is_ghost_favorite: false,
				advice: null,
				note: "未列入当期传统足彩奖池名单",
			},
			polymarket: {
				listed: false,
				market_count: 0,
				primary_semantics: null,
				comparable_to_90m_had: false,
				best_channel: null,
				best_vwap_500: null,
				net_edge_500: null,
				lag_seconds: null,
				lag_status: "unavailable",
				maker_status: "unavailable",
				merge_arb_edge: null,
				note: "本场尚无已录制 Polymarket 合约快照",
			},
		});
	}),
	http.get("*/api/v1/fixtures/:fixtureId/notes", () => HttpResponse.json([])),
	http.post("*/api/v1/fixtures/:fixtureId/notes", async ({ params, request }) => {
		const fixtureId = Number(params["fixtureId"]);
		const body = (await request.json()) as components["schemas"]["FixtureNoteCreate"];
		return HttpResponse.json(
			{
				id: 1,
				fixture_id: fixtureId,
				note_kind: body.note_kind,
				body: body.body,
				created_at: new Date().toISOString(),
			} satisfies components["schemas"]["FixtureNoteView"],
			{ status: 201 },
		);
	}),
	http.post("*/api/v1/bets/companion-legs", () => HttpResponse.json({ detail: "估值版本已过期" }, { status: 409 })),
	http.post("*/api/v1/bets/parlay-optimize", () =>
		HttpResponse.json({
			matched_parlays: [],
			cross_pool_checks: [],
			tax_exposure_used: {},
		}),
	),
);
