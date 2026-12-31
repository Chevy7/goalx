import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, expect, test } from "vitest";
import type { TodayFixture } from "../api/goalx";
import { basketActions } from "../lib/basket-store";
import { workstationActions } from "../lib/workstation-store";
import { todayFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { mockSelection } from "../mocks/valuations";
import { router } from "../router";

function todayBd(): string {
	return new Date(Date.now() + 8 * 3_600_000).toISOString().slice(0, 10);
}

beforeEach(() => {
	localStorage.clear();
	basketActions.clearUnifiedLegs();
	workstationActions.setActiveAsOf(null);
	workstationActions.setDockTab("inspector");
});

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("MD-06: /desk?view=tape renders DeskFilterRibbon, single high-density table, and folds closed fixtures by default", async () => {
	const user = userEvent.setup();
	await renderAt("/desk?view=tape");

	expect(await screen.findByText("GoalX · 作战台 · 盘面扫描")).toBeInTheDocument();
	expect(await screen.findByTestId("desk-filter-ribbon")).toBeInTheDocument();
	expect(await screen.findByTestId("tape-lens-cross_venue")).toBeInTheDocument();

	// Default mock has fixture 1, 2, 4 open and fixture 3 closed/stopped
	const rows = await screen.findAllByTestId("fixtures-row");
	expect(rows).toHaveLength(3);
	expect(screen.getByTestId("expand-closed-btn")).toHaveTextContent("已折叠 1 场");

	// Expand closed fixtures
	await user.click(screen.getByTestId("expand-closed-btn"));
	await waitFor(() => {
		expect(screen.getAllByTestId("fixtures-row")).toHaveLength(4);
	});
});

test("MD-06: switches between cross_venue, sporttery, and polymarket dynamic Venue Lenses", async () => {
	const user = userEvent.setup();
	const nonSportteryPm: TodayFixture = {
		fixture_id: 901,
		match_code: null,
		business_date: todayBd(),
		competition: "欧冠杯",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		home_team: "皇马",
		away_team: "拜仁",
		kickoff_utc: new Date(Date.now() + 4 * 3_600_000).toISOString(),
		is_single: false,
		joined: true,
		jc_odds: { h: null, d: null, a: null },
		books: 8,
		eu_prob: { h: 0.48, d: 0.27, a: 0.25 },
		fair_prob: { h: 0.49, d: 0.26, a: 0.25 },
		anchor_tier: "pinnacle",
		ev: null,
		flags: [],
		had_quote: null,
		trajectory_24h: [],
		trajectory_selection: "a",
		trajectory_market: "had",
		sporttery_listing: null,
		pool_listings: [],
		polymarket_listing: {
			market_count: 3,
			primary_semantics: "90m_3way",
			comparable_to_90m_had: true,
			best_outcome: "h",
			best_side_label: "Home Yes",
			vwap_500_price: 0.47,
			total_top5_depth_usdc: 12500,
			net_edge_500: 0.02,
			lag_seconds: -35,
			lag_status: "pm_leads",
			observed_at: new Date().toISOString(),
		},
		lineup_confirmed: false,
		adverse_selection_trap: false,
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([...todayFixture, nonSportteryPm])));

	await renderAt("/desk?view=tape");
	expect(await screen.findByTestId("tape-lens-cross_venue")).toBeInTheDocument();
	expect(screen.getByTestId("venue-badges-901")).toHaveTextContent("PM");

	// Switch to Sporttery lens -> hides non-Sporttery PM-only row 901
	await user.click(screen.getByTestId("venue-chip-sporttery"));
	expect(await screen.findByTestId("tape-lens-sporttery")).toBeInTheDocument();
	expect(screen.queryByTestId("fixtures-link-901")).not.toBeInTheDocument();

	// Switch to Polymarket lens -> shows only PM row 901 with semantics & lag
	await user.click(screen.getByTestId("venue-chip-polymarket"));
	expect(await screen.findByTestId("tape-lens-polymarket")).toBeInTheDocument();
	expect(screen.getByText("皇马 vs 拜仁")).toBeInTheDocument();
	expect(screen.getByText("90m_3way · 可对标")).toBeInTheDocument();
	expect(screen.getByText("PM领先 35s")).toBeInTheDocument();
});

