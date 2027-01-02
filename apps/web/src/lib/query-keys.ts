import type { QueryClient } from "@tanstack/react-query";

/**
 * server-state 缓存注册表（票 07）：全站 queryKey + 失效清单的唯一住所。
 *
 * 工厂 = 纯函数 + 常量（不建类不建 context，YAGNI）；失效辅助只包住既有
 * 清单，不发明新失效语义。新增查询必须先在此登记键再消费——散键会让跨页
 * 共享缓存与失效清单悄悄漂移（/fixtures/today 曾被 ["today"] 与
 * ["fixtures-window", 3] 两把键各缓存同一端点，就是这个漂移的实证）。
 * staleTime 不在此全局设值：默认 0（每次挂载重拍）；高频切 Tab 的工作台盘面读口可按页设短窗
 * （如 20s）防同窗连击，且由下方价变/开奖失效清单主动击穿。
 */

// ---- 无参键（单例读模型）----

/**
 * bets 三读面（iterate 票 10）：betsKey=["bets"] 兼作前缀键——react-query
 * 失效按前缀匹配，既有 invalidation(betsKey) 已覆盖 open/summary 两面。
 */
export const betsKey = ["bets"] as const;
export const betsListKey = (mode?: "paper" | "live") => (mode ? (["bets", "list", mode] as const) : betsKey);
export const openBetsKey = ["bets", "open"] as const;
export const betsSummaryKey = ["bets", "summary"] as const;
export const betsSummaryFilteredKey = (filters?: Record<string, unknown>) =>
	filters && Object.keys(filters).length > 0 ? (["bets", "summary", filters] as const) : betsSummaryKey;
export const betsHistoryKey = (params: Record<string, unknown>) => ["bets", "history", params] as const;
export const drawResultsKey = ["draw-results"] as const;
export const pendingDrawFixturesKey = ["draw-results", "pending"] as const;
export const drawSyncKey = ["draw-sync"] as const;
export const bankrollKey = ["bankroll"] as const;
export const paperAccountKey = ["paper-account"] as const;
export const accuracyKey = ["accuracy"] as const;
export const pricingKernelHealthKey = ["pricing-kernel-health"] as const;
export const validationProgressKey = ["validation-progress"] as const;
export const backtestRunsKey = ["backtest-runs"] as const;
export const slipsKey = ["slips"] as const;
export const costsKey = ["costs"] as const;
export const reviewQueueKey = ["review-queue"] as const;
export const poolPeriodsKey = ["pool-periods"] as const;
export const activePoolSummaryKey = ["pool-periods", "active-summary"] as const;
export const poolSyncStatusKey = ["pool-sync-status"] as const;
export const opsSentinelKey = ["ops", "sentinel"] as const;
export const opsAnchorsKey = ["ops", "anchors"] as const;
export const opsIdentityLedgerKey = ["ops", "identity-ledger"] as const;
export const opsAdjudicationsKey = ["ops", "adjudications"] as const;
export const executionReceiptsKey = ["bets", "execution-receipts"] as const;
export const taxGroupExposureKey = ["bets", "tax-group-exposure"] as const;
export const polymarketShadowKey = ["polymarket", "shadow"] as const;

/** PEVE-10: Polymarket Maker/Taker 双模因果 Markout 回放实验室。 */
export const polymarketMarkoutLabKey = (params?: {
	marketId?: string | undefined;
	fixtureId?: number | undefined;
	asOf?: string | undefined;
	cancelLatencySeconds?: number | undefined;
	reactionDelaySeconds?: number | undefined;
}) =>
	params
		? ([
				"polymarket",
				"markout-lab",
				params.marketId ?? null,
				params.fixtureId ?? null,
				params.asOf ?? null,
				params.cancelLatencySeconds ?? 2,
				params.reactionDelaySeconds ?? 2,
			] as const)
		: (["polymarket", "markout-lab"] as const);

// ---- 带参键工厂 ----

