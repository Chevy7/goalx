import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import type { TodayFixture } from "../api/types";
import { sanitizeDeskSearchForView } from "../lib/route-search";
import { workstationActions, workstationStore } from "../lib/workstation-store";
import { fixtureEvidenceFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

async function renderAt(url: string) {
	router.history.push(url);
	await router.load();
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

function makeFixture(id: number, overrides: Partial<TodayFixture> = {}): TodayFixture {
	return {
		fixture_id: id,
		match_code: `周日00${id}`,
		business_date: "2026-12-30",
		competition: "英超",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		home_team: `主队${id}`,
		away_team: `客队${id}`,
		kickoff_utc: new Date(Date.now() + 6 * 3_600_000).toISOString(),
		is_single: true,
		joined: true,
		jc_odds: { h: 2.0, d: 3.3, a: 3.5 },
		jc_updated_at: new Date().toISOString(),
		books: 8,
		eu_prob: { h: 0.45, d: 0.28, a: 0.27 },
		ev: { h: 0.01, d: -0.02, a: -0.03 },
		flags: [],
		lineup_confirmed: false,
		adverse_selection_trap: false,
		had_quote: {
			as_of: new Date().toISOString(),
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			jc_source_updated_at: new Date().toISOString(),
			eu_books: 8,
		},
		sporttery_listing: {
			match_code: `周日00${id}`,
			business_date: "2026-12-30",
			is_single: true,
			sale_stop_utc: new Date(Date.now() + 5 * 3_600_000).toISOString(),
			had_odds: { h: 2.0, d: 3.3, a: 3.5 },
		},
		...overrides,
	};
}

test("sanitizeDeskSearchForView strips cross-view params cleanly", () => {
	expect(
		sanitizeDeskSearchForView(
			{ view: "tape", venue: "sporttery", poolGame: "goals4", period: "24001", market: "ttt14", q: "阿森纳" },
			"tape",
		),
	).toEqual({ view: "tape", venue: "sporttery", q: "阿森纳" });

	expect(
		sanitizeDeskSearchForView(
			{ view: "pool", venue: "sporttery", poolGame: "goals4", period: "24001", leagues: "英超", sort: "drift" },
			"pool",
		),
	).toEqual({ view: "pool", poolGame: "goals4", period: "24001" });

	expect(
		sanitizeDeskSearchForView(
			{ view: "triage", venue: "sporttery", poolGame: "goals4", asOf: "2026-12-29T10:00:00.000Z" },
			"triage",
		),
	).toEqual({ view: "triage", asOf: "2026-12-29T10:00:00.000Z" });
});

test("boot OpsSentinelSync requests lightweight on_sale summary instead of all-history periods", async () => {
	const poolRequests: URL[] = [];
	server.use(
		http.get("*/api/v1/pool/periods", ({ request }) => {
			const url = new URL(request.url);
			poolRequests.push(url);
			return HttpResponse.json([
				{
					period_no: "26099",
					sales_deadline: "2026-12-30T12:00:00Z",
					match_count: 14,
					status: "on_sale",
					pool_regime: "active",
					bonus_yuan: 500_000,
					state: {
						sales_amount: 40_000_000,
						rollover_in: 12_000_000,
						prize_tiers: null,
						published_at: null,
						source: "official",
					},
				},
			]);
		}),
	);

	const view = await renderAt("/desk?view=tape");
	await screen.findByTestId("status-bar-pool");
	const bootCall = poolRequests.find((u) => u.searchParams.get("summary_only") === "true");
	expect(bootCall).toBeDefined();
	expect(bootCall?.searchParams.get("status")).toBe("on_sale");
	expect(bootCall?.searchParams.get("limit")).toBe("1");
	view.unmount();
});

test("switching venue filter triggers zero extra /fixtures/today requests and folds secondary cols in dual-dock", async () => {
	let todayCalls = 0;
	server.use(
		http.get("*/api/v1/fixtures/today", ({ request }) => {
			const url = new URL(request.url);
			expect(url.searchParams.get("venue") ?? "all").toBe("all");
			todayCalls += 1;
			return HttpResponse.json([
				makeFixture(1),
				makeFixture(2, {
					sporttery_listing: null,
					polymarket_listing: {
						market_count: 3,
						comparable_to_90m_had: true,
						primary_semantics: "90m_3way",
						vwap_500_price: 0.44,
						best_side_label: "Home",
						total_top5_depth_usdc: 12_000,
						net_edge_500: 0.03,
						lag_seconds: 12,
						lag_status: "aligned",
					},
				}),
			]);
		}),
	);

	if (workstationStore.getSnapshot().railCollapsed) {
		workstationActions.toggleRail();
	}
	workstationActions.setDockOpen(true);

	const view = await renderAt("/desk?view=tape");
	const rows = await screen.findAllByTestId("fixtures-row");
	expect(rows).toHaveLength(2);
	expect(todayCalls).toBe(1);

	// Dual-dock attribute enabled & sticky-right action column present
	const tapeWrapper = screen.getByTestId("tape-lens-cross_venue");
	expect(tapeWrapper).toHaveAttribute("data-dual-dock", "true");
	expect(tapeWrapper.querySelector("th.sticky.right-0")).not.toBeNull();

	const user = userEvent.setup();
	await user.click(screen.getByTestId("venue-chip-sporttery"));
	await waitFor(() => expect(screen.getAllByTestId("fixtures-row")).toHaveLength(1));
	await user.click(screen.getByTestId("venue-chip-polymarket"));
	await waitFor(() => expect(screen.getAllByTestId("fixtures-row")).toHaveLength(1));
	await user.click(screen.getByTestId("venue-chip-all"));
	await waitFor(() => expect(screen.getAllByTestId("fixtures-row")).toHaveLength(2));

	expect(todayCalls).toBe(1);
	view.unmount();
});

test("pool period selector bounds DOM options and searches historical period 24001", async () => {
	const seenQueries: string[] = [];
	const allPeriods = Array.from({ length: 80 }, (_, idx) => ({
		period_no: String(26080 - idx),
		sales_deadline: "2026-12-30T12:00:00Z",
		match_count: 14,
		status: idx === 0 ? "on_sale" : "finished",
		pool_regime: "dormant",
		bonus_yuan: null,
		state: null,
	}));
	allPeriods.push({
		period_no: "24001",
		sales_deadline: "2024-01-01T12:00:00Z",
		match_count: 14,
		status: "finished",
		pool_regime: "dormant",
		bonus_yuan: null,
		state: null,
	});

	server.use(
		http.get("*/api/v1/pool/periods", ({ request }) => {
			const url = new URL(request.url);
			const q = url.searchParams.get("q") ?? "";
			const limit = Number(url.searchParams.get("limit") ?? allPeriods.length);
			const offset = Number(url.searchParams.get("offset") ?? 0);
			if (q) seenQueries.push(q);
			const filtered = q ? allPeriods.filter((p) => p.period_no.includes(q)) : allPeriods;
			return HttpResponse.json(filtered.slice(offset, offset + limit));
		}),
	);

	const view = await renderAt("/desk?view=pool");
	const select = await screen.findByTestId("pool-period-select");
	expect(within(select).getAllByRole("option").length).toBeLessThanOrEqual(50);

	const user = userEvent.setup();
	await user.type(screen.getByTestId("pool-period-search"), "24001");
	await waitFor(() =>
		expect(within(screen.getByTestId("pool-period-select")).getByRole("option", { name: /24001/ })).toBeInTheDocument(),
	);
	expect(seenQueries.some((q) => q === "24001")).toBe(true);
	view.unmount();
});

test("review queue and blind select paginate and auto-jump to deep-linked ?fixtureId=", async () => {
	const manyItems = Array.from({ length: 45 }, (_, idx) => ({
		id: idx + 1,
		fixture_id: 100 + idx,
		home_team: `主${idx}`,
		away_team: `客${idx}`,
		competition: "英超",
		kickoff_utc: "2026-12-30T15:00:00Z",
		route: "pre_match",
		js_value: 0.08,
		status: "open",
		created_at: "2026-12-30T01:00:00Z",
		tracks: fixtureEvidenceFixture.tracks,
		intels: [],
		final_score: null,
	}));
	server.use(http.get("*/api/v1/review/queue", () => HttpResponse.json({ items: manyItems })));

	const view = await renderAt("/lab?tab=review&fixtureId=125");
	const queue = await screen.findByTestId("review-queue");
	// Page 2 (items 20..39) holds fixture_id=125 (index 25) -> <= 20 rows rendered and target row visible!
	await waitFor(() => expect(within(queue).getAllByTestId("review-queue-row")).toHaveLength(20));
	expect(within(queue).getByText(/主25 vs 客25/)).toBeVisible();
	const blindSelect = screen.getByTestId("blind-fixture-select");
	expect(within(blindSelect).getAllByRole("option").length).toBeLessThanOrEqual(21);
	expect(blindSelect).toHaveValue("125");
	view.unmount();
});

test("adjudication queue and history paginate to <= 20 rows and support search", async () => {
	const items = Array.from({ length: 45 }, (_, idx) => ({
		jc_match_id: `jc-${String(idx).padStart(3, "0")}`,
		sid: String(1000 + idx),
		league_jc: "英超",
		league_srct: "英超",
		season: "2026-2027",
		home_jc: idx === 33 ? "特殊主队" : `主${idx}`,
		away_jc: `客${idx}`,
		home_srct: `主${idx}`,
		away_srct: `客${idx}`,
		last_change_date: "2026-12-30",
		kickoff_date: "2026-12-30",
		status: "miss",
		cause: "name_unresolved",
		score_check: null,
		strict: false,
		pool_order: null,
		score_reversed: false,
		orientation_swap: false,
		orientation_conflict: false,
		jc_score: null,
		srct_score: null,
		orientation_confirm_blocked: false,
		orientation_block_reason: null,
		active_rulings: {},
	}));
	const history = Array.from({ length: 30 }, (_, idx) => ({
		id: idx + 1,
		subject: `jc-${idx}`,
		kind: "catalog_link",
		decision: "defer",
		sid: null,
		reason: idx === 27 ? "历史特例" : `理由${idx}`,
		evidence_ref: "ops-ref",
		decided_by: "operator",
		decided_at: "2026-12-30T01:00:00Z",
		supersedes: null,
	}));
	server.use(
		http.get("*/api/v1/ops/adjudications", () =>
			HttpResponse.json({ status: "ok", degraded_reason: null, items, history }),
		),
	);

	const view = await renderAt("/ops?tab=adjudication");
	const queueTable = await screen.findByTestId("adjudication-queue-table");
	expect(within(queueTable).getAllByTestId(/^adj-row-/)).toHaveLength(20);
	const historyTable = screen.getByTestId("adjudication-history-table");
	expect(within(historyTable).getAllByRole("row")).toHaveLength(21); // header + 20 rows

	const user = userEvent.setup();
	await user.type(screen.getByTestId("adjudication-queue-search"), "特殊主队");
	await waitFor(() =>
		expect(within(screen.getByTestId("adjudication-queue-table")).getAllByTestId(/^adj-row-/)).toHaveLength(1),
	);
	await user.type(screen.getByTestId("adjudication-history-search"), "历史特例");
	await waitFor(() =>
		expect(within(screen.getByTestId("adjudication-history-table")).getByText("历史特例")).toBeVisible(),
	);
	view.unmount();
});
