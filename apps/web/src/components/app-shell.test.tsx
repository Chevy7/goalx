import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	Outlet,
	RouterProvider,
	useLocation,
} from "@tanstack/react-router";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { router } from "../router";
import { AppShell } from "./app-shell";

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("renders Workstation v3 4+1 navigation rail, status bar, dock collapse on /ops & /lab, and glossary link", async () => {
	const { unmount } = await renderAt("/ops");

	const primary = within(await screen.findByRole("navigation", { name: "主导航" }));
	expect(primary.getAllByRole("link").map((link) => link.textContent)).toEqual([
		"作战台",
		"单场深研",
		"票据与账本",
		"量化实验室",
		"语料与哨兵",
	]);
	expect(primary.getByRole("link", { name: "语料与哨兵" })).toHaveAttribute("aria-current", "page");

	const secondary = within(screen.getByRole("navigation", { name: "次级导航" }));
	expect(secondary.getAllByRole("link").map((link) => link.textContent)).toEqual(["词典"]);

	expect(screen.getByTestId("status-bar-sentinel")).toBeInTheDocument();
	expect(screen.getByTestId("status-bar-salestop")).toBeInTheDocument();
	expect(await screen.findByTestId("status-bar-pool")).toBeInTheDocument();
	// WC-01 & WC-09 / Ex-A8: /ops defaults right context-dock to collapsed on entry
	expect(screen.queryByTestId("context-dock")).not.toBeInTheDocument();
	expect(screen.getByRole("heading", { name: "GoalX · 语料与哨兵" })).toBeInTheDocument();
	unmount();

	// /desk defaults context-dock to open
	const deskView = await renderAt("/desk");
	await screen.findByRole("navigation", { name: "主导航" });
	expect(screen.getByTestId("context-dock")).toBeInTheDocument();
	deskView.unmount();

	// /lab defaults context-dock to collapsed
	const labView = await renderAt("/lab");
	await screen.findByRole("navigation", { name: "主导航" });
	expect(screen.queryByTestId("context-dock")).not.toBeInTheDocument();
	labView.unmount();
});

test("supports rail collapse, dock toggle on /ops via b shortcut, caliber pill, and ledger mode switch", async () => {
	const user = userEvent.setup();
	await renderAt("/ops");

	await screen.findByRole("navigation", { name: "主导航" });
	expect(screen.getByTestId("nav-rail")).toHaveAttribute("data-collapsed", "false");
	await user.click(screen.getByTestId("rail-toggle"));
	expect(screen.getByTestId("nav-rail")).toHaveAttribute("data-collapsed", "true");

	// Expand dock via keyboard 'b' on /ops, switch tab, then collapse back via 'b'
	expect(screen.queryByTestId("context-dock")).not.toBeInTheDocument();
	await user.keyboard("b");
	expect(screen.getByTestId("context-dock")).toBeInTheDocument();
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(screen.getByTestId("unified-slip-dock")).toBeInTheDocument();

	await user.click(screen.getByTestId("global-mode-toggle"));
	expect(screen.getByTestId("global-mode-toggle")).toHaveTextContent("真金实盘");

	await user.click(screen.getByTestId("caliber-pill"));
	expect(screen.getByRole("region", { name: "口径说明" })).toBeInTheDocument();

	await user.keyboard("b");
	expect(screen.queryByTestId("context-dock")).not.toBeInTheDocument();
});

test("marks active workspace cleanly across /desk, /portfolio, /lab, and /glossary", async () => {
	const { unmount } = await renderAt("/desk");
	const deskNav = within(await screen.findByRole("navigation", { name: "主导航" }));
	expect(deskNav.getByRole("link", { name: "作战台" })).toHaveAttribute("aria-current", "page");
	unmount();

	const second = await renderAt("/portfolio");
	const portfolioNav = within(await screen.findByRole("navigation", { name: "主导航" }));
	expect(portfolioNav.getByRole("link", { name: "票据与账本" })).toHaveAttribute("aria-current", "page");
	second.unmount();

	const third = await renderAt("/glossary");
	const secNav = within(await screen.findByRole("navigation", { name: "次级导航" }));
	expect(secNav.getByRole("link", { name: "词典" })).toHaveAttribute("aria-current", "page");
	for (const link of within(screen.getByRole("navigation", { name: "主导航" })).getAllByRole("link")) {
		expect(link).not.toHaveAttribute("aria-current");
	}
	third.unmount();
});

