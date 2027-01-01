import { queryOptions } from "@tanstack/react-query";
import { client, unwrap } from "../../api/client";
import type {
	FixtureNote,
	FixtureNoteCreateInput,
	FixtureResearch,
	GoalsFixture,
	NoCandidateAttribution,
	PolymarketShadowMarket,
	ThreeVenueRouting,
	TodayFixture,
} from "../../api/types";
import {
	attributionKey,
	fixtureNotesKey,
	fixtureResearchKey,
	fixtureVenueRoutingKey,
	goalsMarketKey,
	polymarketShadowKey,
	todayFixturesKey,
} from "../../lib/query-keys";

export interface TodayFixturesOptions {
	asOf?: string | undefined;
	venue?: "all" | "sporttery" | "single" | "pool_listed" | "polymarket" | "dual" | undefined;
	leagues?: string | undefined;
	window?: "6h" | "24h" | "72h" | "day" | undefined;
}

export function fetchTodayFixtures(
	date?: string,
	days?: number,
	options?: TodayFixturesOptions,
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

export function todayFixturesQueryOptions(params: {
	date?: string | undefined;
	days: number;
	options?: TodayFixturesOptions | undefined;
	staleTime?: number | undefined;
	enabled?: boolean | undefined;
	refetchInterval?: number | false | undefined;
}) {
	return queryOptions({
		queryKey: todayFixturesKey(params.days, params.date, params.options?.asOf, {
			windowMode: params.options?.window,
			leagues: params.options?.leagues,
		}),
		queryFn: () => fetchTodayFixtures(params.date, params.days, params.options),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.refetchInterval === undefined ? {} : { refetchInterval: params.refetchInterval }),
	});
}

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

export function noCandidateAttributionQueryOptions(params: {
	date?: string | undefined;
	days: number;
	asOf?: string | undefined;
	staleTime?: number | undefined;
	enabled?: boolean | undefined;
}) {
	return queryOptions({
		queryKey: attributionKey(params.days, params.asOf),
		queryFn: () => fetchNoCandidateAttribution(params.date, params.days, params.asOf),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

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

export function goalsMarketQueryOptions(params: {
	date?: string | undefined;
	days: number;
	asOf?: string | undefined;
	staleTime?: number | undefined;
	enabled?: boolean | undefined;
}) {
	return queryOptions({
		queryKey: goalsMarketKey(params.days, params.asOf),
		queryFn: () => fetchGoalsMarket(params.date, params.days, params.asOf),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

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

export function fixtureResearchQueryOptions(params: {
	fixtureId: number;
	asOf?: string | undefined;
	enabled?: boolean | undefined;
	retry?: boolean | number | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: fixtureResearchKey(params.fixtureId, params.asOf),
		queryFn: () => fetchFixtureResearch(params.fixtureId, params.asOf),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.retry === undefined ? {} : { retry: params.retry }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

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

export function fixtureNotesQueryOptions(params: {
	fixtureId: number;
	asOf?: string | undefined;
	enabled?: boolean | undefined;
}) {
	return queryOptions({
		queryKey: fixtureNotesKey(params.fixtureId, params.asOf),
		queryFn: () => fetchFixtureNotes(params.fixtureId, params.asOf),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
	});
}

export function createFixtureNote(fixtureId: number, payload: FixtureNoteCreateInput): Promise<FixtureNote> {
	return unwrap(
		client.POST("/api/v1/fixtures/{fixture_id}/notes", {
			params: { path: { fixture_id: fixtureId } },
			body: payload,
		}),
	);
}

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

export function fixtureVenueRoutingQueryOptions(params: {
	fixtureId: number;
	asOf?: string | undefined;
	enabled?: boolean | undefined;
	retry?: boolean | number | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: fixtureVenueRoutingKey(params.fixtureId, params.asOf),
		queryFn: () => fetchFixtureVenueRouting(params.fixtureId, params.asOf),
		...(params.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params.retry === undefined ? {} : { retry: params.retry }),
		...(params.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}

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

export function polymarketShadowQueryOptions(params?: {
	fixtureId?: number | undefined;
	asOf?: string | undefined;
	enabled?: boolean | undefined;
	staleTime?: number | undefined;
}) {
	return queryOptions({
		queryKey: [...polymarketShadowKey, params?.fixtureId ?? null, params?.asOf ?? null] as const,
		queryFn: () => fetchPolymarketShadow(params?.fixtureId, params?.asOf),
		...(params?.enabled === undefined ? {} : { enabled: params.enabled }),
		...(params?.staleTime === undefined ? {} : { staleTime: params.staleTime }),
	});
}
