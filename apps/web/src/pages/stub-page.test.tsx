import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { router } from "../router";

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("legacy /settings redirects to /ops sentinel ready-state panel", async () => {
	await renderAt("/settings");
	expect(await screen.findByRole("heading", { name: "GoalX · 语料与哨兵" })).toBeInTheDocument();
	expect(router.state.location.pathname).toBe("/ops");
	expect(await screen.findByTestId("ops-panel-sentinel")).toHaveTextContent("Ticket 10");
});