test("MD-07 / Ex-5: non-core fixture without sharp anchor renders neutral Observe-Only firewall", async () => {
	const nonCore: TodayFixture = {
		fixture_id: 707,
		match_code: "周六070",
		business_date: todayBd(),
		competition: "巴甲",
		tier: "tier2",
		competition_liquidity_tier: "non_core",
		home_team: "甲队",
		away_team: "乙队",
		kickoff_utc: new Date(Date.now() + 3 * 3_600_000).toISOString(),
		is_single: true,
		joined: true,
		jc_odds: { h: 2.3, d: 3.1, a: 3.0 },
		books: 2,
		eu_prob: { h: 0.45, d: 0.28, a: 0.27 },
		fair_prob: { h: 0.45, d: 0.28, a: 0.27 },
		anchor_tier: "soft_only",
		ev: { h: 0.035, d: -0.1, a: -0.15 },
		flags: [],
		had_quote: {
			as_of: new Date().toISOString(),
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			eu_books: 2,
		},
		ev_interval: {
			selection: "h",
			market_code: "had",
			ev_point: 0.035,
			ev_lower: -0.02,
			ev_upper: 0.09,
			sigma_p: 0.03,
			eligible: false,
			reject_reason: "non_core_missing_sharp_anchor",
			adverse_selection_trap: false,
		},
		trajectory_24h: [],
		trajectory_selection: "h",
		trajectory_market: "had",
		sporttery_listing: {
			match_code: "周六070",
			business_date: todayBd(),
			is_single: true,
			sale_stop_utc: new Date(Date.now() + 2 * 3_600_000).toISOString(),
			had_odds: { h: 2.3, d: 3.1, a: 3.0 },
		},
		pool_listings: [],
		polymarket_listing: null,
		lineup_confirmed: false,
		adverse_selection_trap: false,
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([nonCore])));

	await renderAt("/desk?view=tape&venue=sporttery");
	expect(await screen.findByTestId("anchor-badge-707")).toHaveTextContent("仅观察（无尖锐锚）");
	expect(screen.getByTestId("anchor-badge-707")).not.toHaveClass("text-profit");
	const evCell = screen.getByTestId("ev-cell");
	expect(within(evCell).getByText("+3.5%")).toHaveClass("text-muted-foreground");
});

test("MD-06 / Ex-3: bilingual league multi-select search and row click without stealing non-empty slip", async () => {
	const user = userEvent.setup();
	await renderAt("/desk?view=tape");
	await screen.findAllByTestId("fixtures-row");

	// Open league multi-select and search "EPL" -> finds "英超"
	await user.click(screen.getByTestId("league-multiselect-trigger"));
	const pop = await screen.findByTestId("league-multiselect-popover");
	await user.type(within(pop).getByTestId("league-search-input"), "EPL");
	expect(pop).toHaveTextContent("英超");
	expect(pop).not.toHaveTextContent("西甲");
	await user.click(within(pop).getByRole("checkbox"));
	await user.click(within(pop).getByRole("button", { name: "完成" }));
	expect(router.state.location.search).toMatchObject({ view: "tape", leagues: "英超" });

	// Stage a leg into slip and switch dock to slip; clicking a row must NOT steal dockTab away from slip
	await user.click(screen.getByTestId("pick-1-h"));
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(screen.getByTestId("dock-tab-slip")).toHaveAttribute("aria-selected", "true");

	const rows = screen.getAllByTestId("fixtures-row");
	await user.click(
		within(rows[0] as HTMLElement)
			.getByText("阿森纳 vs 切尔西")
			.closest("td") as HTMLElement,
	);
	// Clicking non-interactive cell area focuses row but keeps slip tab active
	const venueCell = (rows[0] as HTMLElement).querySelectorAll("td")[1] as HTMLElement;
	await user.click(venueCell);
	expect(screen.getByTestId("dock-tab-slip")).toHaveAttribute("aria-selected", "true");
});

test("MD-06 / MD-09: sporttery lens renders HHAD cross-line cell, stale drift cell, and toggles hhad leg", async () => {
	const user = userEvent.setup();
	const hhadFixture: TodayFixture = {
		...todayFixture[0],
		fixture_id: 1,
		valuations: [mockSelection(1, "hhad", "h", 2.25, -1, 0.0125)],
		hhad_cross_line: {
			goal_line: -1,
			sharp_ah_line: -0.75,
			cross_line_window: true,
			best_selection: "H",
			jc_odds: { h: 2.25, d: 3.4, a: 2.0 },
			p_point: 0.48,
			sigma_p: 0.02,
			ev_lower: 0.0125,
		},
		trajectory_24h: [
			{ t: "2026-12-27T01:00:00Z", sharp_prob: 0.5, jc_prob: 0.48 },
			{ t: "2026-12-27T05:00:00Z", sharp_prob: 0.54, jc_prob: 0.49 },
		],
		trajectory_selection: "a",
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([hhadFixture])));

	await renderAt("/desk?view=tape&venue=sporttery");
	expect(await screen.findByTestId("hhad-cell-1")).toBeInTheDocument();
	expect(screen.getByTestId("stale-drift-cell-1")).toBeInTheDocument();
	expect(screen.getByTestId("spark-direction-tag")).toHaveTextContent("客");

	await user.click(screen.getByTestId("hhad-quick-pick-1"));
	expect(screen.getByTestId("hhad-quick-pick-1")).toHaveAttribute("aria-pressed", "true");
	expect(screen.getByTestId("hhad-quick-pick-1")).toHaveAttribute(
		"title",
		"点估 48.00% · σ 2.00pp · 下界 45.00% · EV下界 +1.25%",
	);
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(await screen.findByTestId("unified-slip-legs")).toHaveTextContent(
		"点估 48.00% · σ 2.00pp · 下界 45.00% · EV下界 +1.25%",
	);
	await user.click(screen.getByTestId("unified-slip-kelly-btn"));
	expect(await screen.findByTestId("unified-slip-kelly-result")).toHaveTextContent("¥100");
});

