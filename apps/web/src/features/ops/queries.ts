import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	AdjudicationCreateInput,
	AdjudicationQueue,
	AdjudicationRecord,
	AnchorMatrix,
	DrawResultImportInput,
	DrawResultPreview,
	DrawResultView,
	DrawSyncStatus,
	IdentityLedgerWindow,
	OpsRecoveryAction,
	OpsRecoveryResult,
	OpsSentinel,
	PendingDrawFixture,
	SettlementRun,
	TestAlertResult,
} from "../../api/types";
import {
	drawResultsKey,
	drawSyncKey,
	opsAdjudicationsKey,
	opsAnchorsKey,
	opsIdentityLedgerKey,
	opsSentinelKey,
	pendingDrawFixturesKey,
} from "../../lib/query-keys";

export function fetchOpsSentinel(): Promise<OpsSentinel> {
	return unwrap(client.GET("/api/v1/ops/sentinel"));
}

export function opsSentinelQueryOptions(params?: {
	refetchInterval?: number | false | undefined;
	staleTime?: number | undefined;
	retry?: boolean | number | undefined;
}) {
	return queryOptions({
		queryKey: opsSentinelKey,
		queryFn: fetchOpsSentinel,
		...(params?.refetchInterval === undefined ? {} : { refetchInterval: params.refetchInterval }),
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params?.retry === undefined ? {} : { retry: params.retry }),
	});
}

export function fetchOpsAnchors(days = 3): Promise<AnchorMatrix> {
	return unwrap(client.GET("/api/v1/ops/anchors", { params: { query: { days } } }));
}

export function opsAnchorsQueryOptions(days = 3) {
	return queryOptions({
		queryKey: [...opsAnchorsKey, days] as const,
		queryFn: () => fetchOpsAnchors(days),
	});
}

export function fetchOpsIdentityLedger(days = 14): Promise<IdentityLedgerWindow> {
	return unwrap(client.GET("/api/v1/ops/identity/ledger", { params: { query: { days } } }));
}

export function opsIdentityLedgerQueryOptions(days = 14) {
	return queryOptions({
		queryKey: [...opsIdentityLedgerKey, days] as const,
		queryFn: () => fetchOpsIdentityLedger(days),
	});
}

export function fetchOpsAdjudications(limit = 100): Promise<AdjudicationQueue> {
	return unwrap(client.GET("/api/v1/ops/adjudications", { params: { query: { limit } } }));
}

export function opsAdjudicationsQueryOptions(limit = 100) {
	return queryOptions({
		queryKey: [...opsAdjudicationsKey, limit] as const,
		queryFn: () => fetchOpsAdjudications(limit),
	});
}

export function createOpsAdjudication(payload: AdjudicationCreateInput): Promise<AdjudicationRecord> {
	return unwrap(client.POST("/api/v1/ops/adjudications", { body: payload }));
}

export function triggerOpsTestAlert(dryRun = false): Promise<TestAlertResult> {
	return unwrap(client.POST("/api/v1/ops/alerts/test", { body: { dry_run: dryRun } }));
}

export function triggerOpsRecovery(action: OpsRecoveryAction): Promise<OpsRecoveryResult> {
	return unwrap(client.POST("/api/v1/ops/recover/{action}", { params: { path: { action } } }));
}

export function previewDrawResults(payload: DrawResultImportInput): Promise<DrawResultPreview> {
	return unwrap(client.POST("/api/v1/draw-results/preview", { body: payload }));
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

export function drawResultsQueryOptions(fixtureId?: number) {
	return queryOptions({
		queryKey: fixtureId === undefined ? drawResultsKey : ([...drawResultsKey, fixtureId] as const),
		queryFn: () => fetchDrawResults(fixtureId),
	});
}

export function fetchPendingDrawFixtures(): Promise<PendingDrawFixture[]> {
	return unwrap(client.GET("/api/v1/draw-results/pending"));
}

export function pendingDrawFixturesQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: pendingDrawFixturesKey,
		queryFn: fetchPendingDrawFixtures,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function fetchDrawSyncStatus(): Promise<DrawSyncStatus> {
	return unwrap(client.GET("/api/v1/draw-sync/status"));
}

export function drawSyncStatusQueryOptions(params?: { enabled?: boolean | undefined }) {
	return queryOptions({
		queryKey: drawSyncKey,
		queryFn: fetchDrawSyncStatus,
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function runDrawSync(): Promise<DrawSyncStatus> {
	return unwrap(client.POST("/api/v1/draw-sync/run"));
}

export function runSettlement(): Promise<SettlementRun> {
	return unwrap(client.POST("/api/v1/settlements/run"));
}
