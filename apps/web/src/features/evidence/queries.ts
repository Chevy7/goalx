import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	BlindReviewInput,
	EvidenceSummary,
	FixtureEvidence,
	RecordedResult,
	ReviewQueue,
	VerdictInput,
} from "../../api/types";
import { fixtureEvidenceKey, poolEvidenceSummaryKey, reviewQueueKey } from "../../lib/query-keys";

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

export function poolEvidenceSummaryQueryOptions(params: {
	periodNo: string;
	marketCode?: string | undefined;
	enabled?: boolean | undefined;
	retry?: boolean | number | undefined;
}) {
	return queryOptions({
		queryKey: poolEvidenceSummaryKey(params.periodNo),
		queryFn: () => fetchPoolEvidenceSummary(params.periodNo, params.marketCode),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.retry === undefined ? {} : { retry: params.retry }),
	});
}

export function fetchFixtureEvidence(fixtureId: number): Promise<FixtureEvidence> {
	return unwrap(client.GET("/api/v1/fixtures/{fixture_id}/evidence", { params: { path: { fixture_id: fixtureId } } }));
}

export function fixtureEvidenceQueryOptions(params: {
	fixtureId: number | null;
	enabled?: boolean | undefined;
	retry?: boolean | number | undefined;
}) {
	return queryOptions({
		queryKey: fixtureEvidenceKey(params.fixtureId),
		queryFn: () => {
			if (params.fixtureId === null) return Promise.reject(new Error("missing fixtureId"));
			return fetchFixtureEvidence(params.fixtureId);
		},
		enabled: (params.enabled ?? true) && params.fixtureId !== null,
		...(params.retry === undefined ? {} : { retry: params.retry }),
	});
}

export function fetchReviewQueue(): Promise<ReviewQueue> {
	return unwrap(client.GET("/api/v1/review/queue"));
}

export function reviewQueueQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: reviewQueueKey,
		queryFn: fetchReviewQueue,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function submitReviewVerdict(itemId: number, payload: VerdictInput): Promise<RecordedResult> {
	return unwrap(
		client.POST("/api/v1/review/items/{item_id}/verdict", {
			params: { path: { item_id: itemId } },
			body: payload,
		}),
	);
}

export function submitBlindReview(payload: BlindReviewInput): Promise<RecordedResult> {
	return unwrap(client.POST("/api/v1/blind-reviews", { body: payload }));
}
