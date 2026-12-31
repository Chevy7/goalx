import { client } from "./client";
import type { components } from "./generated/schema";

type Schemas = components["schemas"];
export type TodayFixture = Schemas["TodayFixtureView"];
export type NoCandidateAttribution = Schemas["NoCandidateAttribution"];
export type AttributionBucket = Schemas["AttributionBucket"];
export type HadQuoteStatus = Schemas["HadQuoteStatus"];
export type FixtureResearch = Schemas["FixtureResearchView"];
export type GoalsFixture = Schemas["GoalsFixtureView"];
export type GoalsSelection = Schemas["GoalsSelectionView"];
export type Bet = Schemas["BetView"];
export type BetLeg = Schemas["BetLegView"];
export type BetReview = Schemas["BetReviewView"];
export type BetEvSnapshot = Schemas["BetEvSnapshotView"];
export type Slip = Schemas["SlipView"];
export type BetsSummary = Schemas["BetsSummaryView"];
export type BetsModeSummary = Schemas["BetsModeSummaryView"];
export type BetsDayBucket = Schemas["BetsDayBucketView"];
export type BetsHistoryPage = Schemas["BetsHistoryPageView"];
export type DrawResultView = Schemas["DrawResultView"];
export type PendingDrawFixture = Schemas["PendingDrawFixtureView"];
export type DrawResultPreview = Schemas["DrawResultPreviewResponse"];
export type DrawSyncStatus = Schemas["DrawSyncStatusView"];
export type SettlementRun = Schemas["SettlementRunResponse"];
export type Bankroll = Schemas["BankrollResponse"];
export type BankrollEvent = Schemas["BankrollEventView"];
export type FourStepAttribution = Schemas["FourStepAttributionView"];
export type DepositInput = Schemas["DepositPayload"];
export type WithdrawalInput = Schemas["WithdrawalPayload"];
export type DepositCreated = Schemas["DepositCreatedView"];
export type CostSummary = Schemas["CostSummaryView"];
export type CostEntry = Schemas["CostEntryView"];
export type CostEntryCreateInput = Schemas["CostEntryCreatePayload"];
export type DailyEquityPoint = Schemas["DailyEquityPointView"];
export type BetCreateInput = Schemas["BetCreate"];
/**
 * 价变 409 载荷一腿（boundary-hardening 票 04）。契约中该 schema 内联在
 * /api/v1/bets 与 /api/v1/bet-slips 的 409 响应里（不进 components，本
 * 类型为其镜像——后端字段改动时两者需同步）。
 */
export type CurrentQuote = {
	fixture_id: number;
	selection_code: string;
	server_odds: number;
	snapshot_id: number;
	observed_at: string;
};
export type SlipCreateInput = Schemas["SlipCreate"];
export type StakeAdviceInput = Schemas["StakeAdviceRequest"];
export type StakeAdvice = Schemas["StakeSuggestion"];
export type DrawResultImportInput = Schemas["DrawResultImport"];
export type BacktestRun = Schemas["BacktestRunView"];
export type ValidationProgress = Schemas["ValidationProgressView"];
export type ClvReport = Schemas["ClvReport"];
export type ClvGroupStats = Schemas["ClvGroupStats"];
export type ClvBasisEntry = Schemas["ClvBasisEntry"];
export type ForwardSkillReport = Schemas["ForwardSkillReport"];
export type ForwardGroupMetrics = Schemas["ForwardGroupMetrics"];

type FetchResult<T> = { data: T; error?: never } | { data?: never; error: unknown };

async function unwrap<T>(call: Promise<FetchResult<T>>): Promise<T> {
	const { data, error } = await call;
	if (error !== undefined) {
		throw error;
	}
	if (data === undefined) {
		throw new Error("empty response");
	}
	return data;
}

/** 受控全球赛程与竞彩场次列表（MD-04/05/07/10）：支持场域、赛事、滚动窗与 as_of PIT。 */
export function fetchTodayFixtures(
	date?: string,
	days?: number,
	options?: {
		asOf?: string | undefined;
		venue?: "all" | "sporttery" | "single" | "pool_listed" | "polymarket" | "dual" | undefined;
		leagues?: string | undefined;
		window?: "6h" | "24h" | "72h" | "day" | undefined;
	},
): Promise<TodayFixture[]> {
	return unwrap(
		client.GET("/api/v1/fixtures/today", {
			params: {
				query: {
					date: date ?? null,
					...(days === undefined ? {} : { days }),
					...(options?.asOf ? { as_of: options.asOf } : {}),
					...(options?.venue ? { venue: options.venue } : {}),
					...(options?.leagues ? { leagues: options.leagues } : {}),
					...(options?.window ? { window: options.window } : {}),
				},
			},
		}),
	);
}

