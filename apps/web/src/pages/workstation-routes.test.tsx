import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { basketActions, basketStore } from "../lib/basket-store";
import { nextSaleStopCountdown } from "../lib/workstation-store";
import { router } from "../router";

const LEGACY_REDIRECTS: readonly { from: string; expectedPath: string; expectedSearch: Record<string, string> }[] = [
	{ from: "/", expectedPath: "/desk", expectedSearch: { view: "tape" } },
	{ from: "/today", expectedPath: "/desk", expectedSearch: { view: "tape" } },
	{ from: "/fixtures", expectedPath: "/desk", expectedSearch: { view: "tape" } },
	{ from: "/markets", expectedPath: "/desk", expectedSearch: { view: "tape", venue: "sporttery" } },
	{
		from: "/markets/had",
		expectedPath: "/desk",
		expectedSearch: { view: "tape", venue: "sporttery", marketGroup: "had_hhad" },
	},
	{
		from: "/markets/goals",
		expectedPath: "/desk",
		expectedSearch: { view: "tape", venue: "sporttery", marketGroup: "goals" },
	},
	{ from: "/markets/pool", expectedPath: "/desk", expectedSearch: { view: "pool" } },
	{ from: "/markets/pool4", expectedPath: "/desk", expectedSearch: { view: "pool", poolGame: "goals4" } },
	{ from: "/bets", expectedPath: "/portfolio", expectedSearch: { tab: "lifecycle" } },
	{ from: "/paper-account", expectedPath: "/portfolio", expectedSearch: { tab: "attribution", mode: "paper" } },
	{ from: "/bankroll", expectedPath: "/portfolio", expectedSearch: { tab: "ledger", mode: "live" } },
	{ from: "/history", expectedPath: "/portfolio", expectedSearch: { tab: "history" } },
	{ from: "/validation", expectedPath: "/lab", expectedSearch: { tab: "lifecycle" } },
	{ from: "/accuracy", expectedPath: "/lab", expectedSearch: { tab: "calibration" } },
	{ from: "/review", expectedPath: "/lab", expectedSearch: { tab: "review" } },
	{ from: "/settings", expectedPath: "/ops", expectedSearch: { tab: "sentinel" } },
];