/**
 * 场次对照表（GET /fixtures/today）按窗参统一键（票 07 双键合一）：
 * 单日页传 1（后端 days 缺省即 1，请求等价），多日滚动窗附起始业务日防跨日缓存串窗。
 */
export interface TodayFixturesFilterKey {
	windowMode?: string | undefined;
	leagues?: string | undefined;
}

export const todayFixturesKey = (days: number, startDate?: string, asOf?: string, filters?: TodayFixturesFilterKey) =>
	asOf === undefined && filters === undefined
		? startDate === undefined
			? (["today-fixtures", days] as const)
			: (["today-fixtures", days, startDate] as const)
		: ([
				"today-fixtures",
				days,
				startDate ?? null,
				asOf ?? null,
				filters?.windowMode ?? "day",
				filters?.leagues ?? null,
			] as const);

/** 首页无候选六桶归因（票 07，GET /fixtures/today/attribution 按窗参）。 */
export const attributionKey = (days: number, asOf?: string) =>
	asOf === undefined
		? (["no-candidate-attribution", days] as const)
		: (["no-candidate-attribution", days, asOf] as const);

/** 进球玩法读模型（GET /markets/goals）按窗口缓存。 */
export const goalsMarketKey = (days: number, asOf?: string) =>
	asOf === undefined ? (["goals-market", days] as const) : (["goals-market", days, asOf] as const);

/** 单场证据链：null = 无活跃场次（禁用态休眠观察者，与任何数值键不撞）。 */
export const fixtureEvidenceKey = (fixtureId: number | null) => ["fixture-evidence", fixtureId] as const;

/** 单场研究视图。 */
export const fixtureResearchKey = (fixtureId: number, asOf?: string) =>
	asOf === undefined ? (["fixture-research", fixtureId] as const) : (["fixture-research", fixtureId, asOf] as const);

/** PEVE-10: 单场三场域策略路由对照卡。 */
export const fixtureVenueRoutingKey = (fixtureId: number, asOf?: string) =>
	asOf === undefined
		? (["fixture-venue-routing", fixtureId] as const)
		: (["fixture-venue-routing", fixtureId, asOf] as const);

/** MD-03: 单场 RPO=0 人工研判笔记。 */
export const fixtureNotesKey = (fixtureId: number, asOf?: string) =>
	asOf === undefined ? (["fixture-notes", fixtureId] as const) : (["fixture-notes", fixtureId, asOf] as const);

/** MD-08: 非单固 2串1 配腿推荐。 */
export const companionLegsKey = (signature: string) => ["companion-legs", signature] as const;

/** PEVE-05: 跨池占优与全局 2串1 图匹配。 */
export const parlayOptimizeKey = (signature: string) => ["parlay-optimize", signature] as const;

/** 今日场次跨窗前缀键（价变全失效用；页面消费仍走 todayFixturesKey(days)）。 */
export const todayFixturesPrefixKey = ["today-fixtures"] as const;

/** 价变 409 后刷新全部选注面（报告审计票 06）：今日列表各窗 + 篮内各腿的
 * 逐场研究页报价查询——停留在研究页重选拿新价，旧价 409 死循环不再。 */
export function invalidateLegQuoteQueries(client: QueryClient, fixtureIds: number[]): void {
	void client.invalidateQueries({ queryKey: todayFixturesPrefixKey });
	for (const fixtureId of fixtureIds) {
		void client.invalidateQueries({ queryKey: fixtureResearchKey(fixtureId) });
	}
}

/** 池期证据卡。 */
export const poolEvidenceSummaryKey = (periodNo: string) => ["pool-evidence-summary", periodNo] as const;

/** 单期池面详情；无参 = 全期前缀（invalidate 派发所有期）。 */
export const poolPeriodDetailKey = (periodNo?: string) =>
	periodNo === undefined ? (["pool-period-detail"] as const) : (["pool-period-detail", periodNo] as const);

/**
 * goals4 池面键（票 10）：期次/详情按市场分键——端点同路径不同
 * market_code，裸 periodNo 会让两玩法共享缓存互相涂抹。前缀仍落在
 * poolPeriodsKey/poolPeriodDetailKey() 之下，池同步失效两键全覆盖。
 */
