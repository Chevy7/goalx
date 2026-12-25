import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, test, vi } from "vitest";
import { server } from "../mocks/server";
import { AccuracyPage } from "./accuracy-page";

const chartMock = { setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn() };
vi.mock("echarts/core", () => ({
	init: () => chartMock,
	use: vi.fn(),
}));

function renderAccuracy() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={qc}>
			<AccuracyPage embedded />
		</QueryClientProvider>,
	);
}

test("renders empty state honestly when no accuracy months exist", async () => {
	server.use(
		http.get("*/api/v1/accuracy/report", () =>
			HttpResponse.json({
				reading_rule: "n>=1800 且 |差|>2SE 才可定论",
				months: [],
			}),
		),
	);
	renderAccuracy();
	expect(await screen.findByText("尚无评分行——赛果落定后夜班结果链自动评分。")).toBeVisible();
});

test("renders calibration reliability and ±2SE forest charts alongside monthly rows", async () => {
	server.use(
		http.get("*/api/v1/accuracy/report", () =>
			HttpResponse.json({
				reading_rule: "n>=1800 且 |差|>2SE 才可定论",
				months: [
					{
						coverage: {
							month: "2026-12",
							covered: 120,
							total: 140,
							not_fd_league: 10,
							no_model: 5,
							no_mapping: 5,
							unknown: 0,
						},
						rows: [
							{
								month: "2026-12",
								market: "had",
								competition: null,
								n: 120,
								skipped: 0,
								model_metric: 0.201,
								model_logloss: 0.98,
								jc_baseline: 0.21,
								eu_baseline: 0.205,
								diff_jc: -0.009,
								diff_jc_se: 0.004,
								diff_eu: -0.004,
								diff_eu_se: 0.003,
								verdict_ready: false,
								cum_n_baseline: 120,
								calibration: [
									{ bin_index: 1, hit_rate: 0.3, mean_conf: 0.32, count: 40 },
									{ bin_index: 2, hit_rate: 0.62, mean_conf: 0.6, count: 80 },
								],
							},
						],
					},
				],
			}),
		),
	);
	renderAccuracy();
	expect(await screen.findByTestId("lab-calibration-charts")).toBeVisible();
	expect(screen.getByTestId("lab-reliability-chart")).toBeVisible();
	expect(screen.getByTestId("lab-forest-chart")).toBeVisible();
	expect(screen.getByTestId("accuracy-month-2026-12")).toHaveTextContent("120/140");
});
