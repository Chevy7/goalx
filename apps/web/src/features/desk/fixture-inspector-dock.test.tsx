import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import { basketActions } from "../../lib/basket-store";
import { workstationActions } from "../../lib/workstation-store";
import { researchFixture } from "../../mocks/handlers";
import { server } from "../../mocks/server";
import { FixtureInspectorDock } from "./fixture-inspector-dock";

function renderInspector() {
	const rootRoute = createRootRoute();
	const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/", component: FixtureInspectorDock });
	const fixtureRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: "/fixtures/$id",
		component: () => <div>detail</div>,
	});
	const testRouter = createRouter({
		routeTree: rootRoute.addChildren([indexRoute, fixtureRoute]),
		history: createMemoryHistory({ initialEntries: ["/"] }),
	});
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={client}>
			<RouterProvider router={testRouter} />
		</QueryClientProvider>,
	);
}

beforeEach(() => {
	basketActions.clearUnifiedLegs();
	workstationActions.setFocusedFixture(null);
	workstationActions.setActiveAsOf(null);
});

describe("FixtureInspectorDock (MD-03)", () => {
	it("shows empty hint when no fixture is focused", async () => {
		renderInspector();
		expect(await screen.findByText(/在作战台点击任意行/)).toBeInTheDocument();
	});

	it("renders 5-clock freshness, Top-5 books, lineup/injuries, and disables picks in PIT replay", async () => {
		server.use(
			http.get("*/api/v1/fixtures/:id/research", () =>
				HttpResponse.json({
					...researchFixture,
					anchor_tier: "pinnacle",
					fair_prob: { h: 0.55, d: 0.25, a: 0.2 },
					half_npxg_card: {
						home_h1_npxg: 0.8,
						home_h2_npxg: 1.0,
						away_h1_npxg: 0.4,
						away_h2_npxg: 0.5,
						home_red_minutes: 0,
						away_red_minutes: 0,
						lineup_status: "confirmed",
						injuries: ["萨卡"],
						weather_summary: "晴",
					},
				}),
			),
		);
		workstationActions.setFocusedFixture({
			fixture_id: 1,
			match_code: "周六001",
			home_team: "阿森纳",
			away_team: "切尔西",
			competition: "英超",
		});
		workstationActions.setActiveAsOf("2026-12-27T08:00:00Z");

		renderInspector();
		expect(await screen.findByTestId("inspector-clocks")).toBeInTheDocument();
		expect(screen.getByTestId("inspector-books")).toBeInTheDocument();
		expect(screen.getByTestId("inspector-lineup")).toHaveTextContent("官方首发已确认");
		expect(screen.getByTestId("inspector-lineup")).toHaveTextContent("萨卡");
		expect(screen.getByText("平博尖锐锚")).toBeInTheDocument();
		expect(screen.getByTestId("inspector-pick-1-h")).toBeDisabled();
	});

	it("shows soft_only observe-only badge and expected lineup status", async () => {
		server.use(
			http.get("*/api/v1/fixtures/:id/research", () =>
				HttpResponse.json({
					...researchFixture,
					anchor_tier: "soft_only",
					half_npxg_card: {
						home_h1_npxg: null,
						home_h2_npxg: null,
						away_h1_npxg: null,
						away_h2_npxg: null,
						home_red_minutes: 0,
						away_red_minutes: 0,
						lineup_status: "expected",
						injuries: [],
						weather_summary: null,
					},
				}),
			),
		);
		workstationActions.setFocusedFixture({
			fixture_id: 2,
			match_code: "",
			home_team: "主",
			away_team: "客",
		});

		renderInspector();
		expect(await screen.findByTestId("inspector-lineup")).toHaveTextContent("预计首发");
		expect(screen.getByText("仅观察（无尖锐锚）")).toBeInTheDocument();
		expect(screen.getByText("国际场")).toBeInTheDocument();
	});

	it("renders Unpriced diagnostic_reference in neutral grayscale and disables quick picks", async () => {
		const clock = "2026-12-30T08:00:00Z";
		server.use(
			http.get("*/api/v1/fixtures/:id/research", () =>
				HttpResponse.json({
					...researchFixture,
					anchor_tier: "pinnacle",
					valuations: [
						{
							status: "unpriced",
							fixture_id: 1,
							market_code: "had",
							selection_code: "h",
							goal_line: null,
							valuation_id: "diag-insp-h",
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
								consensus_prob_point: 0.55,
								raw_price_delta_pct: 0.056,
								anchor_book_count: 2,
								blocking_reason_code: "calibration_missing",
							},
						},
					],
				}),
			),
		);
		workstationActions.setFocusedFixture({
			fixture_id: 1,
			match_code: "周三001",
			home_team: "阿森纳",
			away_team: "切尔西",
			competition: "英超",
		});

		const { container } = renderInspector();
		const diagBlock = await screen.findByTestId("inspector-diagnostic-ref");
		expect(diagBlock).toHaveClass("bg-surface-2", "border-border", "text-muted-foreground");
		expect(screen.getByTestId("inspector-blocking-badge")).toHaveTextContent("待校准认证");
		expect(diagBlock).toHaveTextContent("55.0%");
		expect(diagBlock).toHaveTextContent("+5.6%");
		expect(screen.getByTestId("inspector-pick-1-h")).toBeDisabled();
		expect(container.querySelector(".text-profit")).toBeNull();
		expect(container.querySelector(".bg-profit")).toBeNull();
		expect(container.querySelector(".border-profit")).toBeNull();
	});
});
