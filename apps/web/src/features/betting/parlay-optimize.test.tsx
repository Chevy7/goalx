import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import type { Bet } from "../../api/goalx";
import { basketActions } from "../../lib/basket-store";
import { server } from "../../mocks/server";
import { mockSelection } from "../../mocks/valuations";
import { formatSignalTtl, MatchedParlaySummaryStrip, ParlayOptimizeHints } from "./parlay-optimize-hints";
import { ShopExecutionSheet } from "./shop-execution-sheet";
import { UnifiedSlipDock } from "./unified-slip-dock";

function renderWithQuery(node: React.ReactElement) {
	const rootRoute = createRootRoute({ component: () => node });
	const router = createRouter({
		routeTree: rootRoute,
		history: createMemoryHistory({ initialEntries: ["/"] }),
	});
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(
		<QueryClientProvider client={client}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

describe("PEVE-05 parlay optimize hints", () => {
	it("renders cross-pool dominance, tax-shift badge, sequential hedge price, and TTL inside UnifiedSlipDock", async () => {
		let capturedLegs: Array<{ anchor_tier: string; adverse_selection_trap: boolean }> = [];
		server.use(
			http.post("*/api/v1/bets/parlay-optimize", async ({ request }) => {
				const body = (await request.json()) as {
					legs: Array<{ anchor_tier: string; adverse_selection_trap: boolean }>;
				};
				capturedLegs = body.legs;
				return HttpResponse.json({
					tax_exposure_used: { "2026-12-26": 9200, "2026-12-27": 0 },
					cross_pool_checks: [
						{
							fixture_id: 102,
							goal_line: -1,
							event_key: "home_win",
							budget_yuan: 100,
							direct_market: "had",
							direct_selection: "h",
							direct_odds: 1.72,
							recommended_route: "dominant_synthetic_route",
							has_dominant_synthetic: true,
							direct_net_payout: 172,
							synthetic_worst_branch_net_payout: 180,
							synthetic_best_branch_net_payout: 187.5,
							synthetic_splits: [
								{
									market_code: "hhad",
									selection_code: "h",
									goal_line: -1,
									odds: 3.75,
									stake_yuan: 50,
									net_payout_after_tax: 187.5,
								},
								{
									market_code: "hhad",
									selection_code: "d",
									goal_line: -1,
									odds: 3.6,
									stake_yuan: 50,
									net_payout_after_tax: 180,
								},
							],
							advantage_yuan: 8,
						},
					],
					matched_parlays: [
						{
							leg_a_ref: "sat_a",
							leg_b_ref: "sun_c",
							joint_tax_group: "2026-12-27",
							shifts_tax_group: true,
							sequential_hedgeable: true,
							leg2_lock_profit_max_no_price: 0.75,
							signal_ttl_seconds: 450,
							walk_away_joint_odds_floor: 3.62,
							expected_after_tax_log_utility_gain: 0.0031,
							joint_odds: 4.0,
							p_joint_lower: 0.2768,
							after_tax_ev_lower: 0.1072,
							tax_zone: "tax_free",
							same_group_existing_prize: 0,
							stake_yuan: 300,
						},
					],
				});
			}),
		);

		basketActions.setHadLegs([
			{
				fixture_id: 1,
				valuation: mockSelection(1, "had", "h", 2.0, null),
				match_code: "周六001",
				business_date: "2026-12-26",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: "2026-12-26T10:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: false,
				request_id: "sat_a",
				probability: { value: 0.54, source: "today-list:eu_prob", at: null },
			},
			{
				fixture_id: 3,
				valuation: mockSelection(3, "had", "h", 2.0, null),
				match_code: "周日003",
				business_date: "2026-12-27",
				home_team: "巴萨",
				away_team: "皇马",
				kickoff_utc: "2026-12-26T19:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: false,
				request_id: "sun_c",
				probability: { value: 0.522, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("300");
		basketActions.setSlipForm("parlay");
		basketActions.setMode("paper");

		renderWithQuery(<UnifiedSlipDock />);

		const domHint = await screen.findByTestId("cross-pool-dominance-hint");
		expect(domHint).toHaveAttribute("data-route", "dominant_synthetic_route");
		expect(domHint).toHaveTextContent("合成路线占优");
		expect(domHint).toHaveTextContent("+¥8.00");

		expect(screen.getByTestId("parlay-shifts-tax-badge")).toHaveTextContent("移税至 2026-12-27");
		expect(screen.getByTestId("parlay-sequential-hedge")).toHaveTextContent("0.750");
		expect(screen.getByTestId("parlay-signal-ttl")).toHaveTextContent("TTL 7m30s");
		expect(capturedLegs).toHaveLength(2);
		expect(capturedLegs.every((leg) => leg.anchor_tier === "none")).toBe(true);
		expect(capturedLegs.every((leg) => leg.adverse_selection_trap === false)).toBe(true);
	});

	it("shows direct route preferred when synthetic split does not dominate", async () => {
		renderWithQuery(
			<ParlayOptimizeHints
				crossPoolChecks={[
					{
						fixture_id: 101,
						goal_line: -1,
						event_key: "home_win",
						budget_yuan: 100,
						direct_market: "had",
						direct_selection: "h",
						direct_odds: 1.72,
						recommended_route: "direct",
						has_dominant_synthetic: false,
						direct_net_payout: 172,
						synthetic_worst_branch_net_payout: 165.6,
						synthetic_best_branch_net_payout: 171.6,
						synthetic_splits: [],
						advantage_yuan: -6.4,
					},
				]}
				matchedParlays={[]}
			/>,
		);
		const hint = await screen.findByTestId("cross-pool-dominance-hint");
		expect(hint).toHaveTextContent("直购路线占优");
		expect(hint).toHaveTextContent("¥-6.40");
	});

	it("renders TTL, tax-shift badge, and sequential hedge strip inside ShopExecutionSheet", async () => {
		const bet: Bet = {
			id: 77,
			slip_id: null,
			mode: "paper",
			market_kind: "fixed",
			purchased: false,
			decision_stage: "draft",
			stake: 300,
			actual_stake: null,
			strategy_version: null,
			placed_at: null,
			locked_at: null,
			created_at: "2026-12-26T09:00:00Z",
			status: "open",
			payout: null,
			profit: null,
			settled_at: null,
			legs: [
				{
					fixture_id: 1,
					match_code: "周六001",
					home_team: "阿森纳",
					away_team: "切尔西",
					market_code: "had",
					selection_code: "h",
					locked_odds: 2.0,
					actual_odds: null,
					goal_line: null,
				},
				{
					fixture_id: 3,
					match_code: "周日003",
					home_team: "巴萨",
					away_team: "皇马",
					market_code: "had",
					selection_code: "h",
					locked_odds: 2.0,
					actual_odds: null,
					goal_line: null,
				},
			],
			ev_snapshot: { prob_consensus: 0.28, prob_model: null, ev_consensus: 0.12, ev_model: null },
			review: null,
		};

		renderWithQuery(
			<ShopExecutionSheet
				bet={bet}
				open={true}
				onOpenChange={() => {}}
				signalTtlSeconds={300}
				shiftsTaxGroup={true}
				jointTaxGroup="2026-12-27"
				sequentialHedgeable={true}
				leg2LockProfitMaxNoPrice={0.75}
			/>,
		);

		expect(await screen.findByTestId("shop-shifts-tax-badge")).toHaveTextContent("移税至 2026-12-27");
		expect(screen.getByTestId("shop-signal-ttl")).toHaveTextContent("TTL 5m");
		expect(screen.getByTestId("shop-sequential-hedge")).toHaveTextContent("0.750");
	});

	it("formats TTL edge cases and renders empty/non-positive/partial states cleanly", () => {
		expect(formatSignalTtl(45)).toBe("45s");
		expect(formatSignalTtl(120)).toBe("2m");
		expect(formatSignalTtl(125)).toBe("2m5s");

		const { container: emptyContainer } = render(<ParlayOptimizeHints crossPoolChecks={[]} matchedParlays={[]} />);
		expect(emptyContainer.querySelector("[data-testid='parlay-optimize-hints']")).toBeNull();

		const { container: emptyStrip } = render(<MatchedParlaySummaryStrip />);
		expect(emptyStrip.querySelector("[data-testid='shop-parlay-optimize-strip']")).toBeNull();

		render(
			<>
				<ParlayOptimizeHints
					crossPoolChecks={[
						{
							fixture_id: 201,
							goal_line: -1,
							event_key: "home_win",
							budget_yuan: 100,
							direct_market: "had",
							direct_selection: "h",
							direct_odds: 1.8,
							recommended_route: "dominant_synthetic_route",
							has_dominant_synthetic: true,
							direct_net_payout: 180,
							synthetic_worst_branch_net_payout: 180,
							synthetic_best_branch_net_payout: 185,
							synthetic_splits: [],
							advantage_yuan: 0,
						},
					]}
					matchedParlays={[
						{
							leg_a_ref: "a1",
							leg_b_ref: "b1",
							joint_tax_group: "2026-12-26",
							shifts_tax_group: false,
							sequential_hedgeable: false,
							leg2_lock_profit_max_no_price: null,
							signal_ttl_seconds: 45,
							walk_away_joint_odds_floor: 4.1,
							expected_after_tax_log_utility_gain: -0.001,
							joint_odds: 3.9,
							p_joint_lower: 0.24,
							after_tax_ev_lower: -0.064,
							tax_zone: "tax_free",
							same_group_existing_prize: 0,
							stake_yuan: 200,
						},
					]}
				/>
				<MatchedParlaySummaryStrip shiftsTaxGroup={true} signalTtlSeconds={45} />
			</>,
		);

		expect(screen.getByTestId("cross-pool-dominance-hint")).toHaveTextContent("+¥0.00");
		expect(screen.queryByTestId("parlay-shifts-tax-badge")).not.toBeInTheDocument();
		expect(screen.queryByTestId("parlay-sequential-hedge")).not.toBeInTheDocument();
		expect(screen.getByTestId("parlay-signal-ttl")).toHaveTextContent("TTL 45s");
		expect(screen.getByTestId("shop-shifts-tax-badge")).toHaveTextContent("移税至 次日计税组");
		expect(screen.getByTestId("shop-signal-ttl")).toHaveTextContent("TTL 45s");
		expect(screen.queryByTestId("shop-sequential-hedge")).not.toBeInTheDocument();
	});
});
