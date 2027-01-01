import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { afterEach, beforeEach, expect, test } from "vitest";
import type { TodayFixture } from "../api/types";
import { basketActions } from "../lib/basket-store";
import { formatTicketCommand } from "../lib/tax-exposure";
import { workstationActions, workstationStore } from "../lib/workstation-store";
import { attributionFixture, kernelHealthFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

function makeFixture(id: number, overrides: Partial<TodayFixture> = {}): TodayFixture {
	return {
		fixture_id: id,
		match_code: `周日${String(id).padStart(3, "0")}`,
		business_date: "2027-01-01",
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
			match_code: `周日${String(id).padStart(3, "0")}`,
			business_date: "2027-01-01",
			is_single: true,
			sale_stop_utc: new Date(Date.now() + 5 * 3_600_000).toISOString(),
			had_odds: { h: 2.0, d: 3.3, a: 3.5 },
		},
		...overrides,
	};
}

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

beforeEach(() => {
	basketActions.clearUnifiedLegs();
	workstationActions.setFocusedFixture(null);
	workstationActions.setDockTab("inspector");
});

afterEach(() => {
	basketActions.clearUnifiedLegs();
});

test("200-row virtualized /desk tape mounts <40 DOM rows and preserves j/k/Enter keyboard flow", async () => {
	const many = Array.from({ length: 200 }, (_, i) => makeFixture(i + 1));
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(many)));

	const view = await renderAt("/desk?view=tape");
	const rows = await screen.findAllByTestId("fixtures-row");
	expect(rows.length).toBeGreaterThan(0);
	expect(rows.length).toBeLessThan(40);

	const user = userEvent.setup();
	await user.keyboard("j");
	await user.keyboard("j");
	await user.keyboard("k");
	const focusedCard = await screen.findByTestId("dock-focused-fixture");
	expect(focusedCard).toHaveTextContent("周日001");

	// Pressing j while basket has staged legs must NOT steal dockTab away from slip
	basketActions.setHadLegs([
		{
			fixture_id: 99,
			match_code: "周日099",
			home_team: "阿森纳",
			away_team: "切尔西",
			kickoff_utc: "2027-01-01T12:00:00Z",
			selection: "h",
			odds: 2.0,
			single_eligible: true,
			request_id: "virt-keep-slip",
		},
	]);
	workstationActions.setDockTab("slip");
	await user.keyboard("j");
	expect(workstationStore.getSnapshot().dockTab).toBe("slip");

	await user.keyboard("{Enter}");
	await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/fixtures\/\d+$/));
	view.unmount();
});

test("/desk two-state empty banner distinguishes engineering_blocked vs valid_no_edge", async () => {
	server.use(
		http.get("*/api/v1/fixtures/today/attribution", () =>
			HttpResponse.json({
				...attributionFixture,
				empty_state_kind: "engineering_blocked",
				blocking_reasons: ["calibration_missing", "eu_cut"],
				priced_fixture_count: 0,
				admitted_candidate_count: 0,
				best_ev_lower: null,
				closest_threshold_gap: null,
			}),
		),
	);
	const blockedView = await renderAt("/desk?view=tape");
	const blocked = await screen.findByTestId("desk-empty-blocked");
	expect(blocked).toHaveTextContent("calibration_missing");
	expect(within(blocked).getByTestId("desk-empty-ops-link")).toHaveAttribute("href", "/ops?tab=sentinel");
	blockedView.unmount();

	server.use(
		http.get("*/api/v1/fixtures/today/attribution", () =>
			HttpResponse.json({
				...attributionFixture,
				empty_state_kind: "valid_no_edge",
				blocking_reasons: [],
				priced_fixture_count: 14,
				admitted_candidate_count: 0,
				best_ev_lower: -0.006,
				closest_threshold_gap: 0.006,
			}),
		),
	);
	const validView = await renderAt("/desk?view=tape");
	const valid = await screen.findByTestId("desk-empty-valid-no-edge");
	expect(valid).toHaveTextContent("14 场");
	expect(valid).toHaveTextContent("-0.60%");
	expect(valid).toHaveTextContent("0.60pp");
	validView.unmount();
});