/** 首页无候选六桶归因（票 07）：桶=报告措辞，严格限定竞彩正式母体。 */
export function fetchNoCandidateAttribution(
	date?: string,
	days?: number,
	asOf?: string,
): Promise<NoCandidateAttribution> {
	return unwrap(
		client.GET("/api/v1/fixtures/today/attribution", {
			params: {
				query: {
					date: date ?? null,
					...(days === undefined ? {} : { days }),
					...(asOf ? { as_of: asOf } : {}),
				},
			},
		}),
	);
}

/**
 * 进球玩法页读模型（票 wb-04）：ttg/crs 报价 + 矩阵推导概率 + 模型 EV。
 * EV 口径 = 模型概率 × 竞彩价 − 1（进球类无欧共识，与 had 页共识 EV 不同源）。
 */
export function fetchGoalsMarket(date?: string, days?: number, asOf?: string): Promise<GoalsFixture[]> {
	return unwrap(
		client.GET("/api/v1/markets/goals", {
			params: {
				query: {
					date: date ?? null,
					...(days === undefined ? {} : { days }),
					...(asOf ? { as_of: asOf } : {}),
				},
			},
		}),
	);
}

/** 单场研究视图（票 wb-02 / MD-03/05/10）：支持 as_of PIT 点时回放。 */
export async function fetchFixtureResearch(fixtureId: number, asOf?: string): Promise<FixtureResearch> {
	const { data, error, response } = await client.GET("/api/v1/fixtures/{fixture_id}/research", {
		params: {
			path: { fixture_id: fixtureId },
			query: asOf ? { as_of: asOf } : {},
		},
	});
	if (error !== undefined || data === undefined) {
		const failure = new Error(`fixture research request failed (${response.status})`) as Error & {
			status: number;
			payload: unknown;
		};
		failure.status = response.status;
		failure.payload = error;
		throw failure;
	}
	return data;
}

// --- MD-03: RPO=0 append-only 单场人工研判笔记 ---

export type FixtureNote = Schemas["FixtureNoteView"];
export type FixtureNoteCreateInput = Schemas["FixtureNoteCreate"];

export function fetchFixtureNotes(fixtureId: number, asOf?: string): Promise<FixtureNote[]> {
	return unwrap(
		client.GET("/api/v1/fixtures/{fixture_id}/notes", {
			params: {
				path: { fixture_id: fixtureId },
				query: asOf ? { as_of: asOf } : {},
			},
		}),
	);
}

export function createFixtureNote(fixtureId: number, payload: FixtureNoteCreateInput): Promise<FixtureNote> {
	return unwrap(
		client.POST("/api/v1/fixtures/{fixture_id}/notes", {
			params: { path: { fixture_id: fixtureId } },
			body: payload,
		}),
	);
}

export function fetchBets(params?: { mode?: "paper" | "live"; only_open?: boolean }): Promise<Bet[]> {
	return unwrap(
		client.GET("/api/v1/bets", {
			params: { query: { mode: params?.mode ?? null, only_open: params?.only_open ?? false } },
		}),
	);
}

export interface BetsSummaryFilters {
	mode?: "paper" | "live" | undefined;
	start_date?: string | undefined;
	end_date?: string | undefined;
	competition?: string | undefined;
	market_code?: string | undefined;
	strategy_version?: string | undefined;
	slip_form?: "all" | "single" | "parlay" | undefined;
	status?: "all" | "won" | "lost" | "void" | undefined;
}

export interface BetsHistoryParams extends BetsSummaryFilters {
	limit?: number | undefined;
	offset?: number | undefined;
}