test("MD-10 / Ex-7: ?asOf= disables all pick buttons on /desk?view=tape", async () => {
	const pitIso = new Date(Date.now() - 3_600_000).toISOString();
	await renderAt(`/desk?view=tape&venue=sporttery&asOf=${encodeURIComponent(pitIso)}`);
	expect(await screen.findByTestId("pit-replay-banner")).toBeInTheDocument();
	expect(await screen.findByTestId("pick-1-h")).toBeDisabled();
});

test("empty and error states render honestly with retry recovery", async () => {
	const user = userEvent.setup();
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json({ detail: "down" }, { status: 503 })));
	await renderAt("/desk?view=tape");
	const errState = await screen.findByTestId("empty-state");
	expect(errState).toHaveAttribute("data-variant", "backend-unavailable");

	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([])));
	await user.click(within(errState).getByRole("button", { name: "重试" }));
	const noData = await screen.findByTestId("empty-state");
	expect(noData).toHaveAttribute("data-variant", "no-data");
});

test("MD-06: filter ribbon exercises presets, toggles, sort, day picker, search, reset, and non-comparable PM row", async () => {
	const user = userEvent.setup();
	const pmNonComp: TodayFixture = {
		fixture_id: 902,
		match_code: null,
		business_date: todayBd(),
		competition: "欧冠杯",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		home_team: "曼城",
		away_team: "巴黎",
		kickoff_utc: new Date(Date.now() + 5 * 3_600_000).toISOString(),
		is_single: false,
		joined: true,
		jc_odds: { h: null, d: null, a: null },
		books: 4,
		eu_prob: { h: 0.5, d: 0.25, a: 0.25 },
		fair_prob: { h: 0.5, d: 0.25, a: 0.25 },
		anchor_tier: "pinnacle",
		ev: null,
		flags: [],
		had_quote: null,
		trajectory_24h: [],
		trajectory_selection: "d",
		trajectory_market: "had",
		sporttery_listing: null,
		pool_listings: [],
		polymarket_listing: {
			market_count: 1,
			primary_semantics: "to_advance",
			comparable_to_90m_had: false,
			best_outcome: null,
			best_side_label: null,
			vwap_500_price: 0.62,
			total_top5_depth_usdc: 3200,
			net_edge_500: null,
			lag_seconds: null,
			lag_status: "insufficient_history",
			observed_at: new Date().toISOString(),
		},
		lineup_confirmed: true,
		adverse_selection_trap: true,
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([...todayFixture, pmNonComp])));

	await renderAt("/desk?view=tape");
	expect(await screen.findByText("曼城 vs 巴黎")).toBeInTheDocument();
	expect(screen.getByText("to_advance")).toBeInTheDocument();

	// Tier chips, toggles, sort, search, clear, day window & reset
	await user.click(screen.getByTestId("tier-chip-tier1"));
	await user.click(screen.getByTestId("toggle-only-edge"));
	await user.click(screen.getByTestId("toggle-hide-closed"));
	await user.selectOptions(screen.getByTestId("desk-sort-select"), "liquidity");
	await user.type(screen.getByTestId("fixtures-search-input"), "阿森纳");
	await user.click(screen.getByTestId("window-chip-day"));
	expect(await screen.findByTestId("fixtures-date-picker")).toBeInTheDocument();
	await user.click(screen.getByTestId("fixtures-filter-reset"));
	await waitFor(() => {
		expect(router.state.location.search).toEqual({ view: "tape" });
	});

	// League popover presets
	await user.click(screen.getByTestId("league-multiselect-trigger"));
	const pop = await screen.findByTestId("league-multiselect-popover");
	await user.click(within(pop).getByRole("button", { name: "选中 Tier 1" }));
	await user.click(within(pop).getByRole("button", { name: "选中 Corpus 15" }));
	await user.click(within(pop).getByRole("button", { name: "清空" }));
	await user.click(within(pop).getByRole("button", { name: "完成" }));

	// Non-comparable PM row under polymarket lens shows isolation
	await user.click(screen.getByTestId("venue-chip-polymarket"));
	expect(await screen.findByTestId("tape-lens-polymarket")).toBeInTheDocument();
	expect(screen.getByText("—（隔离）")).toBeInTheDocument();

	// Goals marketGroup switch renders GoalsMarket embedded inside tape
	await user.click(screen.getByTestId("venue-chip-sporttery"));
	await user.click(screen.getByTestId("market-group-goals"));
	expect(await screen.findByTestId("goals-caliber")).toBeInTheDocument();
});

