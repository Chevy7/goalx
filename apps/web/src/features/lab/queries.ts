import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	AccuracyReport,
	BacktestRun,
	PolymarketMarkoutLab,
	PricingKernelHealth,
	StrategyPromoteInput,
	StrategyPromoteResult,
	ValidationProgress,
} from "../../api/types";
import {
	accuracyKey,
	backtestRunsKey,
	polymarketMarkoutLabKey,
	pricingKernelHealthKey,
	validationProgressKey,
} from "../../lib/query-keys";

export function fetchPricingKernelHealth(): Promise<PricingKernelHealth> {
	return unwrap(client.GET("/api/v1/validation/kernel-health"));
}

export function pricingKernelHealthQueryOptions(params?: { staleTime?: number | undefined }) {
	return queryOptions({
		queryKey: pricingKernelHealthKey,
		queryFn: fetchPricingKernelHealth,
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

export function fetchValidationProgress(): Promise<ValidationProgress> {
	return unwrap(client.GET("/api/v1/validation/progress"));
}

export function validationProgressQueryOptions(params?: { staleTime?: number | undefined }) {
	return queryOptions({
		queryKey: validationProgressKey,
		queryFn: fetchValidationProgress,
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

export function promoteStrategyVersion(payload: StrategyPromoteInput): Promise<StrategyPromoteResult> {
	return unwrap(client.POST("/api/v1/validation/promote", { body: payload }));
}

export function fetchAccuracyReport(): Promise<AccuracyReport> {
	return unwrap(client.GET("/api/v1/accuracy/report"));
}

export function accuracyReportQueryOptions() {
	return queryOptions({
		queryKey: accuracyKey,
		queryFn: fetchAccuracyReport,
	});
}

export function fetchBacktestRuns(): Promise<BacktestRun[]> {
	return unwrap(client.GET("/api/v1/backtest/runs"));
}

export function backtestRunsQueryOptions() {
	return queryOptions({
		queryKey: backtestRunsKey,
		queryFn: fetchBacktestRuns,
	});
}

export interface PolymarketMarkoutLabParams {
	marketId?: string | undefined;
	fixtureId?: number | undefined;
	asOf?: string | undefined;
	cancelLatencySeconds?: number | undefined;
	reactionDelaySeconds?: number | undefined;
	orderSizeUsdc?: number | undefined;
}

export function fetchPolymarketMarkoutLab(params?: PolymarketMarkoutLabParams): Promise<PolymarketMarkoutLab> {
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

export function polymarketMarkoutLabQueryOptions(
	params?: PolymarketMarkoutLabParams & { enabled?: boolean | undefined },
) {
	return queryOptions({
		queryKey: polymarketMarkoutLabKey(params),
		queryFn: () => fetchPolymarketMarkoutLab(params),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}