test("keeps the theme toggle in the global status bar", async () => {
	await renderAt("/ops");

	expect(await screen.findByRole("button", { name: "切换到暗色主题" })).toBeInTheDocument();
	expect(screen.queryByRole("button", { name: "切换到浅色主题" })).not.toBeInTheDocument();
});

test("covers status bar heartbeat, urgent auto-poll, active pool pill, shortcuts, and PIT replay exit", async () => {
	const { workstationActions } = await import("../lib/workstation-store");
	const user = userEvent.setup();
	const now = Date.now();
	workstationActions.setBoardSyncTelemetry(now - 10_000, now + 30 * 60_000);
	workstationActions.setActivePoolSummary({ gameLabel: "14场", periodNo: "26190" });
	workstationActions.setAutoPoll30s(false);
	workstationActions.setActiveAsOf(null);

	try {
		const { unmount } = await renderAt("/desk");
		const hb = await screen.findByTestId("status-bar-heartbeat");
		expect(hb).toHaveTextContent("同步");
		await user.click(hb);

		const pollBtn = screen.getByTestId("status-bar-auto-poll");
		expect(pollBtn).toHaveAttribute("aria-pressed", "false");
		expect(pollBtn).toHaveTextContent("30s 自动轮询");
		await user.click(pollBtn);
		expect(pollBtn).toHaveAttribute("aria-pressed", "true");
		expect(pollBtn).toHaveTextContent("30s 轮询中");

		const poolPill = screen.getByTestId("status-bar-pool");
		expect(poolPill).toHaveTextContent(/14场/);

		// Trigger global r shortcut (refresh) and / shortcut (command palette)
		await user.keyboard("r");
		await user.keyboard("/");
		expect(await screen.findByTestId("command-palette")).toBeInTheDocument();
		await user.keyboard("{Escape}");

		// Older sync shows minutes label
		workstationActions.setBoardSyncTelemetry(now - 180_000, now + 30 * 60_000);
		expect(await screen.findByTestId("status-bar-heartbeat")).toHaveTextContent("m 前");

		// PIT replay pauses poll and shows replay banner with exit button (test default fallback on /ops)
		unmount();
		const opsView = await renderAt("/ops");
		workstationActions.setActiveAsOf("2026-12-27T10:00:00Z");
		expect(await screen.findByTestId("pit-replay-banner")).toBeInTheDocument();
		expect(screen.getByTestId("status-bar-auto-poll")).toBeDisabled();
		expect(screen.getByTestId("status-bar-auto-poll")).toHaveTextContent("轮询已暂停");
		await user.click(screen.getByTestId("pit-replay-exit"));
		expect(screen.queryByTestId("pit-replay-banner")).not.toBeInTheDocument();
		opsView.unmount();
	} finally {
		workstationActions.setBoardSyncTelemetry(null, null);
		workstationActions.setActivePoolSummary(null);
		workstationActions.setAutoPoll30s(false);
		workstationActions.setActiveAsOf(null);
	}
});

test("OpsSentinelSync renders 彩池休市 when only finished periods exist and shows 滚存 badge on active rollover", async () => {
	const { HttpResponse, http } = await import("msw");
	const { server } = await import("../mocks/server");
	const { workstationActions } = await import("../lib/workstation-store");

	server.use(
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json([
				{
					id: 1,
					market_code: "ttt14",
					period_no: "26029",
					status: "finished",
					match_count: 14,
					first_kickoff_utc: "2026-12-20T12:00:00Z",
					last_kickoff_utc: "2026-12-20T20:00:00Z",
					sales_deadline: "2026-12-20T11:30:00Z",
					pool_regime: "dormant",
					bonus_yuan: 0,
					state: null,
				},
			]),
		),
	);

	try {
		const closedView = await renderAt("/desk");
		expect(await screen.findByTestId("status-bar-pool-closed")).toHaveTextContent("彩池休市");
		closedView.unmount();

		server.use(
			http.get("*/api/v1/pool/periods", () =>
				HttpResponse.json([
					{
						id: 2,
						market_code: "ttt14",
						period_no: "26030",
						status: "on_sale",
						match_count: 14,
						first_kickoff_utc: "2026-12-28T12:00:00Z",
						last_kickoff_utc: "2026-12-28T20:00:00Z",
						sales_deadline: "2026-12-28T11:30:00Z",
						pool_regime: "active",
						bonus_yuan: 0,
						state: {
							sales_amount: 42000000,
							rollover_in: 18500000,
							prize_tiers: null,
							published_at: null,
							source: "agent",
						},
					},
				]),
			),
		);

		const activeView = await renderAt("/desk");
		const poolCapsule = await screen.findByTestId("status-bar-pool");
		expect(poolCapsule).toHaveTextContent("26030");
		expect(poolCapsule).toHaveTextContent("滚存");
		activeView.unmount();
	} finally {
		workstationActions.setActivePoolSummary(null);
	}
});

