import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	Bankroll,
	Bet,
	BetCreateInput,
	BetsHistoryPage,
	BetsHistoryParams,
	BetsSummary,
	BetsSummaryFilters,
	CompanionLegsRequest,
	CompanionLegsResponse,
	CostEntry,
	CostEntryCreateInput,
	CostSummary,
	DepositCreated,
	DepositInput,
	ExecutionReceipt,
	ExecutionReceiptCreateInput,
	FixtureResearch,
	PaperAccount,
	ParlayOptimizeRequest,
	ParlayOptimizeResponse,
	PoolSlipCreateInput,
	PoolSlipPreview,
	PoolSlipPreviewInput,
	PortfolioKellyRequest,
	PortfolioKellyResponse,
	Slip,
	SlipCreateInput,
	StakeAdvice,
	StakeAdviceInput,
	TaxCliffEvaluation,
	TaxCliffRequest,
	TaxGroupExposure,
	TicketQuotePayload,
	TicketValuation,
	WithdrawalInput,
} from "../../api/types";
import {
	bankrollKey,
	betsHistoryKey,
	betsListKey,
	betsSummaryFilteredKey,
	companionLegsKey,
	costsKey,
	executionReceiptsKey,
	openBetsKey,
	paperAccountKey,
	parlayOptimizeKey,
	poolSlipPreviewKey,
	portfolioKellyKey,
	slipsKey,
	stakeAdviceKey,
	taxCliffKey,
	taxGroupExposureKey,
} from "../../lib/query-keys";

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

export function fetchBets(params?: { mode?: "paper" | "live"; only_open?: boolean }): Promise<Bet[]> {
	return unwrap(
		client.GET("/api/v1/bets", {
			params: { query: { mode: params?.mode ?? null, only_open: params?.only_open ?? false } },
		}),
	);
}

