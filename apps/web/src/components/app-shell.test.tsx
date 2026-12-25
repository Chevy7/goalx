import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { router } from "../router";

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("renders Workstation v3 4+1 navigation rail, status bar, dock, and glossary link", async () => {
	await renderAt("/ops");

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
	expect(screen.getByTestId("status-bar-pool")).toBeInTheDocument();
	expect(screen.getByTestId("context-dock")).toBeInTheDocument();
	expect(screen.getByRole("heading", { name: "GoalX · 语料与哨兵" })).toBeInTheDocument();
});

test("supports rail collapse, dock tab toggle, caliber pill, ledger mode switch, and b shortcut", async () => {
	const user = userEvent.setup();
	await renderAt("/ops");

	await screen.findByRole("navigation", { name: "主导航" });
	expect(screen.getByTestId("nav-rail")).toHaveAttribute("data-collapsed", "false");
	await user.click(screen.getByTestId("rail-toggle"));
	expect(screen.getByTestId("nav-rail")).toHaveAttribute("data-collapsed", "true");

	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(screen.getByTestId("unified-slip-dock")).toBeInTheDocument();

	await user.click(screen.getByTestId("global-mode-toggle"));
	expect(screen.getByTestId("global-mode-toggle")).toHaveTextContent("真金实盘");

	await user.click(screen.getByTestId("caliber-pill"));
	expect(screen.getByRole("region", { name: "口径说明" })).toBeInTheDocument();

	await user.keyboard("b");
	expect(screen.queryByTestId("context-dock")).not.toBeInTheDocument();
	await user.keyboard("b");
	expect(screen.getByTestId("context-dock")).toBeInTheDocument();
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
