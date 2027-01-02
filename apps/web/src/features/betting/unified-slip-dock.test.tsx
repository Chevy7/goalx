import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import type { LegRef } from "../../api/types";
import { basketActions, removeUnifiedLeg } from "../../lib/basket-store";
import { mockEvaluateTaxCliff } from "../../mocks/handlers";
import { server } from "../../mocks/server";
import { demoProbability, mockSelection } from "../../mocks/valuations";
import { UnifiedSlipDock } from "./unified-slip-dock";

function renderDock() {
	const rootRoute = createRootRoute({
		component: () => <UnifiedSlipDock />,
	});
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

describe("UnifiedSlipDock", () => {
	it("merges had, hhad, and goals legs, blocks dead zone, snaps to cap, and submits", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 1,
				valuation: mockSelection(1, "had", "h", 1.66, null),
				match_code: "周三001",
				home_team: "阿森纳",
				away_team: "拜仁",
				kickoff_utc: "2026-12-26T20:00:00Z",
				selection: "h",
				odds: 1.66,
				single_eligible: true,
				request_id: "leg-had-1",
				probability: { value: 0.62, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setHhadLegs([
			{
				fixture_id: 4,
				valuation: mockSelection(4, "hhad", "h", 2.42, -1),
				match_code: "周三004",
				home_team: "巴萨",
				away_team: "皇马",
				kickoff_utc: "2026-12-26T22:00:00Z",
				market: "hhad",
				selection: "h",
				goal_line: -1,
				label: "让球胜",
				odds: 2.42,
				single_eligible: true,

				request_id: "leg-hhad-4",
			},
		]);
		basketActions.setStake("2600");
		basketActions.setSlipForm("parlay");

		renderDock();

		expect(await screen.findByTestId("unified-slip-legs")).toBeInTheDocument();
		expect(screen.getByText("HAD")).toBeInTheDocument();
		expect(screen.getByText("HHAD")).toBeInTheDocument();

		// Dead zone blocks submit until snapped.
		const meter = await screen.findByTestId("tax-cliff-meter");
		expect(meter).toHaveAttribute("data-zone", "dead_zone");
		const submitBtn = screen.getByTestId("unified-slip-submit");
		expect(submitBtn).toBeDisabled();

		// Snap to tax-free cap unlocks submit.
		fireEvent.click(screen.getByTestId("tax-cliff-snap-cap"));
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "tax_free");
		});
		expect(submitBtn).not.toBeDisabled();

		// Trigger Baker-McHale concurrent portfolio Kelly preview.
		fireEvent.click(screen.getByTestId("unified-slip-kelly-btn"));
		expect(await screen.findByTestId("unified-slip-kelly-result")).toHaveTextContent("精确联合分布");

		// Submit creates bet and clears unified basket.
		fireEvent.click(submitBtn);
		expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("已建建议");
	});

	it("warns on duplicate fixture in parlay mode", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 7,
				valuation: mockSelection(7, "had", "h", 2.0, null),
				match_code: "周三007",
				home_team: "国米",
				away_team: "尤文",
				kickoff_utc: "2026-12-26T20:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: true,
				request_id: "dup-had-7",
				probability: null,
			},
		]);
		basketActions.setGoalsLegs([
			{
				fixture_id: 7,
				valuation: mockSelection(7, "ttg", "s2", 3.4, null),
				match_code: "周三007",
				home_team: "国米",
				away_team: "尤文",
				kickoff_utc: "2026-12-26T20:00:00Z",
				market: "ttg",
				selection: "s2",
				label: "总进球 2球",
				odds: 3.4,
				ev: 0.05,
				request_id: "dup-ttg-7",
			},
		]);
		basketActions.setSlipForm("parlay");

		renderDock();
		expect(await screen.findByText(/禁止同场串关/)).toBeInTheDocument();
		expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();

		// Switch to singles clears the same-fixture parlay warning.
		fireEvent.click(screen.getByTestId("slip-form-singles"));
		await waitFor(() => {
			expect(screen.queryByText(/禁止同场串关/)).not.toBeInTheDocument();
		});
		// Clear removes all legs across unified slots.
		fireEvent.click(screen.getByTestId("unified-slip-clear"));
		expect(await screen.findByText(/统一选注坞为空/)).toBeInTheDocument();
	});

	it("handles individual leg removal, above_cliff override, and submit error detail", async () => {
		basketActions.setHhadLegs([
			{
				fixture_id: 21,
				valuation: mockSelection(21, "hhad", "h", 5.0, -1, 0.75),
				match_code: "周四001",
				home_team: "利物浦",
				away_team: "热刺",
				kickoff_utc: "2026-12-27T20:00:00Z",
				market: "hhad",
				selection: "h",
				goal_line: -1,
				label: "让球胜",
				odds: 5.0,
				single_eligible: true,

				request_id: "hhad-21",
			},
			{
				fixture_id: 22,
				valuation: mockSelection(22, "hhad", "a", 2.1, 1),
				match_code: "周四002",
				home_team: "曼城",
				away_team: "切尔西",
				kickoff_utc: "2026-12-27T22:00:00Z",
				market: "hhad",
				selection: "a",
				goal_line: 1,
				label: "让球负",
				odds: 2.1,
				single_eligible: true,

				request_id: "hhad-22",
			},
		]);
		basketActions.setGoalsLegs([
			{
				fixture_id: 23,
				valuation: mockSelection(23, "crs", "1:0", 6.5, null),
				match_code: "周四003",
				home_team: "米兰",
				away_team: "罗马",
				kickoff_utc: "2026-12-27T23:00:00Z",
				market: "crs",
				selection: "1:0",
				label: "比分 1:0",
				odds: 6.5,
				ev: 0.02,
				request_id: "crs-23",
			},
		]);
		basketActions.setStake("3000");
		basketActions.setSlipForm("singles");

		server.use(http.post("*/api/v1/bets", () => HttpResponse.json({ detail: "服务器拒绝建注" }, { status: 400 })));

		renderDock();
		expect(await screen.findByText("CRS")).toBeInTheDocument();
		// Remove one leg via button & one via store helper.
		fireEvent.click(screen.getByRole("button", { name: "移除 周四003" }));
		removeUnifiedLeg("hhad-22");
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "above_cliff");
		});
		const submitBtn = screen.getByTestId("unified-slip-submit");
		expect(submitBtn).toBeDisabled();
		fireEvent.click(screen.getByTestId("tax-cliff-override-checkbox"));
		expect(submitBtn).toBeDisabled();
		basketActions.setStake("100");
		await waitFor(() => expect(submitBtn).toBeEnabled());
		fireEvent.click(submitBtn);
		expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("服务器拒绝建注");
	});

	it("blocks submit when leg 2 in singles mode is in dead_zone or tax-cliff API errors (fail-closed)", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 31,
				valuation: mockSelection(31, "had", "h", 1.66, null),
				match_code: "周五001",
				home_team: "阿森纳",
				away_team: "热刺",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 1.66,
				single_eligible: true,
				request_id: "leg-safe-31",
				probability: { value: 0.62, source: "today-list:eu_prob", at: null },
			},
			{
				fixture_id: 32,
				valuation: mockSelection(32, "had", "d", 3.5, null),
				match_code: "周五002",
				home_team: "巴萨",
				away_team: "塞维利亚",
				kickoff_utc: "2026-12-27T22:00:00Z",
				selection: "d",
				odds: 3.5,
				single_eligible: true,
				request_id: "leg-dead-32",
				probability: { value: 0.3, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("3000");
		basketActions.setSlipForm("singles");

		renderDock();
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "dead_zone");
		});
		expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();

		// Error state must also fail closed (never unlock submit).
		server.use(
			http.post("*/api/v1/bets/ticket-valuation", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		);
		basketActions.setStake("200");
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-error")).toBeInTheDocument();
		});
		expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();
	});

	it("shows honest bankroll error/unfunded message instead of fake 10k in Kelly preview", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 41,
				valuation: mockSelection(41, "had", "h", 2.2, null),
				match_code: "周六001",
				home_team: "利物浦",
				away_team: "曼城",
				kickoff_utc: "2026-12-27T18:00:00Z",
				selection: "h",
				odds: 2.2,
				single_eligible: true,
				request_id: "leg-41",
				probability: { value: 0.5, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		server.use(http.get("*/api/v1/bankroll", () => HttpResponse.json({ detail: "down" }, { status: 500 })));

		renderDock();
		fireEvent.click(await screen.findByTestId("unified-slip-kelly-btn"));
		expect(await screen.findByTestId("unified-slip-kelly-error")).toHaveTextContent("资金池读取失败");
	});

	it("Ex-1: blocks live dead zone from same tax-group open exposure, isolates paper, opens shop sheet & copies command", async () => {
		const openExposure = {
			open_tax_group_exposure: { "2026-12-27": 8000 },
			groups: [
				{
					tax_group: "2026-12-27",
					open_bets_n: 1,
					max_concurrent_gross_prize: 8000,
					remaining_tax_free_headroom: 2000,
				},
			],
			open_bets: [
				{
					bet_id: 1,
					tax_group: "2026-12-27",
					stake: 4000,
					gross_prize: 8000,
					legs: [
						{
							fixture_id: 8,
							market_code: "had",
							selection_code: "h",
							goal_line: null,
							locked_odds: 2.0,
							business_date: "2026-12-27",
						},
					],
				},
			],
		};
		server.use(
			http.get("*/api/v1/bets/tax-group-exposure", () => HttpResponse.json(openExposure)),
			http.post("*/api/v1/bets/ticket-valuation", async ({ request }) => {
				const { legs, stake, mode } = (await request.json()) as { legs: LegRef[]; stake: number; mode: string };
				const p = demoProbability(legs);
				const cliff = mockEvaluateTaxCliff({
					leg_odds: legs.map((l) => l.quoted_odds),
					stake,
					same_group_existing_prize: mode === "live" ? 8000 : 0,
					conservative_prob: p,
				});
				return HttpResponse.json({
					valuation_ids: legs.map((l) => l.valuation_id),
					cliff,
					p_lower: p,
					after_tax_lower: cliff.after_tax_ev,
					reasons: cliff.zone === "tax_free" ? [] : ["tax_exposure_blocked"],
				});
			}),
			http.post("*/api/v1/bets", () =>
				HttpResponse.json(
					{
						id: 99,
						slip_id: null,
						mode: "live",
						market_kind: "fixed",
						purchased: false,
						stake: 908,
						actual_stake: null,
						strategy_version: null,
						placed_at: null,
						locked_at: null,
						created_at: "2026-12-27T10:00:00Z",
						status: "open",
						payout: null,
						profit: null,
						settled_at: null,
						legs: [
							{
								fixture_id: 15,
								match_code: "周六015",
								home_team: "队C",
								away_team: "队D",
								market_code: "had",
								selection_code: "a",
								locked_odds: 2.2,
								actual_odds: null,
								goal_line: null,
							},
						],
						ev_snapshot: { prob_consensus: 0.48, prob_model: null, ev_consensus: 0.056, ev_model: null },
						review: null,
					},
					{ status: 201 },
				),
			),
		);

		basketActions.setHadLegs([
			{
				fixture_id: 15,
				valuation: mockSelection(15, "had", "a", 2.2, null),
				match_code: "周六015",
				business_date: "2026-12-27",
				home_team: "队C",
				away_team: "队D",
				kickoff_utc: "2026-12-27T12:00:00Z",
				selection: "a",
				odds: 2.2,
				single_eligible: true,
				request_id: "ex1-leg-15",
				probability: { value: 0.48, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("1200");
		basketActions.setMode("live");

		renderDock();
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "dead_zone");
		});
		expect(screen.getByTestId("tax-cliff-headroom")).toHaveTextContent("已占 ¥8,000");
		expect(screen.getByTestId("tax-cliff-headroom")).toHaveTextContent("剩余安全额度 ¥2,000");
		expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();

		// Paper mode isolates live exposure => tax_free preview
		basketActions.setMode("paper");
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "tax_free");
		});
		expect(screen.getByTestId("tax-cliff-headroom")).toHaveTextContent("零真金占用");

		// Switch back to live, snap to safe cap ¥908, submit, copy command & open shop sheet
		basketActions.setMode("live");
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "dead_zone");
		});
		fireEvent.click(screen.getByTestId("tax-cliff-snap-cap"));
		await waitFor(() => {
			expect(screen.getByTestId("unified-slip-stake")).toHaveValue(908);
			expect(screen.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "tax_free");
		});
		fireEvent.click(screen.getByTestId("unified-slip-submit"));
		expect(await screen.findByTestId("unified-slip-open-shop-sheet")).toBeInTheDocument();

		const copyBtn = screen.getByTestId("unified-slip-copy-command");
		fireEvent.click(copyBtn);
		expect(await screen.findByTestId("unified-slip-copy-feedback")).toHaveTextContent("周六015");

		fireEvent.click(screen.getByTestId("unified-slip-open-shop-sheet"));
		expect(await screen.findByTestId("shop-execution-sheet")).toBeInTheDocument();
	});

	it("recommends low-friction companion legs for non-single legs (MD-08 / Ex-6)", async () => {
		server.use(
			http.post("*/api/v1/bets/companion-legs", () =>
				HttpResponse.json({
					primary_tax_group: "jingcai:2026-12-27",
					candidates: [
						{
							fixture_id: 88,
							valuation: mockSelection(88, "had", "h", 1.48, null),
							match_code: "周日008",
							business_date: "2026-12-28",
							home_team: "巴萨",
							away_team: "塞维利亚",
							kickoff_utc: "2026-12-28T19:00:00Z",
							market_code: "had",
							selection_code: "h",
							goal_line: null,
							odds: 1.48,
							p_conservative: 0.665,
							is_single: true,
							leg_friction: 0.08,
							joint_odds: 2.84,
							joint_p_conservative: 0.369,
							joint_after_tax_ev_lower: 0.0482,
							tax_zone: "tax_free",
							same_group_existing_prize: 0,
							joint_tax_group: "jingcai:2026-12-28",
							shifts_tax_group: true,
							anchor_tier: "pinnacle",
						},
					],
					empty_reason: null,
				}),
			),
		);
		basketActions.setHadLegs([
			{
				fixture_id: 77,
				valuation: mockSelection(77, "had", "h", 1.92, null),
				match_code: "周六077",
				business_date: "2026-12-27",
				home_team: "阿森纳",
				away_team: "热刺",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 1.92,
				single_eligible: false,
				request_id: "non-single-77",
				probability: { value: 0.555, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		basketActions.setMode("paper");

		renderDock();
		expect(await screen.findByTestId("companion-leg-recommendations")).toBeInTheDocument();
		expect(await screen.findByTestId("companion-shifts-tax-88")).toHaveTextContent("切换计税组");
		fireEvent.click(screen.getByTestId("companion-add-88"));
		await waitFor(() => {
			expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周日008");
			expect(screen.getByTestId("slip-form-parlay")).toHaveAttribute("aria-pressed", "true");
		});
	});

	it("hard-locks submit when PIT replay asOf is active (MD-10 / Ex-7)", async () => {
		const { workstationActions } = await import("../../lib/workstation-store");
		workstationActions.setActiveAsOf("2026-12-27T10:00:00Z");
		basketActions.setHadLegs([
			{
				fixture_id: 91,
				valuation: mockSelection(91, "had", "h", 2.0, null),
				match_code: "周六091",
				business_date: "2026-12-27",
				home_team: "曼城",
				away_team: "利物浦",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: true,
				request_id: "pit-leg-91",
				probability: { value: 0.52, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		try {
			renderDock();
			expect(await screen.findByTestId("unified-slip-pit-lock")).toBeInTheDocument();
			expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();
			expect(screen.getByTestId("unified-slip-submit")).toHaveTextContent("PIT 回放态已锁定");
		} finally {
			workstationActions.setActiveAsOf(null);
		}
	});

	it("handles HHAD/TTG companion add, empty companion reason, and live exposure error fail-closed", async () => {
		server.use(
			http.post("*/api/v1/bets/companion-legs", () =>
				HttpResponse.json({
					primary_tax_group: "jingcai:2026-12-27",
					candidates: [
						{
							fixture_id: 101,
							valuation: mockSelection(101, "hhad", "a", 1.72, -1),
							match_code: "周六101",
							business_date: "2026-12-27",
							home_team: "甲",
							away_team: "乙",
							kickoff_utc: "2026-12-27T20:00:00Z",
							market_code: "hhad",
							selection_code: "a",
							goal_line: -1,
							odds: 1.72,
							p_conservative: 0.6,
							is_single: false,
							leg_friction: 0.09,
							joint_odds: 3.3,
							joint_p_conservative: 0.33,
							joint_after_tax_ev_lower: 0.02,
							tax_zone: "tax_free",
							same_group_existing_prize: 0,
							joint_tax_group: "jingcai:2026-12-27",
							shifts_tax_group: false,
							anchor_tier: "pinnacle",
						},
					],
					empty_reason: null,
				}),
			),
			http.get("*/api/v1/bets/tax-group-exposure", () => HttpResponse.json({ detail: "err" }, { status: 500 })),
		);
		basketActions.setHadLegs([
			{
				fixture_id: 92,
				valuation: mockSelection(92, "had", "h", 1.92, null),
				match_code: "周六092",
				business_date: "2026-12-27",
				home_team: "主",
				away_team: "客",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 1.92,
				single_eligible: false,
				request_id: "comp-hhad-92",
				probability: { value: 0.55, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		basketActions.setMode("live");

		renderDock();
		expect(await screen.findByTestId("tax-exposure-error")).toBeInTheDocument();
		expect(await screen.findByTestId("companion-add-101")).toBeInTheDocument();
		fireEvent.click(screen.getByTestId("companion-add-101"));
		await waitFor(() => {
			expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周六101");
		});
		expect(screen.getByTestId("unified-slip-submit")).toBeDisabled();
	});

	it("handles TTG companion add, parlay Kelly calculation, clipboard fallback, and empty companion reason", async () => {
		const originalClipboard = navigator.clipboard;
		Object.defineProperty(navigator, "clipboard", {
			configurable: true,
			value: {
				writeText: async () => {
					throw new Error("denied");
				},
			},
		});
		server.use(
			http.post("*/api/v1/bets/companion-legs", () =>
				HttpResponse.json({
					primary_tax_group: "jingcai:2026-12-27",
					candidates: [
						{
							fixture_id: 102,
							valuation: mockSelection(102, "ttg", "s2", 3.1, null),
							match_code: "周六102",
							business_date: "2026-12-27",
							home_team: "丙",
							away_team: "丁",
							kickoff_utc: "2026-12-27T21:00:00Z",
							market_code: "ttg",
							selection_code: "s2",
							goal_line: null,
							odds: 3.1,
							p_conservative: 0.34,
							is_single: true,
							leg_friction: 0.07,
							joint_odds: 5.95,
							joint_p_conservative: 0.19,
							joint_after_tax_ev_lower: 0.03,
							tax_zone: "tax_free",
							same_group_existing_prize: 0,
							joint_tax_group: "jingcai:2026-12-27",
							shifts_tax_group: false,
							anchor_tier: "pinnacle",
						},
					],
					empty_reason: null,
				}),
			),
			http.get("*/api/v1/bankroll", () => HttpResponse.json({ balance: 10000, updated_at: "2026-12-27T00:00:00Z" })),
			http.post("*/api/v1/bets", () =>
				HttpResponse.json(
					{
						id: 120,
						slip_id: null,
						mode: "paper",
						market_kind: "fixed",
						purchased: false,
						stake: 100,
						actual_stake: null,
						strategy_version: null,
						placed_at: null,
						locked_at: null,
						created_at: "2026-12-27T10:00:00Z",
						status: "open",
						payout: null,
						profit: null,
						settled_at: null,
						legs: [
							{
								fixture_id: 93,
								match_code: "周六093",
								home_team: "主A",
								away_team: "客B",
								market_code: "had",
								selection_code: "h",
								locked_odds: 1.92,
								actual_odds: null,
								goal_line: null,
							},
						],
						ev_snapshot: { prob_consensus: 0.55, prob_model: null, ev_consensus: 0.056, ev_model: null },
						review: null,
					},
					{ status: 201 },
				),
			),
		);
		basketActions.setHadLegs([
			{
				fixture_id: 93,
				valuation: mockSelection(93, "had", "h", 1.92, null),
				match_code: "周六093",
				business_date: "2026-12-27",
				home_team: "主A",
				away_team: "客B",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 1.92,
				single_eligible: false,
				request_id: "comp-ttg-93",
				probability: { value: 0.55, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		basketActions.setMode("paper");

		try {
			renderDock();
			fireEvent.click(await screen.findByTestId("companion-add-102"));
			await waitFor(() => {
				expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周六102");
			});
			fireEvent.click(screen.getByTestId("unified-slip-kelly-btn"));
			expect(await screen.findByTestId("unified-slip-kelly-result")).toBeInTheDocument();

			// Remove TTG leg, then verify clipboard fallback prints command text directly
			fireEvent.click(screen.getByRole("button", { name: "移除 周六102" }));
			fireEvent.click(await screen.findByTestId("unified-slip-submit"));
			const copyBtn = await screen.findByTestId("unified-slip-copy-command");
			fireEvent.click(copyBtn);
			expect(await screen.findByTestId("unified-slip-copy-feedback")).toHaveTextContent("周六093");
		} finally {
			Object.defineProperty(navigator, "clipboard", { configurable: true, value: originalClipboard });
		}
	});

	it("renders explicit label for no_positive_companion_leg empty_reason (G4 lock)", async () => {
		server.use(
			http.post("*/api/v1/bets/companion-legs", () =>
				HttpResponse.json({
					primary: mockSelection(78, "had", "h", 2.0, null, 0.08, false),
					primary_tax_group: "jingcai:2026-12-30",
					candidates: [],
					empty_reason: "no_positive_companion_leg",
				}),
			),
		);
		basketActions.setHadLegs([
			{
				fixture_id: 78,
				valuation: mockSelection(78, "had", "h", 2.0, null, 0.08, false),
				match_code: "周三078",
				business_date: "2026-12-30",
				home_team: "甲",
				away_team: "乙",
				kickoff_utc: "2026-12-30T20:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: false,
				request_id: "non-single-78",
				probability: { value: 0.57, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setStake("100");
		basketActions.setMode("paper");

		renderDock();
		expect(await screen.findByTestId("companion-empty-reason")).toHaveTextContent(
			"当前暂无满足双正边（EV_lower > 0）与整票准入条件的伴侣腿。",
		);
	});

	it("Ex-A1: recovers 409 price_mismatch by removing succeeded leg, retaining conflicted leg with new server odds, and retrying with same idempotency key", async () => {
		const postedPayloads: Array<{ client_request_id: string | null; odds: number; fixture_id: number }> = [];
		let legBFailOnce = true;
		server.use(
			http.post("*/api/v1/bets", async ({ request }) => {
				const body = (await request.json()) as {
					client_request_id: string | null;
					stake: number;
					legs: Array<{ fixture_id: number; market_code: string; selection_code: string; locked_odds: number }>;
				};
				const leg = body.legs[0]!;
				postedPayloads.push({
					client_request_id: body.client_request_id,
					odds: leg.locked_odds,
					fixture_id: leg.fixture_id,
				});
				if (leg.fixture_id === 202 && legBFailOnce) {
					legBFailOnce = false;
					return HttpResponse.json(
						{
							detail: {
								message: "报价已变",
								current_quotes: [
									{
										fixture_id: 202,
										selection_code: "h",
										server_odds: 1.78,
										snapshot_id: 501,
										observed_at: "2026-12-27T10:00:00Z",
									},
								],
							},
						},
						{ status: 409 },
					);
				}
				return HttpResponse.json(
					{
						id: leg.fixture_id === 201 ? 101 : 102,
						slip_id: null,
						mode: "paper",
						market_kind: "fixed",
						purchased: false,
						stake: body.stake,
						actual_stake: null,
						strategy_version: null,
						placed_at: null,
						locked_at: null,
						created_at: "2026-12-27T10:00:00Z",
						status: "open",
						payout: null,
						profit: null,
						settled_at: null,
						legs: [
							{
								fixture_id: leg.fixture_id,
								match_code: leg.fixture_id === 201 ? "周日201" : "周日202",
								home_team: "主",
								away_team: "客",
								market_code: "had",
								selection_code: "h",
								locked_odds: leg.locked_odds,
								actual_odds: null,
								goal_line: null,
							},
						],
						review: null,
					},
					{ status: 201 },
				);
			}),
		);

		basketActions.setHadLegs([
			{
				fixture_id: 201,
				valuation: mockSelection(201, "had", "h", 2.0, null),
				match_code: "周日201",
				business_date: "2026-12-27",
				home_team: "甲",
				away_team: "乙",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: true,
				request_id: "req-a-201",
				probability: { value: 0.55, source: "today-list:eu_prob", at: null },
			},
			{
				fixture_id: 202,
				valuation: mockSelection(202, "had", "h", 1.9, null),
				match_code: "周日202",
				business_date: "2026-12-27",
				home_team: "丙",
				away_team: "丁",
				kickoff_utc: "2026-12-27T21:00:00Z",
				selection: "h",
				odds: 1.9,
				single_eligible: true,
				request_id: "req-b-202",
				probability: { value: 0.56, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setSlipForm("singles");
		basketActions.setStake("100");

		renderDock();
		const submitBtn = await screen.findByTestId("unified-slip-submit");
		await waitFor(() => expect(submitBtn).not.toBeDisabled());
		fireEvent.click(submitBtn);

		const notice = await screen.findByTestId("unified-slip-notice");
		await waitFor(() => {
			expect(notice).toHaveTextContent("成功 1 · 冲突 1 · 未提交 0");
			expect(notice).toHaveTextContent("1.78");
		});
		// Leg A removed, Leg B retained in dock!
		expect(screen.getByTestId("unified-slip-legs")).not.toHaveTextContent("周日201");
		expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周日202");

		// Accept a new verified price, then explicitly confirm submission under the same request id.
		server.use(
			http.get("*/api/v1/fixtures/202/research", () =>
				HttpResponse.json({ fixture_id: 202, valuations: [mockSelection(202, "had", "h", 1.78)] }),
			),
		);
		fireEvent.click(screen.getByTestId("unified-slip-retry-new-price"));
		await waitFor(() => expect(screen.queryByTestId("unified-slip-retry-new-price")).not.toBeInTheDocument());
		expect(postedPayloads).toHaveLength(2);
		await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
		fireEvent.click(screen.getByTestId("unified-slip-submit"));
		await waitFor(() => {
			expect(screen.getByTestId("unified-slip-notice")).toHaveTextContent("#102");
		});
		expect(postedPayloads).toEqual([
			{ client_request_id: "req-a-201", odds: 2.0, fixture_id: 201 },
			{ client_request_id: "req-b-202", odds: 1.9, fixture_id: 202 },
			{ client_request_id: "req-b-202", odds: 1.78, fixture_id: 202 },
		]);
	});

	it("Ex-A1: handles 409 intent_conflict recovery without double bet and submits 2串1 Kelly as 1 joint unit with one-click even-stake fill", async () => {
		const capturedKelly = { tickets: [] as Array<{ legs: LegRef[] }> };
		server.use(
			http.get("*/api/v1/bankroll", () => HttpResponse.json({ balance: 10000, updated_at: "2026-12-27T00:00:00Z" })),
			http.post("*/api/v1/portfolio-kelly/recommend", async ({ request }) => {
				const body = (await request.json()) as { tickets: Array<{ legs: LegRef[] }> };
				capturedKelly.tickets = body.tickets;
				return HttpResponse.json({
					bankroll: 10000,
					total_stake: 246,
					expected_tax: 0,
					expected_after_tax_log_growth: 0.0021,
					method: "exact_joint",
					allocations: [
						{
							ticket_id: "parlay-1",
							tax_group: "2026-12-27",
							correlation_group: "201|202",
							joint_odds: 3.6,
							p_conservative: 0.3074,
							effective_ev_lower: 0.1066,
							baker_mchale_shrink: 0.96,
							tax_free_stake_cap: 2776,
							recommended_stake: 246,
							merged_group_gross_prize: 885.6,
							dead_zone_blocked: false,
						},
					],
				});
			}),
			http.post("*/api/v1/bets", () =>
				HttpResponse.json(
					{
						detail: {
							message: "意图冲突",
							existing_bet: { id: 101, mode: "paper", stake: 246 },
						},
					},
					{ status: 409 },
				),
			),
		);

		basketActions.setHadLegs([
			{
				fixture_id: 201,
				valuation: mockSelection(201, "had", "h", 2.0, null),
				match_code: "周日201",
				business_date: "2026-12-27",
				home_team: "甲",
				away_team: "乙",
				kickoff_utc: "2026-12-27T20:00:00Z",
				selection: "h",
				odds: 2.0,
				single_eligible: true,
				request_id: "par-a",
				probability: { value: 0.53, source: "today-list:eu_prob", at: null },
			},
			{
				fixture_id: 202,
				valuation: mockSelection(202, "had", "h", 1.8, null),
				match_code: "周日202",
				business_date: "2026-12-27",
				home_team: "丙",
				away_team: "丁",
				kickoff_utc: "2026-12-27T21:00:00Z",
				selection: "h",
				odds: 1.8,
				single_eligible: true,
				request_id: "par-b",
				probability: { value: 0.58, source: "today-list:eu_prob", at: null },
			},
		]);
		basketActions.setSlipForm("parlay");
		basketActions.setStake("100");

		renderDock();
		fireEvent.click(await screen.findByTestId("unified-slip-kelly-btn"));
		expect(await screen.findByTestId("unified-slip-kelly-result")).toHaveTextContent("¥246");
		expect(capturedKelly.tickets).toHaveLength(1);
		expect(capturedKelly.tickets[0]?.legs.map((l) => l.quoted_odds)).toEqual([2.0, 1.8]);

		// One-click fill sets stake input to even RMB 246
		fireEvent.click(screen.getByTestId("unified-slip-kelly-apply"));
		await waitFor(() => {
			expect(screen.getByTestId("unified-slip-stake")).toHaveValue(246);
		});

		// Submit hits 409 intent_conflict -> restores existing #101 and lets user clear draft safely
		const submitBtn = screen.getByTestId("unified-slip-submit");
		await waitFor(() => expect(submitBtn).not.toBeDisabled());
		fireEvent.click(submitBtn);
		expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("#101");
		fireEvent.click(screen.getByTestId("unified-slip-restore-conflict"));
		expect(await screen.findByText(/统一选注坞为空/)).toBeInTheDocument();
	});
});

it("keeps a legacy draft without inferring a price, requires explicit revaluation", async () => {
	basketActions.setHadLegs([
		{
			fixture_id: 1,
			match_code: "早001",
			home_team: "A",
			away_team: "B",
			kickoff_utc: "2099-12-26T10:10:00Z",
			selection: "h",
			odds: 1.92,
			single_eligible: true,
			request_id: "old",
			probability: { value: 0.99, source: "today-list:eu_prob", at: null },
		},
	]);
	basketActions.setStake("100");
	renderDock();
	const submit = await screen.findByTestId("unified-slip-submit");
	expect(submit).toBeDisabled();
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("@1.92");
	await waitFor(() => expect(screen.getByText("重新估值")).toBeEnabled());
	server.use(
		http.get("*/api/v1/fixtures/1/research", () =>
			HttpResponse.json({ fixture_id: 1, valuations: [mockSelection(1, "had", "h", 1.92)] }),
		),
	);
	fireEvent.click(screen.getByText("重新估值"));
	await waitFor(() => expect(submit).toBeEnabled());
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("EV下界 +5.00%");
});

it("refuses Unpriced valuations carrying diagnostic_reference and blocks submit/Kelly", async () => {
	const clock = "2026-12-30T08:00:00Z";
	basketActions.setHadLegs([
		{
			fixture_id: 1,
			match_code: "早001",
			home_team: "A",
			away_team: "B",
			kickoff_utc: "2099-12-26T10:10:00Z",
			selection: "h",
			odds: 1.92,
			single_eligible: true,
			request_id: "unpriced-diag",
			probability: null,
		},
	]);
	basketActions.setStake("100");
	renderDock();
	const submit = await screen.findByTestId("unified-slip-submit");
	expect(submit).toBeDisabled();
	server.use(
		http.get("*/api/v1/fixtures/1/research", () =>
			HttpResponse.json({
				fixture_id: 1,
				valuations: [
					{
						status: "unpriced",
						fixture_id: 1,
						market_code: "had",
						selection_code: "h",
						goal_line: null,
						valuation_id: "diag-1",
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
						effective_salestop_utc: "2099-12-26T10:10:00Z",
						reasons: ["calibration_missing"],
						diagnostic_reference: {
							scope: "diagnostic_only_never_actionable",
							consensus_prob_point: 0.56,
							raw_price_delta_pct: 0.0752,
							anchor_book_count: 2,
							blocking_reason_code: "calibration_missing",
						},
					},
				],
			}),
		),
	);
	await waitFor(() => expect(screen.getByText("重新估值")).toBeEnabled());
	fireEvent.click(screen.getByText("重新估值"));
	await waitFor(() => expect(submit).toBeDisabled());
	fireEvent.click(screen.getByTestId("unified-slip-kelly-btn"));
	expect(await screen.findByText("请先重新估值，再试算凯利。")).toBeInTheDocument();
	expect(screen.queryByTestId("unified-slip-kelly-result")).not.toBeInTheDocument();
	expect(screen.getByTestId("unified-slip-legs")).not.toHaveTextContent("+7.5%");
});

it("Spec (a).2: mounts live StakeAdviceNote for single-leg workstation basket with taxGroup, pHat, and sigmaP", async () => {
	const advicePayloads: Array<Record<string, unknown>> = [];
	server.use(
		http.get("*/api/v1/bankroll", () => HttpResponse.json({ balance: 100_000, updated_at: "2027-01-02T09:00:00Z" })),
		http.post("*/api/v1/stake-advice", async ({ request }) => {
			const body = (await request.json()) as Record<string, unknown>;
			advicePayloads.push(body);
			return HttpResponse.json({
				stake: 1_100,
				tier: "quarter_kelly",
				fraction: 0.011,
				full_kelly_fraction: 0.0875,
				capped: true,
				tax_free_cap: 1_100,
				tax_zone: "tax_free",
				same_group_existing_prize: 4_500,
				shrinkage_factor: 0.9981,
				reason: "同计税组在途潜在派彩 ¥4500.00，免税注额上限 ¥1100",
			});
		}),
	);

	basketActions.setMode("live");
	basketActions.setHadLegs([
		{
			fixture_id: 77,
			valuation: {
				...mockSelection(77, "had", "h", 5.0, null, 0.35),
				p_hat: 0.3,
				sigma_p: 0.02,
				p_lower: 0.27,
				ev_lower: 0.35,
			},
			match_code: "周六002",
			business_date: "2027-01-02",
			home_team: "利物浦",
			away_team: "热刺",
			kickoff_utc: "2027-01-02T15:00:00Z",
			selection: "h",
			odds: 5.0,
			single_eligible: true,
			request_id: "leg-had-77",
			probability: { value: 0.3, source: "today-list:eu_prob", at: null },
		},
	]);
	basketActions.setStake("200");

	renderDock();

	const note = await screen.findByTestId("unified-slip-stake-advice");
	await waitFor(() => expect(note).toHaveTextContent("¥1100.00"));
	expect(screen.getByTestId("unified-slip-stake-advice-reason")).toHaveTextContent("¥4500.00");
	expect(advicePayloads).toHaveLength(1);
	expect(advicePayloads[0]).toMatchObject({
		mode: "live",
		bankroll: 100_000,
		ev: 0.35,
		odds: 5.0,
		tax_group: "2027-01-02",
		p_hat: 0.3,
		sigma_p: 0.02,
	});
});