export function betsQueryOptions(params?: {
	mode?: "paper" | "live" | undefined;
	onlyOpen?: boolean | undefined;
	enabled?: boolean | undefined;
}) {
	const key = params?.onlyOpen ? openBetsKey : betsListKey(params?.mode);
	return queryOptions({
		queryKey: key,
		queryFn: () =>
			fetchBets({
				...(params?.mode ? { mode: params.mode } : {}),
				...(params?.onlyOpen === undefined ? {} : { only_open: params.onlyOpen }),
			}),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function fetchBetsSummary(filters?: BetsSummaryFilters): Promise<BetsSummary> {
	return unwrap(client.GET("/api/v1/bets/summary", { params: { query: buildBetsFilterQuery(filters) } }));
}

export function betsSummaryQueryOptions(params?: {
	filters?: BetsSummaryFilters | undefined;
	enabled?: boolean | undefined;
	keepPreviousData?: boolean | undefined;
}) {
	return queryOptions({
		queryKey: betsSummaryFilteredKey(params?.filters as Record<string, unknown> | undefined),
		queryFn: () => fetchBetsSummary(params?.filters),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params?.keepPreviousData ? { placeholderData: (prev: BetsSummary | undefined) => prev } : {}),
	});
}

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

export function betsHistoryQueryOptions(
	params: BetsHistoryParams & { enabled?: boolean | undefined; keepPreviousData?: boolean | undefined },
) {
	const { enabled, keepPreviousData, ...query } = params;
	return queryOptions({
		queryKey: betsHistoryKey(query as Record<string, unknown>),
		queryFn: () => fetchBetsHistory(query),
		...(enabled === undefined ? {} : { enabled }),
		...(keepPreviousData ? { placeholderData: (prev: BetsHistoryPage | undefined) => prev } : {}),
	});
}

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

export function fetchStakeAdvice(payload: StakeAdviceInput): Promise<StakeAdvice> {
	return unwrap(client.POST("/api/v1/stake-advice", { body: payload }));
}

export function stakeAdviceQueryOptions(params: { payload: StakeAdviceInput; enabled?: boolean | undefined }) {
	const { payload } = params;
	return queryOptions({
		queryKey: stakeAdviceKey({
			mode: payload.mode,
			bankroll: payload.bankroll,
			ev: payload.ev ?? null,
			odds: payload.odds,
			cap: payload.cap_fraction ?? 0.05,
			...(payload.tax_group !== undefined && payload.tax_group !== null ? { tax_group: payload.tax_group } : {}),
			...(payload.p_hat !== undefined && payload.p_hat !== null ? { p_hat: payload.p_hat } : {}),
			...(payload.sigma_p !== undefined && payload.sigma_p !== null ? { sigma_p: payload.sigma_p } : {}),
			...(payload.same_group_existing_prize !== undefined && payload.same_group_existing_prize !== null
				? { same_group_existing_prize: payload.same_group_existing_prize }
				: {}),
			...(payload.shrinkage_factor !== undefined && payload.shrinkage_factor !== null
				? { shrinkage_factor: payload.shrinkage_factor }
				: {}),
		}),
		queryFn: () => fetchStakeAdvice(payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function fetchSlips(): Promise<Slip[]> {
	return unwrap(client.GET("/api/v1/bet-slips"));
}

export function slipsQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: slipsKey,
		queryFn: fetchSlips,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function recordPurchase(payload: SlipCreateInput): Promise<Slip> {
	return unwrap(client.POST("/api/v1/bet-slips", { body: payload }));
}

export function fetchCostSummary(since?: string): Promise<CostSummary> {
	return unwrap(
		client.GET("/api/v1/costs/summary", {
			params: { query: since === undefined ? {} : { since } },
		}),
	);
}

export function costSummaryQueryOptions(params?: { since?: string | undefined; enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: params?.since ? ([...costsKey, params.since] as const) : costsKey,
		queryFn: () => fetchCostSummary(params?.since),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function createCostEntry(payload: CostEntryCreateInput): Promise<CostEntry> {
	return unwrap(client.POST("/api/v1/costs", { body: payload }));
}

export function fetchBankroll(): Promise<Bankroll> {
	return unwrap(client.GET("/api/v1/bankroll"));
}

export function bankrollQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: bankrollKey,
		queryFn: fetchBankroll,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function fetchPaperAccount(): Promise<PaperAccount> {
	return unwrap(client.GET("/api/v1/paper-account"));
}

export function paperAccountQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: paperAccountKey,
		queryFn: fetchPaperAccount,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function createDeposit(payload: DepositInput): Promise<DepositCreated> {
	return unwrap(client.POST("/api/v1/bankroll/deposits", { body: payload }));
}

export function createWithdrawal(payload: WithdrawalInput): Promise<DepositCreated> {
	return unwrap(client.POST("/api/v1/bankroll/withdrawals", { body: payload }));
}

export function quoteTicket(payload: TicketQuotePayload): Promise<TicketValuation> {
	return unwrap(client.POST("/api/v1/bets/ticket-valuation", { body: payload }));
}

export function evaluateTaxCliff(payload: TaxCliffRequest): Promise<TaxCliffEvaluation> {
	return unwrap(client.POST("/api/v1/tax-cliff/evaluate", { body: payload }));
}

export function taxCliffQueryOptions(params: {
	payload: TaxCliffRequest;
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: taxCliffKey({
			leg_odds: params.payload.leg_odds,
			stake: params.payload.stake,
			...(params.payload.same_group_existing_prize !== undefined
				? { same_group_existing_prize: params.payload.same_group_existing_prize }
				: {}),
			...(params.payload.conservative_prob !== undefined
				? { conservative_prob: params.payload.conservative_prob }
				: {}),
		}),
		queryFn: () => evaluateTaxCliff(params.payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

export function fetchTaxGroupExposure(): Promise<TaxGroupExposure> {
	return unwrap(client.GET("/api/v1/bets/tax-group-exposure"));
}

export function taxGroupExposureQueryOptions(params?: {
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: taxGroupExposureKey,
		queryFn: fetchTaxGroupExposure,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

export function recommendPortfolioKelly(payload: PortfolioKellyRequest): Promise<PortfolioKellyResponse> {
	return unwrap(client.POST("/api/v1/portfolio-kelly/recommend", { body: payload }));
}

export function portfolioKellyQueryOptions(params: {
	signature: string;
	payload: PortfolioKellyRequest;
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
	retry?: boolean | number | undefined;
}) {
	return queryOptions({
		queryKey: portfolioKellyKey(params.signature),
		queryFn: () => recommendPortfolioKelly(params.payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params.retry === undefined ? {} : { retry: params.retry }),
	});
}

export function fetchExecutionReceipts(): Promise<ExecutionReceipt[]> {
	return unwrap(client.GET("/api/v1/bets/execution-receipts"));
}

export function executionReceiptsQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: executionReceiptsKey,
		queryFn: fetchExecutionReceipts,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function recordExecutionReceipt(betId: number, payload: ExecutionReceiptCreateInput): Promise<ExecutionReceipt> {
	return unwrap(
		client.POST("/api/v1/bets/{bet_id}/execution-receipt", {
			params: { path: { bet_id: betId } },
			body: payload,
		}),
	);
}

export function recommendCompanionLegs(payload: CompanionLegsRequest): Promise<CompanionLegsResponse> {
	return unwrap(client.POST("/api/v1/bets/companion-legs", { body: payload }));
}

export function companionLegsQueryOptions(params: {
	signature: string;
	payload: CompanionLegsRequest;
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: companionLegsKey(params.signature),
		queryFn: () => recommendCompanionLegs(params.payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

export function optimizeParlays(payload: ParlayOptimizeRequest): Promise<ParlayOptimizeResponse> {
	return unwrap(client.POST("/api/v1/bets/parlay-optimize", { body: payload }));
}

export function parlayOptimizeQueryOptions(params: {
	signature: string;
	payload: ParlayOptimizeRequest;
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
	retry?: boolean | number | undefined;
}) {
	return queryOptions({
		queryKey: parlayOptimizeKey(params.signature),
		queryFn: () => optimizeParlays(params.payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params.retry === undefined ? {} : { retry: params.retry }),
	});
}

export function createPoolSlip(payload: PoolSlipCreateInput): Promise<Slip> {
	return unwrap(client.POST("/api/v1/pool-slips", { body: payload }));
}

export function previewPoolSlip(payload: PoolSlipPreviewInput): Promise<PoolSlipPreview> {
	return unwrap(client.POST("/api/v1/pool-slips/preview", { body: payload }));
}

export function poolSlipPreviewQueryOptions(params: {
	marketCode: string;
	periodNo: string | undefined;
	picksSignature: string;
	payload: PoolSlipPreviewInput;
	enabled?: boolean | undefined;
	keepPreviousData?: boolean | undefined;
}) {
	return queryOptions({
		queryKey: poolSlipPreviewKey(params.marketCode, params.periodNo, params.picksSignature),
		queryFn: () => previewPoolSlip(params.payload),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.keepPreviousData ? { placeholderData: (prev: PoolSlipPreview | undefined) => prev } : {}),
	});
}

export function fetchFixtureResearchForSlip(fixtureId: number): Promise<FixtureResearch> {
	return unwrap(
		client.GET("/api/v1/fixtures/{fixture_id}/research", {
			params: { path: { fixture_id: fixtureId }, query: {} },
		}),
	);
}