export interface PoolPeriodsKeyParams {
	limit?: number | undefined;
	offset?: number | undefined;
	status?: string | undefined;
	q?: string | undefined;
	summaryOnly?: boolean | undefined;
}

export const poolPeriodsKeyFor = (marketCode: string, params?: PoolPeriodsKeyParams) =>
	params === undefined ? (["pool-periods", marketCode] as const) : (["pool-periods", marketCode, params] as const);
export const poolPeriodDetailKeyFor = (marketCode: string, periodNo?: string) =>
	periodNo === undefined
		? (["pool-period-detail", marketCode] as const)
		: (["pool-period-detail", marketCode, periodNo] as const);

/** 池票组合预览（票 10）：按市场+期次+picks 签名——同端点跨页/跨市场分键。 */
export const poolSlipPreviewKey = (marketCode: string, periodNo: string | undefined, picksSignature: string) =>
	["pool-slip-preview", marketCode, periodNo, picksSignature] as const;

/**
 * 仓位建议：输入对象整进键（react-query 对对象做确定性结构哈希，加字段
 * 自动进键——不手抄字段清单，避免请求体加字段时两种建议静默共享缓存）。
 */
export const stakeAdvicePrefixKey = ["stake-advice"] as const;

export const stakeAdviceKey = (input: {
	mode: "paper" | "live";
	/** 票 05 E16：undefined=读取中（disabled 不发请求，仅占缓存键位）。 */
	bankroll: number | null | undefined;
	ev?: number | null | undefined;
	odds: number | null;
	cap: number;
	tax_group?: string | null | undefined;
	p_hat?: number | null | undefined;
	sigma_p?: number | null | undefined;
	same_group_existing_prize?: number | null | undefined;
	shrinkage_factor?: number | null | undefined;
}) => ["stake-advice", input] as const;

/** Ticket 11: 税阶悬崖评估键（结构哈希入参）。 */
export const taxCliffKey = (input: {
	leg_odds: number[];
	stake: number;
	same_group_existing_prize?: number;
	conservative_prob?: number | null;
}) => ["tax-cliff", input] as const;

/** Ticket 11: Baker-McHale 并发组合凯利键。 */
export const portfolioKellyKey = (signature: string) => ["portfolio-kelly", signature] as const;

// ---- 失效辅助（只包住既有清单）----

/** 建议/投注一变即失效（had-basket 建票与 goals 建单关建议两处同清单）。 */
export function invalidateBets(queryClient: QueryClient): void {
	void queryClient.invalidateQueries({ queryKey: betsKey });
	void queryClient.invalidateQueries({ queryKey: stakeAdvicePrefixKey });
}

/** 开奖侧一动全刷：bets 页 refresh() 既有清单 + 场次盘面比分（击穿短窗 staleTime）。 */
export function invalidateSettlementViews(queryClient: QueryClient): void {
	void queryClient.invalidateQueries({ queryKey: betsKey });
	void queryClient.invalidateQueries({ queryKey: stakeAdvicePrefixKey });
	void queryClient.invalidateQueries({ queryKey: drawResultsKey });
	void queryClient.invalidateQueries({ queryKey: drawSyncKey });
	void queryClient.invalidateQueries({ queryKey: bankrollKey });
	void queryClient.invalidateQueries({ queryKey: paperAccountKey });
	void queryClient.invalidateQueries({ queryKey: validationProgressKey });
	void queryClient.invalidateQueries({ queryKey: slipsKey });
	void queryClient.invalidateQueries({ queryKey: todayFixturesPrefixKey });
}

/** 池同步成功后三键全刷（market-pool syncMutation 既有清单）。 */
export function invalidatePoolViews(queryClient: QueryClient): void {
	void queryClient.invalidateQueries({ queryKey: poolPeriodsKey });
	void queryClient.invalidateQueries({ queryKey: poolPeriodDetailKey() });
	void queryClient.invalidateQueries({ queryKey: poolSyncStatusKey });
}