test("Layer 1 ErrorBoundary isolates main view crashes while keeping rail, header, and dock interactive and resets on route change", async () => {
	const consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
	const user = userEvent.setup();
	let shouldThrow = true;

	function CrashingChild() {
		const loc = useLocation();
		if (shouldThrow) {
			throw new Error("boom-subview");
		}
		return <div data-testid="recovered-subview">已恢复视图 {loc.searchStr}</div>;
	}

	try {
		const rootRoute = createRootRoute({
			component: () => (
				<AppShell title="测试工作区" dockSlip={<div data-testid="dock-slip-live">选注坞正常可用</div>}>
					<Outlet />
				</AppShell>
			),
		});
		const portfolioRoute = createRoute({
			getParentRoute: () => rootRoute,
			path: "/portfolio",
			validateSearch: (search: Record<string, unknown>) => ({
				tab: typeof search["tab"] === "string" ? search["tab"] : undefined,
			}),
			component: CrashingChild,
		});
		const deskRoute = createRoute({
			getParentRoute: () => rootRoute,
			path: "/desk",
			component: () => <div data-testid="desk-landing">作战台首页</div>,
		});
		const testRouter = createRouter({
			routeTree: rootRoute.addChildren([portfolioRoute, deskRoute]),
			history: createMemoryHistory({ initialEntries: ["/portfolio?tab=ledger"] }),
		});
		await testRouter.load();
		const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
		render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={testRouter} />
			</QueryClientProvider>,
		);

		const alert = await screen.findByTestId("shell-error-boundary");
		expect(alert).toHaveAttribute("role", "alert");
		expect(alert).toHaveTextContent("boom-subview");

		// Left rail, header, and right dock remain mounted and interactive outside ErrorBoundary
		expect(screen.getByTestId("nav-rail")).toBeInTheDocument();
		expect(screen.getByTestId("global-mode-toggle")).toBeEnabled();
		await user.click(screen.getByTestId("global-mode-toggle"));
		expect(screen.getByTestId("global-mode-toggle")).toHaveTextContent("真金实盘");

		await user.click(screen.getByTestId("dock-tab-slip"));
		expect(screen.getByTestId("dock-slip-live")).toBeInTheDocument();

		// Retry button recovers when fault clears
		expect(screen.getByRole("link", { name: "返回作战台" })).toHaveAttribute("href", expect.stringContaining("/desk"));
		shouldThrow = false;
		await user.click(screen.getByRole("button", { name: "重试当前视图" }));
		expect(screen.queryByTestId("shell-error-boundary")).not.toBeInTheDocument();
		expect(screen.getByTestId("recovered-subview")).toBeInTheDocument();

		// Auto-reset on route/search change (query param change triggers resetKeys)
		shouldThrow = true;
		await testRouter.navigate({ to: "/portfolio", search: { tab: "attribution" } });
		expect(await screen.findByTestId("shell-error-boundary")).toBeInTheDocument();

		shouldThrow = false;
		await testRouter.navigate({ to: "/portfolio", search: { tab: "history" } });
		expect(await screen.findByTestId("recovered-subview")).toBeInTheDocument();
		expect(screen.queryByTestId("shell-error-boundary")).not.toBeInTheDocument();
	} finally {
		consoleErrorSpy.mockRestore();
	}
});
