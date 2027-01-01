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
export type FixtureNote = Schemas["FixtureNoteView"];
export type FixtureNoteCreateInput = Schemas["FixtureNoteCreate"];
export type PaperAccount = Schemas["PaperAccountView"];
export type StrategyFace = Schemas["StrategyFaceView"];
export type AccuracyReport = Schemas["AccuracyReportView"];
export type StrategyPromoteInput = Schemas["StrategyPromoteRequest"];
export type StrategyPromoteResult = Schemas["StrategyPromoteResultView"];
export type StrategyLifecycleItem = Schemas["StrategyLifecycleItemView"];
export type CircuitBreaker = Schemas["CircuitBreakerView"];
export type PricingKernelHealth = Schemas["PricingKernelHealthView"];
export type KernelMarketHealth = Schemas["KernelMarketHealthView"];
export type SalesVolumePrior = Schemas["SalesVolumePriorView"];
export type PoolPeriod = Schemas["PoolPeriodView"];
export type PoolPeriodDetail = Schemas["PoolPeriodDetailView"];
export type PoolMatch = Schemas["PoolMatchView"];
export type PoolSelection = Schemas["PoolSelectionView"];
export type PoolSyncStatus = Schemas["PoolSyncStatusView"];
export type ColdVariants = Schemas["ColdVariantsView"];
export type TargetPlan = Schemas["TargetPlanView"];
export type PoolActuarialValuation = Schemas["PoolActuarialValuation"];
export type PoolOptimizeWheelResult = Schemas["PoolOptimizeWheelView"];
export type MatchTacticalAnnotation = Schemas["MatchTacticalAnnotation"];
export type PoolStateImportInput = Schemas["PoolStateImportPayload"];
export type PoolStateImportResult = Schemas["PoolStateImportView"];
export type PoolSlipCreateInput = Schemas["PoolSlipCreate"];
export type PoolSlipPreviewInput = Schemas["PoolSlipPreviewRequest"];
export type PoolSlipPreview = Schemas["PoolSlipPreview"];
export type EvidenceSummary = Schemas["EvidenceSummaryView"];
export type EvidenceMatch = Schemas["EvidenceMatchView"];
export type TrackTriple = Schemas["TrackTripleView"];
export type IntelItem = Schemas["IntelItemView"];
export type FixtureEvidence = Schemas["FixtureEvidenceView"];
export type ReviewItem = Schemas["ReviewItemView"];
export type ReviewQueueItem = Schemas["ReviewQueueItemView"];
export type ReviewQueue = Schemas["ReviewQueueView"];
export type RecordedResult = Schemas["RecordedView"];
export type VerdictInput = Schemas["VerdictPayload"];
export type BlindReviewInput = Schemas["BlindReviewPayload"];
export type OpsSentinel = Schemas["OpsSentinelView"];
export type AnchorMatrix = Schemas["AnchorMatrixView"];
export type IdentityLedgerWindow = Schemas["IdentityLedgerWindowView"];
export type AdjudicationQueue = Schemas["AdjudicationQueueView"];
export type AdjudicationQueueItem = Schemas["AdjudicationQueueItemView"];
export type AdjudicationRecord = Schemas["AdjudicationRecordView"];
export type AdjudicationCreateInput = Schemas["AdjudicationCreateRequest"];
export type TestAlertResult = Schemas["TestAlertResponse"];
export type OpsRecoveryResult = Schemas["OpsRecoveryResultView"];
export type OpsRecoveryAction = OpsRecoveryResult["action"];
export type AnchorBookColumn = Schemas["AnchorBookColumnView"];
export type SelectionValuation = Schemas["Selection"];
export type PricedSelection = Schemas["CanonicalSelectionValuation"];
export type LegRef = Schemas["LegRef"];
export type TicketValuation = Schemas["Joint"];
export type TicketQuotePayload = Schemas["TicketQuoteRequest"];
export type TaxCliffRequest = Schemas["TaxCliffRequest"];
export type TaxCliffEvaluation = Schemas["TaxCliffEvaluation"];
export type TaxGroupExposure = Schemas["TaxGroupExposureView"];
export type TaxGroupBucket = Schemas["TaxGroupBucketView"];
export type OpenLiveTaxBet = Schemas["OpenLiveTaxBetView"];
export type PortfolioKellyRequest = Schemas["PortfolioKellyRequest"];
export type PortfolioKellyResponse = Schemas["PortfolioKellyResponse"];
export type ExecutionReceipt = Schemas["BetExecutionReceiptView"];
export type ExecutionReceiptCreateInput = Schemas["ExecutionReceiptCreate"];
export type PolymarketShadowMarket = Schemas["PolymarketShadowMarketView"];
export type PolymarketFixtureSynthesis = Schemas["PolymarketFixtureSynthesisView"];
export type CompanionLegsRequest = Schemas["CompanionLegsRequest"];
export type CompanionLegsResponse = Schemas["CompanionLegsResponse"];
export type CompanionLegCandidate = Schemas["CompanionLegCandidateView"];
export type ParlayOptimizeRequest = Schemas["ParlayOptimizeRequest"];
export type ParlayOptimizeResponse = Schemas["ParlayOptimizeResponse"];
export type MatchedParlay = Schemas["MatchedParlayView"];
export type CrossPoolDominance = Schemas["CrossPoolDominanceView"];
export type SyntheticSplitLeg = Schemas["SyntheticSplitLegView"];
export type ThreeVenueRouting = Schemas["ThreeVenueRoutingView"];
export type JingcaiRoutingCard = Schemas["JingcaiRoutingCardView"];
export type PoolRoutingCard = Schemas["PoolRoutingCardView"];
export type PolymarketRoutingCard = Schemas["PolymarketRoutingCardView"];
export type PolymarketMarkoutLab = Schemas["PolymarketMarkoutLabResponse"];
export type PolymarketModeMarkoutSummary = Schemas["PolymarketModeMarkoutSummaryView"];
export type PolymarketMarkoutFill = Schemas["PolymarketMarkoutFillView"];
export type PolymarketAutoPull = Schemas["PolymarketAutoPullView"];

type PoolActuarialOptionalDefaults = "overdispersion_alpha" | "multiple" | "existing_group_gross";
type WithOptionalPoolDefaults<T extends Record<PoolActuarialOptionalDefaults, unknown>> = Omit<
	T,
	PoolActuarialOptionalDefaults
> &
	Partial<Pick<T, PoolActuarialOptionalDefaults>>;

export type ColdVariantsInput = WithOptionalPoolDefaults<Schemas["ColdVariantsPayload"]>;
export type TargetPlanInput = WithOptionalPoolDefaults<Schemas["TargetPlanPayload"]>;
export type PoolSlipEvaluateInput = WithOptionalPoolDefaults<Schemas["PoolSlipEvaluatePayload"]>;

type PoolWheelOptionalDefaults =
	| PoolActuarialOptionalDefaults
	| "min_hamming_distance"
	| "hotpot_min_pre_tax_multiple"
	| "bankroll_reference"
	| "include_offensive_upset"
	| "seed";
export type PoolOptimizeWheelInput = Omit<Schemas["PoolOptimizeWheelPayload"], PoolWheelOptionalDefaults> &
	Partial<Pick<Schemas["PoolOptimizeWheelPayload"], PoolWheelOptionalDefaults>>;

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

export interface PoolPeriodsParams {
	market_code?: string | undefined;
	limit?: number | undefined;
	offset?: number | undefined;
	status?: "on_sale" | "finished" | "unknown" | undefined;
	summary_only?: boolean | undefined;
	q?: string | undefined;
}