function buildBetsFilterQuery(filters?: BetsSummaryFilters) {
	return {
		...(filters?.mode ? { mode: filters.mode } : {}),
		...(filters?.start_date ? { start_date: filters.start_date } : {}),
		...(filters?.end_date ? { end_date: filters.end_date } : {}),
		...(filters?.competition ? { competition: filters.competition } : {}),
		...(filters?.market_code ? { market_code: filters.market_code } : {}),
		...(filters?.strategy_version ? { strategy_version: filters.strategy_version } : {}),
		...(filters?.slip_form ? { slip_form: filters.slip_form } : {}),
		...(filters?.status ? { status: filters.status } : {}),
	};
}

/**
 * 注级全量/多维切片聚合（iterate 票 10 + WC-06 / Ex-A6）：服务端单源计算
 * 总盈亏、注金加权 ROI、最大回撤、命中率与 DecisionKey 去重 CLV。
 */
export function fetchBetsSummary(filters?: BetsSummaryFilters): Promise<BetsSummary> {
	return unwrap(
		client.GET("/api/v1/bets/summary", {
			params: {
				query: buildBetsFilterQuery(filters),
			},
		}),
	);
}

/** 已结算复盘服务端分页列表（与 /bets/summary 同源多维过滤；支持 CSV 全量导出，WC-06）。 */
export function fetchBetsHistory(params?: BetsHistoryParams): Promise<BetsHistoryPage> {
	return unwrap(
		client.GET("/api/v1/bets/history", {
			params: {
				query: {
					...buildBetsFilterQuery(params),
					limit: params?.limit ?? 50,
					offset: params?.offset ?? 0,
				},
			},
		}),
	);
}

/** 作废未锁定的 open 建议草稿（append-only，已锁/已结返回 409，WC-05 / Ex-A5）。 */
export function cancelBet(betId: number, reason?: string | null): Promise<Bet> {
	return unwrap(
		client.POST("/api/v1/bets/{bet_id}/cancel", {
			params: { path: { bet_id: betId } },
			body: { reason: reason ?? null },
		}),
	);
}

export function createBet(payload: BetCreateInput): Promise<Bet> {
	return unwrap(client.POST("/api/v1/bets", { body: payload }));
}

/**
 * 建议仓位（票 wb-06，只读）：EV≤0 → ¥0；paper 一律 flat（红线）；
 * live = ¼ fractional Kelly 截断单注 1–5%。串关传联合赔率/联合 EV（整注口径）。
 */
export function fetchStakeAdvice(payload: StakeAdviceInput): Promise<StakeAdvice> {
	return unwrap(client.POST("/api/v1/stake-advice", { body: payload }));
}

export function fetchSlips(): Promise<Slip[]> {
	return unwrap(client.GET("/api/v1/bet-slips"));
}

export function recordPurchase(payload: SlipCreateInput): Promise<Slip> {
	return unwrap(client.POST("/api/v1/bet-slips", { body: payload }));
}

export function previewDrawResults(payload: DrawResultImportInput): Promise<DrawResultPreview> {
	return unwrap(client.POST("/api/v1/draw-results/preview", { body: payload }));
}

export function fetchCostSummary(since?: string): Promise<CostSummary> {
	return unwrap(
		client.GET("/api/v1/costs/summary", {
			params: { query: since === undefined ? {} : { since } },
		}),
	);
}

/** 新增一条 CostLedger 独立成本（不混入投注盈亏与真金 Bankroll，WC-07）。 */
export function createCostEntry(payload: CostEntryCreateInput): Promise<CostEntry> {
	return unwrap(client.POST("/api/v1/costs", { body: payload }));
}

export function importDrawResults(payload: DrawResultImportInput): Promise<{ imported: number }> {
	return unwrap(client.POST("/api/v1/draw-results", { body: payload }));
}

export function fetchDrawResults(fixtureId?: number): Promise<DrawResultView[]> {
	return unwrap(
		client.GET("/api/v1/draw-results", {
			params: { query: fixtureId === undefined ? {} : { fixture_id: fixtureId } },
		}),
	);
}

/** 待出赛果与在途关联场次（近 3 日已开赛无赛果 ∪ 所有挂未结注场次，WC-05）。 */
export function fetchPendingDrawFixtures(): Promise<PendingDrawFixture[]> {
	return unwrap(client.GET("/api/v1/draw-results/pending"));
}

