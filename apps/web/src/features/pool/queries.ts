import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	ColdVariants,
	ColdVariantsInput,
	PoolActuarialValuation,
	PoolOptimizeWheelInput,
	PoolOptimizeWheelResult,
	PoolPeriod,
	PoolPeriodDetail,
	PoolPeriodsParams,
	PoolSlipEvaluateInput,
	PoolStateImportInput,
	PoolStateImportResult,
	PoolSyncStatus,
	TargetPlan,
	TargetPlanInput,
} from "../../api/types";
import { poolPeriodDetailKeyFor, poolPeriodsKeyFor, poolSyncStatusKey } from "../../lib/query-keys";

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

export function poolPeriodsQueryOptions(params?: {
	marketCode?: string | undefined;
	limit?: number | undefined;
	offset?: number | undefined;
	status?: "on_sale" | "finished" | "unknown" | undefined;
	summaryOnly?: boolean | undefined;
	q?: string | undefined;
	staleTime?: number | undefined;
	enabled?: boolean | undefined;
	retry?: boolean | number | undefined;
}) {
	const marketCode = params?.marketCode ?? "ttt14";
	return queryOptions({
		queryKey: poolPeriodsKeyFor(marketCode, {
			limit: params?.limit,
			offset: params?.offset,
			status: params?.status,
			q: params?.q,
			summaryOnly: params?.summaryOnly,
		}),
		queryFn: () =>
			fetchPoolPeriods({
				market_code: marketCode,
				limit: params?.limit,
				offset: params?.offset,
				status: params?.status,
				summary_only: params?.summaryOnly,
				q: params?.q,
			}),
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params?.retry === undefined ? {} : { retry: params.retry }),
	});
}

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

export function poolPeriodDetailQueryOptions(params: {
	periodNo: string;
	marketCode?: string | undefined;
	enabled?: boolean | undefined;
}) {
	const marketCode = params.marketCode ?? "ttt14";
	return queryOptions({
		queryKey: poolPeriodDetailKeyFor(marketCode, params.periodNo),
		queryFn: () => fetchPoolPeriodDetail(params.periodNo, marketCode),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function fetchPoolSyncStatus(): Promise<PoolSyncStatus> {
	return unwrap(client.GET("/api/v1/pool-sync/status"));
}

export function poolSyncStatusQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: poolSyncStatusKey,
		queryFn: fetchPoolSyncStatus,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function generateColdVariants(payload: ColdVariantsInput): Promise<ColdVariants> {
	return unwrap(
		client.POST("/api/v1/pool/cold-variants", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

export function buildTargetPlan(payload: TargetPlanInput): Promise<TargetPlan> {
	return unwrap(
		client.POST("/api/v1/pool/target-plan", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

export function evaluatePoolSlipActuarial(payload: PoolSlipEvaluateInput): Promise<PoolActuarialValuation> {
	return unwrap(
		client.POST("/api/v1/pool/evaluate-slip", {
			body: { overdispersion_alpha: 0, multiple: 1, existing_group_gross: 0, ...payload },
		}),
	);
}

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

export function runPoolSync(): Promise<PoolSyncStatus> {
	return unwrap(client.POST("/api/v1/pool-sync/run"));
}

export function importPoolState(payload: PoolStateImportInput): Promise<PoolStateImportResult> {
	return unwrap(client.POST("/api/v1/pool-states", { body: payload }));
}