test("MD-06: sporttery lens renders flags, adverse trap, lineup badge, and non-tradable cross-line", async () => {
	const rich: TodayFixture = {
		...todayFixture[0],
		fixture_id: 808,
		home_goals: 2,
		away_goals: 1,
		lineup_confirmed: true,
		adverse_selection_trap: true,
		flags: ["late_move_h:pos"],
		hhad_cross_line: {
			goal_line: 1,
			sharp_ah_line: 0.75,
			cross_line_window: true,
			best_selection: "H",
			jc_odds: { h: 1.5, d: 3.5, a: 4.0 },
			p_point: 0.65,
			sigma_p: 0.02,
			ev_lower: -0.02,
		},
		stale_line: {
			as_of: new Date().toISOString(),
			jc_last_move: new Date(Date.now() - 200 * 60_000).toISOString(),
			minutes_since_move: 200,
			drift: 0.03,
			drift_selection: "h",
			sharp_ref: "pinnacle",
		},
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([rich])));
	await renderAt("/desk?view=tape&venue=sporttery&hideClosed=false");
	expect(await screen.findByTestId("stale-drift-cell-808")).toHaveTextContent("定格");
	expect(screen.getByTestId("fixture-score-808")).toHaveTextContent("2 : 1");
	expect(screen.getByText("逆向保护拒单")).toBeInTheDocument();
	expect(screen.getByText("已出首发")).toBeInTheDocument();
});

test("G5 Option A: Unpriced diagnostic_reference renders grayscale blocking badge with disabled picks", async () => {
	const clock = new Date().toISOString();
	const diagRow: TodayFixture = {
		...todayFixture[0],
		fixture_id: 909,
		ev: null,
		ev_interval: null,
		valuations: [
			{
				status: "unpriced",
				fixture_id: 909,
				market_code: "had",
				selection_code: "h",
				goal_line: null,
				valuation_id: "diag-909-h",
				quote_version: "q1",
				calibration_version: null,
				policy_version: "strict_change_5m",
				evidence_grade: "A_STRICT_LIVE_PIT",
				model_version: "m1-joint-v1",
				data_version: "d1",
				decision_cutoff_utc: clock,
				quote_published_at_utc: clock,
				local_received_at_utc: clock,
				quote_confirmed_at_utc: clock,
				reference_anchor_at_utc: clock,
				effective_salestop_utc: "2099-12-30T10:00:00Z",
				reasons: ["calibration_missing"],
				diagnostic_reference: {
					scope: "diagnostic_only_never_actionable",
					consensus_prob_point: 0.54,
					raw_price_delta_pct: 0.048,
					anchor_book_count: 2,
					blocking_reason_code: "calibration_missing",
					reference_source: null,
					outage_alert: false,
				},
			},
		],
	};
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([diagRow])));
	await renderAt("/desk?view=tape&venue=sporttery&hideClosed=false");
	const diagEv = await screen.findByTestId("diag-ev-cell-909");
	expect(diagEv).toHaveTextContent("+4.8%");
	expect(diagEv).toHaveClass("bg-surface-2", "border-border", "text-muted-foreground");
	const diagInterval = screen.getByTestId("diag-interval-cell-909");
	expect(diagInterval).toHaveTextContent("54.0%");
	expect(diagInterval).toHaveTextContent("2锚");
	expect(screen.getByTestId("diag-blocking-badge-909")).toHaveTextContent("待校准认证");
	expect(screen.getByTestId("pick-909-h")).toBeDisabled();
	const row = diagEv.closest("tr") as HTMLElement;
	expect(row.querySelector(".text-profit")).toBeNull();
	expect(row.querySelector(".bg-profit")).toBeNull();
	expect(row.querySelector(".border-profit")).toBeNull();
});
