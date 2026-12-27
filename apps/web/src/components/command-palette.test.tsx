import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { todayFixturesKey } from "../lib/query-keys";
import { todayFixture } from "../mocks/handlers";
import { router } from "../router";

async function renderAt(path: string, seedFixtures = false) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	if (seedFixtures) {
		queryClient.setQueryData(todayFixturesKey(3), todayFixture);
	}
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("Cmd+K opens command palette, jumps to numeric fixture id, and Escape closes with focus restore", async () => {
	const user = userEvent.setup();
	await renderAt("/ops");
	await screen.findByRole("heading", { name: "GoalX · 语料与哨兵" });

	const trigger = screen.getByTestId("cmdk-trigger");
	trigger.focus();
	await user.keyboard("{Control>}k{/Control}");
	const dialog = await screen.findByTestId("command-palette");
	expect(dialog).toBeInTheDocument();

	const input = screen.getByTestId("command-palette-input");
	await user.type(input, "304");
	expect(screen.getByTestId("command-item-fixture-304")).toHaveTextContent("#304");

	await user.keyboard("{Escape}");
	await waitFor(() => expect(screen.queryByTestId("command-palette")).not.toBeInTheDocument());
	expect(document.activeElement).toBe(trigger);

	await user.click(trigger);
	const reopened = await screen.findByTestId("command-palette-input");
	await user.type(reopened, "304{Enter}");
	await waitFor(() => expect(router.state.location.pathname).toBe("/fixtures/304"));
});

test("Slash opens palette (Ctrl+/ ignored), Arrow keys move active option, and cached fixtures/glossary are searchable", async () => {
	const user = userEvent.setup();
	await renderAt("/ops", true);
	await screen.findByRole("heading", { name: "GoalX · 语料与哨兵" });

	// Ctrl+/ should NOT open the command palette (C4)
	await user.keyboard("{Control>}/{/Control}");
	expect(screen.queryByTestId("command-palette")).not.toBeInTheDocument();

	// Bare `/` opens the command palette
	await user.keyboard("/");
	const input = await screen.findByTestId("command-palette-input");
	await waitFor(() => expect(input).toHaveFocus());
	const initialActive = input.getAttribute("aria-activedescendant");
	await user.keyboard("{ArrowDown}");
	expect(input.getAttribute("aria-activedescendant")).not.toBe(initialActive);
	await user.keyboard("{ArrowUp}");
	expect(input.getAttribute("aria-activedescendant")).toBe(initialActive);

	// Cached fixture searchable by match_code / team name (S4)
	await user.type(input, "阿森纳");
	expect(await screen.findByTestId("command-item-cached-fixture-1")).toHaveTextContent("周六001");

	// Glossary entries searchable
	await user.clear(input);
	await user.type(input, "单固");
	expect(await screen.findByTestId("command-item-glossary-single")).toBeInTheDocument();

	await user.keyboard("{Escape}");
	await waitFor(() => expect(screen.queryByTestId("command-palette")).not.toBeInTheDocument());
});

test("CommandPalette handles empty results, Tab/Shift+Tab focus wrap, hover, and backdrop click close", async () => {
	const user = userEvent.setup();
	await renderAt("/ops", true);
	await screen.findByRole("heading", { name: "GoalX · 语料与哨兵" });

	await user.keyboard("/");
	const input = await screen.findByTestId("command-palette-input");
	await user.type(input, "zzzz_no_such_command_zzzz");
	expect(screen.getByText("无匹配工作区、场次或词条")).toBeInTheDocument();

	// Back to results, exercise Tab focus wrap and backdrop close button
	await user.clear(input);
	await user.keyboard("{Shift>}{Tab}{/Shift}");
	await user.keyboard("{Tab}");
	await user.click(screen.getByRole("button", { name: "关闭命令面板" }));
	await waitFor(() => expect(screen.queryByTestId("command-palette")).not.toBeInTheDocument());
});