/** 赛果同步状态（票 42）：上次同步元信息 + 当前待出赛果数。 */
export function fetchDrawSyncStatus(): Promise<DrawSyncStatus> {
	return unwrap(client.GET("/api/v1/draw-sync/status"));
}

/** 主动触发一次赛果自动同步（返回触发后的最新状态）。 */
export function runDrawSync(): Promise<DrawSyncStatus> {
	return unwrap(client.POST("/api/v1/draw-sync/run"));
}

export function runSettlement(): Promise<SettlementRun> {
	return unwrap(client.POST("/api/v1/settlements/run"));
}

export function fetchBankroll(): Promise<Bankroll> {
	return unwrap(client.GET("/api/v1/bankroll"));
}

export type PaperAccount = Schemas["PaperAccountView"];
export type StrategyFace = Schemas["StrategyFaceView"];

export function fetchPaperAccount(): Promise<PaperAccount> {
	return unwrap(client.GET("/api/v1/paper-account"));
}

export type AccuracyReport = Schemas["AccuracyReportView"];

export function fetchAccuracyReport(): Promise<AccuracyReport> {
	return unwrap(client.GET("/api/v1/accuracy/report"));
}

export function createDeposit(payload: DepositInput): Promise<DepositCreated> {
	return unwrap(client.POST("/api/v1/bankroll/deposits", { body: payload }));
}

/** 记录真金出金（超出当前可用余额时后端返回 422，WC-07 / Ex-A6）。 */
export function createWithdrawal(payload: WithdrawalInput): Promise<DepositCreated> {
	return unwrap(client.POST("/api/v1/bankroll/withdrawals", { body: payload }));
}

export function fetchBacktestRuns(): Promise<BacktestRun[]> {
	return unwrap(client.GET("/api/v1/backtest/runs"));
}

export type StrategyPromoteInput = Schemas["StrategyPromoteRequest"];
export type StrategyPromoteResult = Schemas["StrategyPromoteResultView"];
export type StrategyLifecycleItem = Schemas["StrategyLifecycleItemView"];
export type CircuitBreaker = Schemas["CircuitBreakerView"];

export function fetchValidationProgress(): Promise<ValidationProgress> {
	return unwrap(client.GET("/api/v1/validation/progress"));
}

/** 人工审签策略版本晋升（强校验零活跃熔断、独立暴露与前瞻三条件，不达标返回 409，WC-08 / Ex-A7）。 */
export function promoteStrategyVersion(payload: StrategyPromoteInput): Promise<StrategyPromoteResult> {
	return unwrap(client.POST("/api/v1/validation/promote", { body: payload }));
}

export type PoolPeriod = Schemas["PoolPeriodView"];
export type PoolPeriodDetail = Schemas["PoolPeriodDetailView"];
export type PoolMatch = Schemas["PoolMatchView"];
export type PoolSelection = Schemas["PoolSelectionView"];
export type PoolSyncStatus = Schemas["PoolSyncStatusView"];

export interface PoolPeriodsParams {
	market_code?: string | undefined;
	limit?: number | undefined;
	offset?: number | undefined;
	status?: "on_sale" | "finished" | "unknown" | undefined;
	summary_only?: boolean | undefined;
	q?: string | undefined;
}

/**
 * 彩池期次列表（票 43）：期次/对阵/分布来自源B 同步；支持分页、状态过滤、轻量摘要与期号检索。
 */
export function fetchPoolPeriods(marketCodeOrParams?: string | PoolPeriodsParams): Promise<PoolPeriod[]> {
	const params =
		typeof marketCodeOrParams === "string" ? { market_code: marketCodeOrParams } : (marketCodeOrParams ?? {});
	return unwrap(
		client.GET("/api/v1/pool/periods", {
			params: {
				query: {
					...(params.market_code === undefined ? {} : { market_code: params.market_code }),
					...(params.limit === undefined ? {} : { limit: params.limit }),
					...(params.offset === undefined ? {} : { offset: params.offset }),
					...(params.status === undefined ? {} : { status: params.status }),
					...(params.summary_only === undefined ? {} : { summary_only: params.summary_only }),
					...(params.q === undefined ? {} : { q: params.q }),
				},
			},
		}),
	);
}

/**
 * 彩池期次详情（票 43）：一场一选三向（概率/份额/估计派彩赔率/EV）。
 */