test("walk-away redline copy and /portfolio execution slippage card summarize 3 receipts accurately", async () => {
	const cmd = formatTicketCommand({
		betId: 7,
		legs: [
			{ match_code: "周六001", market: "had", selection: "h", odds: 1.8 },
			{ match_code: "周六002", market: "had", selection: "a", odds: 1.75 },
		],
		stake: 20,
		walkAwayFloor: 2.98,
	});
	expect(cmd).toContain("低于 @2.98 停打");

	server.use(
		http.get("*/api/v1/bets/execution-receipts", () =>
			HttpResponse.json([
				{
					id: 1,
					bet_id: 101,
					outcome: "purchased",
					decision_joint_odds: 3.1,
					walk_away_floor: 2.95,
					terminal_odds: 3.06,
					slippage_odds: -0.04,
					slippage_ev_delta: -0.012,
					printed_stake: 20,
					expected_payout: 61.2,
					printed_at: new Date().toISOString(),
					created_at: new Date().toISOString(),
					note: null,
				},
				{
					id: 2,
					bet_id: 102,
					outcome: "purchased",
					decision_joint_odds: 2.5,
					walk_away_floor: 2.4,
					terminal_odds: 2.46,
					slippage_odds: -0.04,
					slippage_ev_delta: -0.016,
					printed_stake: 20,
					expected_payout: 49.2,
					printed_at: new Date().toISOString(),
					created_at: new Date().toISOString(),
					note: null,
				},
				{
					id: 3,
					bet_id: 103,
					outcome: "aborted_below_floor",
					decision_joint_odds: 2.8,
					walk_away_floor: 2.75,
					terminal_odds: 2.68,
					slippage_odds: -0.12,
					slippage_ev_delta: -0.03,
					printed_stake: null,
					expected_payout: null,
					printed_at: new Date().toISOString(),
					created_at: new Date().toISOString(),
					note: "低于红线弃单",
				},
			]),
		),
	);

	const view = await renderAt("/portfolio?tab=lifecycle");
	expect(await screen.findByTestId("slippage-purchased-n")).toHaveTextContent("2");
	const card = screen.getByTestId("execution-slippage-card");
	expect(within(card).getByTestId("slippage-mean-odds")).toHaveTextContent("-0.04");
	expect(within(card).getByTestId("slippage-mean-ev")).toHaveTextContent("-1.40%");
	expect(within(card).getByTestId("slippage-aborted-n")).toHaveTextContent("1 次");
	view.unmount();

	const settledBets = Array.from({ length: 120 }, (_, i) => ({
		id: 500 + i,
		mode: "paper",
		market_kind: "fixed",
		stake: 20,
		status: "won",
		purchased: true,
		created_at: new Date().toISOString(),
		locked_at: new Date().toISOString(),
		settled_at: new Date().toISOString(),
		profit: 12,
		payout: 32,
		legs: [
			{
				fixture_id: 1,
				match_code: "周日001",
				home_team: "阿森纳",
				away_team: "切尔西",
				market_code: "had",
				selection_code: "h",
				locked_odds: 1.6,
			},
		],
	}));
	server.use(
		http.get("*/api/v1/bets", ({ request }) => {
			const onlyOpen = new URL(request.url).searchParams.get("only_open") === "true";
			return HttpResponse.json(onlyOpen ? [] : settledBets);
		}),
	);
	const listView = await renderAt("/portfolio?tab=lifecycle");
	const settledSection = await screen.findByTestId("section-settled");
	await waitFor(() => {
		const rendered = within(settledSection).getAllByTestId("bet-row");
		expect(rendered.length).toBeGreaterThan(0);
		expect(rendered.length).toBeLessThan(40);
	});
	listView.unmount();
});

test("high-rollover banner toggles on rollover_in threshold and pool switcher opens htft6 (98)", async () => {
	server.use(
		http.get("*/api/v1/pool/periods", ({ request }) => {
			const url = new URL(request.url);
			const mkt = url.searchParams.get("market_code");
			if (mkt === "htft6") {
				return HttpResponse.json([
					{
						period_no: "27005",
						sales_deadline: "2027-01-03T12:00:00Z",
						match_count: 6,
						status: "on_sale",
						pool_regime: "active",
						bonus_yuan: null,
						state: null,
					},
				]);
			}
			return HttpResponse.json([
				{
					period_no: "27002",
					sales_deadline: "2027-01-03T12:00:00Z",
					match_count: 14,
					status: "on_sale",
					pool_regime: "active",
					bonus_yuan: null,
					state: {
						sales_amount: 0,
						rollover_in: 18_650_000,
						prize_tiers: null,
						published_at: null,
						source: "sporttery-carryover",
					},
				},
			]);
		}),
	);

	const hiView = await renderAt("/desk?view=tape");
	const banner = await screen.findByTestId("desk-high-rollover-banner");
	expect(banner).toHaveTextContent("1865.0 万");
	hiView.unmount();

	server.use(
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json([
				{
					period_no: "27003",
					sales_deadline: "2027-01-05T12:00:00Z",
					match_count: 14,
					status: "on_sale",
					pool_regime: "dormant",
					bonus_yuan: null,
					state: {
						sales_amount: 0,
						rollover_in: 0,
						prize_tiers: null,
						published_at: null,
						source: "official",
					},
				},
			]),
		),
	);
	const loView = await renderAt("/desk?view=tape");
	await screen.findByTestId("tape-summary");
	expect(screen.queryByTestId("desk-high-rollover-banner")).not.toBeInTheDocument();
	loView.unmount();

	const poolView = await renderAt("/desk?view=pool");
	const switcher = await screen.findByTestId("pool-game-switcher");
	const user = userEvent.setup();
	await user.click(within(switcher).getByRole("link", { name: "六场半全场 (98)" }));
	expect(await screen.findByTestId("pool6-caliber")).toHaveTextContent("98");
	poolView.unmount();
});

test("/lab renders 4D PricingKernel (canonical) health panel by default", async () => {
	server.use(http.get("*/api/v1/validation/kernel-health", () => HttpResponse.json(kernelHealthFixture)));
	const view = await renderAt("/lab?tab=lifecycle");
	const panel = await screen.findByTestId("kernel-health-panel");
	await waitFor(() => expect(within(panel).getByTestId("kernel-market-row-had")).toBeInTheDocument());
	expect(within(panel).getByTestId("kernel-market-row-hhad")).toBeInTheDocument();
	expect(within(panel).getByTestId("kernel-market-row-ttg")).toBeInTheDocument();
	expect(within(panel).getByTestId("kernel-market-row-crs")).toBeInTheDocument();
	expect(within(panel).getByTestId("kernel-market-row-hafu")).toBeInTheDocument();
	expect(within(panel).getByTestId("kernel-health-coverage")).toHaveTextContent("90%");
	expect(within(panel).getByTestId("kernel-health-clv")).toHaveTextContent("+1.40%");
	expect(within(panel).getByTestId("kernel-health-artifact")).toHaveTextContent("cal-2026-12-31");
	view.unmount();
});
