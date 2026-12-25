import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";
import { basketActions, removeUnifiedLeg } from "../../lib/basket-store";
import { server } from "../../mocks/server";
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
				probability: 0.44,
				sigma_p: 0.015,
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
				probability: 0.35,
				sigma_p: 0.01,
				request_id: "hhad-21",
			},
			{
				fixture_id: 22,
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
				probability: 0.5,
				sigma_p: 0.01,
				request_id: "hhad-22",
			},
		]);
		basketActions.setGoalsLegs([
			{
				fixture_id: 23,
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
		expect(submitBtn).not.toBeDisabled();

		fireEvent.click(submitBtn);
		expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("服务器拒绝建注");
	});

	it("blocks submit when leg 2 in singles mode is in dead_zone or tax-cliff API errors (fail-closed)", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 31,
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
		server.use(http.post("*/api/v1/tax-cliff/evaluate", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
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
});