export function fetchPoolPeriodDetail(periodNo: string, marketCode?: string): Promise<PoolPeriodDetail> {
	return unwrap(
		client.GET("/api/v1/pool/periods/{period_no}", {
			params: {
				path: { period_no: periodNo },
				query: { ...(marketCode === undefined ? {} : { market_code: marketCode }) },
			},
		}),
	);
}

/** 彩池同步状态（票 43）：上次同步元信息与已采集期次数。 */
export function fetchPoolSyncStatus(): Promise<PoolSyncStatus> {
	return unwrap(client.GET("/api/v1/pool-sync/status"));
}

type PoolActuarialOptionalDefaults = "overdispersion_alpha" | "multiple" | "existing_group_gross";
type WithOptionalPoolDefaults<T extends Record<PoolActuarialOptionalDefaults, unknown>> = Omit<
	T,
	PoolActuarialOptionalDefaults
> &
	Partial<Pick<T, PoolActuarialOptionalDefaults>>;

type ColdVariantsInput = WithOptionalPoolDefaults<Schemas["ColdVariantsPayload"]>;
export type ColdVariants = Schemas["ColdVariantsView"];

/**
 * 搏冷变体生成（票 pool-v2/02）：基础票（缺省=各场最高概率）按 EV 增益
 * 贪心替换 1..N 处冷门；估值口径与期次详情一致。
 */