describe("Workstation v3 legacy redirects & SaleStop countdown", () => {
	it("redirects all 15 legacy routes and root without losing basket draft", async () => {
		basketActions.setHadLegs([
			{
				fixture_id: 1,
				match_code: "周三001",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: "2026-12-26T12:00:00Z",
				selection: "h",
				odds: 2.42,
				single_eligible: true,
				request_id: "req-keep-1",
			},
		]);

		for (const entry of LEGACY_REDIRECTS) {
			await router.navigate({ to: entry.from });
			expect(router.state.location.pathname).toBe(entry.expectedPath);
			for (const [k, v] of Object.entries(entry.expectedSearch)) {
				expect((router.state.location.search as Record<string, unknown>)[k]).toBe(v);
			}
			expect(basketStore.getSnapshot().hadLegs).toHaveLength(1);
			expect(basketStore.getSnapshot().hadLegs[0]?.request_id).toBe("req-keep-1");
		}
	});

	it("preserves validated query params on legacy redirects (S1)", async () => {
		const paramCases = [
			{
				from: "/markets/pool",
				search: { market: "pick9", period: "26180" },
				expectedPath: "/desk",
				expectedSearch: { view: "pool", market: "pick9", period: "26180" },
			},
			{
				from: "/fixtures",
				search: { date: "2026-12-26", q: "Arsenal" },
				expectedPath: "/desk",
				expectedSearch: { view: "tape", date: "2026-12-26", q: "Arsenal" },
			},
			{
				from: "/bets",
				search: { mode: "live", status: "open" },
				expectedPath: "/portfolio",
				expectedSearch: { tab: "lifecycle", mode: "live", status: "open" },
			},
			{
				from: "/validation",
				search: { runId: 7 },
				expectedPath: "/lab",
				expectedSearch: { tab: "lifecycle", runId: 7 },
			},
		] as const;

		for (const item of paramCases) {
			await router.navigate({ to: item.from, search: item.search });
			expect(router.state.location.pathname).toBe(item.expectedPath);
			expect(router.state.location.search).toMatchObject(item.expectedSearch);
		}
	});

	it("does not overwrite global basket.mode on /paper-account redirect or /portfolio history toggle (C1)", async () => {
		const { default: userEvent } = await import("@testing-library/user-event");
		const user = userEvent.setup();
		basketActions.setMode("live");

		await router.navigate({ to: "/paper-account" });
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		await screen.findByTestId("portfolio-tabs");
		expect(basketStore.getSnapshot().mode).toBe("live");

		await router.navigate({ to: "/portfolio", search: { tab: "history" } });
		const modePaper = await screen.findByTestId("mode-paper", undefined, { timeout: 5000 });
		await user.click(modePaper);
		expect(router.state.location.search).toMatchObject({ tab: "history", mode: "paper" });
		expect(basketStore.getSnapshot().mode).toBe("live");
		basketActions.setMode("paper");
	});

	it("renders /ops sentinel tabs cleanly without nested landmarks", async () => {
		await router.navigate({ to: "/ops", search: { tab: "adjudication" } });
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		expect(await screen.findByTestId("ops-panel-adjudication")).toBeInTheDocument();
		expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
	});

	it("computes SaleStop countdown in Asia/Shanghai time", () => {
		// 2026-12-25 13:45:00 UTC === 2026-12-25 21:45:00 CST (15m to SaleStop -> urgent)
		const urgent = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 13, 45, 0));
		expect(urgent.urgent).toBe(true);
		expect(urgent.stopped).toBe(false);
		expect(urgent.label).toContain("00:15");

		// 2026-12-25 14:30:00 UTC === 2026-12-25 22:30:00 CST (stopped)
		const stopped = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 14, 30, 0));
		expect(stopped.stopped).toBe(true);
	});

	it("supports j/k quick-inspector structured focus without hijacking Enter on interactive controls (C2/D1)", async () => {
		const { default: userEvent } = await import("@testing-library/user-event");
		const user = userEvent.setup();
		await router.navigate({ to: "/desk", search: { view: "tape" } });
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		const rows = await screen.findAllByTestId("fixtures-row");
		expect(rows.length).toBeGreaterThan(0);
		for (const row of rows) row.scrollIntoView = () => {};
		await user.keyboard("j");
		const focusedCard = await screen.findByTestId("dock-focused-fixture");
		expect(focusedCard).toHaveTextContent("周六001");
		expect(focusedCard).toHaveTextContent("阿森纳");
		expect(focusedCard).toHaveTextContent("切尔西");
		expect(rows[0]).toHaveAttribute("data-focused", "true");

		// Enter on a focused button must not hijack navigation into /fixtures/$id
		const cmdTrigger = screen.getByTestId("cmdk-trigger");
		cmdTrigger.focus();
		await user.keyboard("{Enter}");
		expect(await screen.findByTestId("command-palette")).toBeInTheDocument();
		expect(router.state.location.pathname).toBe("/desk");
		await user.keyboard("{Escape}");

		await user.keyboard("k");
		expect(screen.getByTestId("dock-focused-fixture")).toBeInTheDocument();
	});

	it("supports PitTimeMachineBar toggle/apply/exit and preserves dockTab=slip when legs are staged", async () => {
		const { default: userEvent } = await import("@testing-library/user-event");
		const { workstationActions, workstationStore } = await import("../lib/workstation-store");
		const user = userEvent.setup();

		basketActions.setHadLegs([
			{
				fixture_id: 1,
				match_code: "周六001",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: "2026-12-26T12:00:00Z",
				selection: "h",
				odds: 2.1,
				single_eligible: true,
				request_id: "keep-slip-1",
			},
		]);
		workstationActions.setDockTab("slip");

		await router.navigate({ to: "/desk", search: { view: "tape" } });
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);
		const rows = await screen.findAllByTestId("fixtures-row");
		for (const row of rows) row.scrollIntoView = () => {};

		// Pressing j with staged legs must NOT steal dockTab away from slip
		await user.keyboard("j");
		expect(workstationStore.getSnapshot().dockTab).toBe("slip");

		// Open PitTimeMachineBar, enter Beijing datetime and apply, then exit
		await user.click(screen.getByTestId("pit-time-machine-toggle"));
		const input = await screen.findByTestId("pit-datetime-input");
		await user.clear(input);
		await user.type(input, "2026-12-26T18:00");
		await user.click(screen.getByTestId("pit-apply-btn"));
		expect(await screen.findByTestId("pit-replay-banner")).toBeInTheDocument();
		await user.click(screen.getByTestId("pit-bar-exit"));
		expect(screen.queryByTestId("pit-replay-banner")).not.toBeInTheDocument();

		// Pressing Enter on non-interactive body after focusing a row navigates to /fixtures/$id
		await user.keyboard("j");
		await user.keyboard("{Enter}");
		expect(router.state.location.pathname).toMatch(/^\/fixtures\/\d+$/);
		basketActions.clearUnifiedLegs();
	});
});
