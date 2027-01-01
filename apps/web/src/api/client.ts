import createClient from "openapi-fetch";
import type { paths } from "./generated/schema";

// Same-origin by default (D-7.2: zero build-time API base URL baking):
// in dev Vite proxies /api to the backend; jsdom tests get an absolute base
// automatically because Node fetch rejects relative URLs.
export const apiBaseUrl = typeof globalThis.location === "undefined" ? "" : globalThis.location.origin;

export const client = createClient<paths>({
	baseUrl: apiBaseUrl,
	// Resolve fetch at call time: openapi-fetch otherwise captures
	// globalThis.fetch when this module loads, which predates test-time
	// interceptors (msw) patching it.
	fetch: (...args: Parameters<typeof globalThis.fetch>) => globalThis.fetch(...args),
});

export type FetchResult<T> = { data: T; error?: never } | { data?: never; error: unknown };

export async function unwrap<T>(call: Promise<FetchResult<T>>): Promise<T> {
	const { data, error } = await call;
	if (error !== undefined) {
		throw error;
	}
	if (data === undefined) {
		throw new Error("empty response");
	}
	return data;
}