export function generateColdVariants(payload: ColdVariantsInput): Promise<ColdVariants> {
	return unwrap(
		client.POST("/api/v1/pool/cold-variants", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

type TargetPlanInput = WithOptionalPoolDefaults<Schemas["TargetPlanPayload"]>;
export type TargetPlan = Schemas["TargetPlanView"];

/**
 * 目标金额反推（票 pool-v2/03）：任9 贪心选场 + 冷替换抬派彩；
 * 估计口径不承诺目标达成（实际派彩随最终池变）。
 */
export function buildTargetPlan(payload: TargetPlanInput): Promise<TargetPlan> {
	return unwrap(
		client.POST("/api/v1/pool/target-plan", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

export type PoolSlipEvaluateInput = WithOptionalPoolDefaults<Schemas["PoolSlipEvaluatePayload"]>;
export type PoolActuarialValuation = Schemas["PoolActuarialValuation"];

/**
 * 传统足彩单式/复式整票精算估值（Ex-V4-9）：泊松/负二项分奖稀释、¥5M 封顶、
 * ttt14 精确二等奖、复式自稀释及同奖期计税组 20% 扣税。
 */
export function evaluatePoolSlipActuarial(payload: PoolSlipEvaluateInput): Promise<PoolActuarialValuation> {
	return unwrap(
		client.POST("/api/v1/pool/evaluate-slip", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

type PoolWheelOptionalDefaults =
	| PoolActuarialOptionalDefaults
	| "min_hamming_distance"
	| "hotpot_min_pre_tax_multiple"
	| "bankroll_reference"
	| "include_offensive_upset"
	| "seed";
export type PoolOptimizeWheelInput = Omit<Schemas["PoolOptimizeWheelPayload"], PoolWheelOptionalDefaults> &
	Partial<Pick<Schemas["PoolOptimizeWheelPayload"], PoolWheelOptionalDefaults>>;
export type PoolOptimizeWheelResult = Schemas["PoolOptimizeWheelView"];
export type MatchTacticalAnnotation = Schemas["MatchTacticalAnnotation"];

/**
 * 彩池排平 30 战术标注、任九 2,002 反拥挤选场与税后负二项缩水票包优化（Ticket 07 / Ex-E7）。
 */
export function optimizePoolWheel(payload: PoolOptimizeWheelInput): Promise<PoolOptimizeWheelResult> {
	return unwrap(
		client.POST("/api/v1/pool/optimize-wheel", {
			body: {
				overdispersion_alpha: 0,
				multiple: 1,
				existing_group_gross: 0,
				min_hamming_distance: 2,
				hotpot_min_pre_tax_multiple: 15,
				bankroll_reference: 10000,
				include_offensive_upset: false,
				seed: 20261231,
				...payload,
			},
		}),
	);
}

/** 触发一次彩池同步（票 43：源B 期次/对阵/人气；幂等）。 */
export function runPoolSync(): Promise<PoolSyncStatus> {
	return unwrap(client.POST("/api/v1/pool-sync/run"));
}

export type PoolStateImportInput = Schemas["PoolStateImportPayload"];
export type PoolStateImportResult = Schemas["PoolStateImportView"];

/** 录入官方彩池销量/滚存与奖级派彩奖金，并触发该期纸面池票自动核对结算（WC-10 / Ex-A9）。 */
export function importPoolState(payload: PoolStateImportInput): Promise<PoolStateImportResult> {
	return unwrap(client.POST("/api/v1/pool-states", { body: payload }));
}

export type PoolSlipCreateInput = Schemas["PoolSlipCreate"];

/**
 * 创建纸面池票（票 43 接线 + 票 01 玩法口径）：任9 = 9 场子集复式 /
 * ttt14 = 整体连乘；奖池型只纸面（调研红线——真金须用户单独裁决）。
 */
export function createPoolSlip(payload: PoolSlipCreateInput): Promise<Slip> {
	return unwrap(client.POST("/api/v1/pool-slips", { body: payload }));
}

export type PoolSlipPreviewInput = Schemas["PoolSlipPreviewRequest"];
export type PoolSlipPreview = Schemas["PoolSlipPreview"];

/** 复式组合预览（票 01）：注数/总金额来自后端单源（与落库同源），前端只消费。 */
export function previewPoolSlip(payload: PoolSlipPreviewInput): Promise<PoolSlipPreview> {
	return unwrap(client.POST("/api/v1/pool-slips/preview", { body: payload }));
}

// --- 票 14：证据面（证据卡/证据链/复核/盲评） ---

export type EvidenceSummary = Schemas["EvidenceSummaryView"];
export type EvidenceMatch = Schemas["EvidenceMatchView"];
export type TrackTriple = Schemas["TrackTripleView"];
export type IntelItem = Schemas["IntelItemView"];
export type FixtureEvidence = Schemas["FixtureEvidenceView"];
export type ReviewItem = Schemas["ReviewItemView"];
export type ReviewQueueItem = Schemas["ReviewQueueItemView"];
type VerdictInput = Schemas["VerdictPayload"];
export type BlindReviewInput = Schemas["BlindReviewPayload"];

/** 彩池期次证据卡汇总（V1 证据卡一 fetch 渲染整期）。 */
export function fetchPoolEvidenceSummary(periodNo: string, marketCode?: string): Promise<EvidenceSummary> {
	return unwrap(
		client.GET("/api/v1/pool/periods/{period_no}/evidence-summary", {
			params: {
				path: { period_no: periodNo },
				query: { ...(marketCode === undefined ? {} : { market_code: marketCode }) },
			},
		}),
	);
}

/** 场次证据链（三轨对照 + 情报时间线 + 复核状态）。 */
export function fetchFixtureEvidence(fixtureId: number): Promise<FixtureEvidence> {
	return unwrap(client.GET("/api/v1/fixtures/{fixture_id}/evidence", { params: { path: { fixture_id: fixtureId } } }));
}

/** 复核队列（open 项 + 对阵信息）。 */
export function fetchReviewQueue(): Promise<Schemas["ReviewQueueView"]> {
	return unwrap(client.GET("/api/v1/review/queue"));
}

/** 提交复核结论（三分类只进评测集；已裁决/不存在 404）。 */
export function submitReviewVerdict(itemId: number, payload: VerdictInput): Promise<Schemas["RecordedView"]> {
	return unwrap(
		client.POST("/api/v1/review/items/{item_id}/verdict", {
			params: { path: { item_id: itemId } },
			body: payload,
		}),
	);
}

/** 提交盲评（双周匿名二选一；同周期同场次幂等吸收）。 */
export function submitBlindReview(payload: BlindReviewInput): Promise<Schemas["RecordedView"]> {
	return unwrap(client.POST("/api/v1/blind-reviews", { body: payload }));
}

// --- Ticket 10: Ops Sentinel & append-only adjudication ---

export type OpsSentinel = Schemas["OpsSentinelView"];
export type AnchorMatrix = Schemas["AnchorMatrixView"];
export type IdentityLedgerWindow = Schemas["IdentityLedgerWindowView"];
export type AdjudicationQueue = Schemas["AdjudicationQueueView"];
export type AdjudicationQueueItem = Schemas["AdjudicationQueueItemView"];
export type AdjudicationRecord = Schemas["AdjudicationRecordView"];
export type AdjudicationCreateInput = Schemas["AdjudicationCreateRequest"];
export type TestAlertResult = Schemas["TestAlertResponse"];

export function fetchOpsSentinel(): Promise<OpsSentinel> {
	return unwrap(client.GET("/api/v1/ops/sentinel"));
}

export function fetchOpsAnchors(days = 3): Promise<AnchorMatrix> {
	return unwrap(client.GET("/api/v1/ops/anchors", { params: { query: { days } } }));
}

export function fetchOpsIdentityLedger(days = 14): Promise<IdentityLedgerWindow> {
	return unwrap(client.GET("/api/v1/ops/identity/ledger", { params: { query: { days } } }));
}

export function fetchOpsAdjudications(limit = 100): Promise<AdjudicationQueue> {
	return unwrap(client.GET("/api/v1/ops/adjudications", { params: { query: { limit } } }));
}

export function createOpsAdjudication(payload: AdjudicationCreateInput): Promise<AdjudicationRecord> {
	return unwrap(client.POST("/api/v1/ops/adjudications", { body: payload }));
}

export type OpsRecoveryResult = Schemas["OpsRecoveryResultView"];
export type OpsRecoveryAction = OpsRecoveryResult["action"];
export type AnchorBookColumn = Schemas["AnchorBookColumnView"];

export function triggerOpsTestAlert(dryRun = false): Promise<TestAlertResult> {
	return unwrap(client.POST("/api/v1/ops/alerts/test", { body: { dry_run: dryRun } }));
}

/** 触发加锁幂等的哨兵台手动恢复动作（在飞冲突时返回 status="already_running", coalesced=true，WC-09 / Ex-A8）。 */
export function triggerOpsRecovery(action: OpsRecoveryAction): Promise<OpsRecoveryResult> {
	return unwrap(client.POST("/api/v1/ops/recover/{action}", { params: { path: { action } } }));
}

// --- Ticket 11: Tax cliff, Baker-McHale portfolio Kelly & execution receipts ---

export type SelectionValuation = Schemas["Selection"];
export type PricedSelection = Schemas["CanonicalSelectionValuation"];
export type LegRef = Schemas["LegRef"];
export type TicketValuation = Schemas["Joint"];
export function quoteTicket(payload: Schemas["TicketQuoteRequest"]): Promise<TicketValuation> {
	return unwrap(client.POST("/api/v1/bets/ticket-valuation", { body: payload }));
}

export type TaxCliffRequest = Schemas["TaxCliffRequest"];
export type TaxCliffEvaluation = Schemas["TaxCliffEvaluation"];
export type TaxGroupExposure = Schemas["TaxGroupExposureView"];
export type TaxGroupBucket = Schemas["TaxGroupBucketView"];
export type OpenLiveTaxBet = Schemas["OpenLiveTaxBetView"];
export type PortfolioKellyRequest = Schemas["PortfolioKellyRequest"];
export type PortfolioKellyResponse = Schemas["PortfolioKellyResponse"];
export type ExecutionReceipt = Schemas["BetExecutionReceiptView"];
export type ExecutionReceiptCreateInput = Schemas["ExecutionReceiptCreate"];

export function evaluateTaxCliff(payload: TaxCliffRequest): Promise<TaxCliffEvaluation> {
	return unwrap(client.POST("/api/v1/tax-cliff/evaluate", { body: payload }));
}

export function fetchTaxGroupExposure(): Promise<TaxGroupExposure> {
	return unwrap(client.GET("/api/v1/bets/tax-group-exposure"));
}

export function recommendPortfolioKelly(payload: PortfolioKellyRequest): Promise<PortfolioKellyResponse> {
	return unwrap(client.POST("/api/v1/portfolio-kelly/recommend", { body: payload }));
}

export function fetchExecutionReceipts(): Promise<ExecutionReceipt[]> {
	return unwrap(client.GET("/api/v1/bets/execution-receipts"));
}

export function recordExecutionReceipt(betId: number, payload: ExecutionReceiptCreateInput): Promise<ExecutionReceipt> {
	return unwrap(
		client.POST("/api/v1/bets/{bet_id}/execution-receipt", {
			params: { path: { bet_id: betId } },
			body: payload,
		}),
	);
}

// --- Ticket 17 / MD-05 / MD-08: Polymarket synthesis & companion leg recommender ---

export type PolymarketShadowMarket = Schemas["PolymarketShadowMarketView"];
export type PolymarketFixtureSynthesis = Schemas["PolymarketFixtureSynthesisView"];
export type CompanionLegsRequest = Schemas["CompanionLegsRequest"];
export type CompanionLegsResponse = Schemas["CompanionLegsResponse"];
export type CompanionLegCandidate = Schemas["CompanionLegCandidateView"];

export function fetchPolymarketShadow(fixtureId?: number, asOf?: string): Promise<PolymarketShadowMarket[]> {
	return unwrap(
		client.GET("/api/v1/polymarket/shadow", {
			params: {
				query: {
					...(fixtureId === undefined ? {} : { fixture_id: fixtureId }),
					...(asOf ? { as_of: asOf } : {}),
				},
			},
		}),
	);
}

export function recommendCompanionLegs(payload: CompanionLegsRequest): Promise<CompanionLegsResponse> {
	return unwrap(client.POST("/api/v1/bets/companion-legs", { body: payload }));
}

// --- PEVE-05 / Ex-E5: Cross-pool dominance & global 2x1 parlay optimization ---

export type ParlayOptimizeRequest = Schemas["ParlayOptimizeRequest"];
export type ParlayOptimizeResponse = Schemas["ParlayOptimizeResponse"];
export type MatchedParlay = Schemas["MatchedParlayView"];
export type CrossPoolDominance = Schemas["CrossPoolDominanceView"];
export type SyntheticSplitLeg = Schemas["SyntheticSplitLegView"];

export function optimizeParlays(payload: ParlayOptimizeRequest): Promise<ParlayOptimizeResponse> {
	return unwrap(client.POST("/api/v1/bets/parlay-optimize", { body: payload }));
}

// --- PEVE-10 / Ex-E10: Three-venue routing & Maker/Taker Markout lab ---

export type ThreeVenueRouting = Schemas["ThreeVenueRoutingView"];
export type JingcaiRoutingCard = Schemas["JingcaiRoutingCardView"];
export type PoolRoutingCard = Schemas["PoolRoutingCardView"];
export type PolymarketRoutingCard = Schemas["PolymarketRoutingCardView"];
export type PolymarketMarkoutLab = Schemas["PolymarketMarkoutLabResponse"];
export type PolymarketModeMarkoutSummary = Schemas["PolymarketModeMarkoutSummaryView"];
export type PolymarketMarkoutFill = Schemas["PolymarketMarkoutFillView"];
export type PolymarketAutoPull = Schemas["PolymarketAutoPullView"];

export function fetchFixtureVenueRouting(fixtureId: number, asOf?: string): Promise<ThreeVenueRouting> {
	return unwrap(
		client.GET("/api/v1/fixtures/{fixture_id}/venue-routing", {
			params: {
				path: { fixture_id: fixtureId },
				query: { ...(asOf ? { as_of: asOf } : {}) },
			},
		}),
	);
}

export function fetchPolymarketMarkoutLab(params?: {
	marketId?: string | undefined;
	fixtureId?: number | undefined;
	asOf?: string | undefined;
	cancelLatencySeconds?: number | undefined;
	reactionDelaySeconds?: number | undefined;
	orderSizeUsdc?: number | undefined;
}): Promise<PolymarketMarkoutLab> {
	return unwrap(
		client.GET("/api/v1/polymarket/markout-lab", {
			params: {
				query: {
					...(params?.marketId ? { market_id: params.marketId } : {}),
					...(params?.fixtureId === undefined ? {} : { fixture_id: params.fixtureId }),
					...(params?.asOf ? { as_of: params.asOf } : {}),
					...(params?.cancelLatencySeconds === undefined
						? {}
						: { cancel_latency_seconds: params.cancelLatencySeconds }),
					...(params?.reactionDelaySeconds === undefined
						? {}
						: { reaction_delay_seconds: params.reactionDelaySeconds }),
					...(params?.orderSizeUsdc === undefined ? {} : { order_size_usdc: params.orderSizeUsdc }),
				},
			},
		}),
	);
}
