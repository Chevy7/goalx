import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import { server } from "../mocks/server";
import { MarketPool6Page } from "./market-pool6-page";

function renderPool6() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={qc}>
			<MarketPool6Page embedded />
		</QueryClientProvider>,
	);
}

test("MarketPool6Page renders empty state when no htft6 periods exist", async () => {
	server.use(
		http.get("*/api/v1/pool/periods", () => HttpResponse.json([])),
		http.get("*/api/v1/pool-sync/status", () => HttpResponse.json({ last_run: null })),
	);
	renderPool6();
	expect(await screen.findByText("暂无已同步的六场半全场（98）期次。")).toBeInTheDocument();
});

test("MarketPool6Page renders periods, switches period, renders matches, and triggers sync", async () => {
	let synced = false;
	server.use(
		http.get("*/api/v1/pool-sync/status", () =>
			HttpResponse.json({
				last_run: {
					observed_at: "2027-01-01T10:00:00+00:00",
					source: "sporttery",
				},
			}),
		),
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json([
				{ period_no: "27002", market_code: "htft6", status: "on_sale" },
				{ period_no: "27001", market_code: "htft6", status: "finished" },
				{ period_no: "27000", market_code: "htft6", status: "unknown" },
			]),
		),
		http.get("*/api/v1/pool/periods/:periodNo", ({ params }) => {
			if (params["periodNo"] === "27001") {
				return HttpResponse.json({
					period_no: "27001",
					market_code: "htft6",
					status: "finished",
					sales_deadline: "2027-01-01T12:00:00+00:00",
					matches: [],
				});
			}
			return HttpResponse.json({
				period_no: "27002",
				market_code: "htft6",
				status: "on_sale",
				sales_deadline: "2027-01-02T12:00:00+00:00",
				matches: [
					{
						match_seq: 1,
						league: "英超",
						home_team: "阿森纳",
						away_team: "切尔西",
						kickoff_utc: "2027-01-02T15:00:00+00:00",
					},
					{
						match_seq: 2,
						league: null,
						home_team: "利物浦",
						away_team: "曼城",
						kickoff_utc: "2027-01-02T17:30:00+00:00",
					},
				],
			});
		}),
		http.post("*/api/v1/pool-sync/run", () => {
			synced = true;
			return HttpResponse.json({ ok: true });
		}),
	);

	const user = userEvent.setup();
	renderPool6();
	expect(await screen.findByText(/最近同步/)).toBeInTheDocument();
	expect(await screen.findAllByTestId("pool6-match-row")).toHaveLength(2);
	expect(screen.getByText("—")).toBeInTheDocument();

	await user.selectOptions(screen.getByTestId("pool6-period-select"), "27001");
	expect(await screen.findByText("该期次暂无场次明细。")).toBeInTheDocument();

	await user.click(screen.getByRole("button", { name: "同步官方期次" }));
	await waitFor(() => expect(synced).toBe(true));
});

test("MarketPool6Page renders error states for periods and detail queries", async () => {
	server.use(
		http.get("*/api/v1/pool/periods", () => HttpResponse.json({ detail: "boom" }, { status: 500 })),
		http.get("*/api/v1/pool-sync/status", () => HttpResponse.json({ last_run: null })),
	);
	const view = renderPool6();
	expect(await screen.findByText("六场半全场期次读取失败。")).toBeInTheDocument();
	view.unmount();

	server.use(
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json([{ period_no: "27009", market_code: "htft6", status: "on_sale" }]),
		),
		http.get("*/api/v1/pool/periods/:periodNo", () => HttpResponse.json({ detail: "err" }, { status: 500 })),
	);
	renderPool6();
	expect(await screen.findByText("期次详情加载失败。")).toBeInTheDocument();
});

test("MarketPool6Page renders rollover state summary and 9-way htft6 probabilities without wheel builder", async () => {
	server.use(
		http.get("*/api/v1/pool-sync/status", () => HttpResponse.json({ last_run: null })),
		http.get("*/api/v1/pool/periods", () =>
			HttpResponse.json([{ period_no: "27302", market_code: "htft6", status: "on_sale" }]),
		),
		http.get("*/api/v1/pool/periods/:periodNo", () =>
			HttpResponse.json({
				period_no: "27302",
				pool_period_id: 9801,
				sales_deadline: "2027-01-09T14:00:00+00:00",
				caliber: "六场半全场每场对半场×全场九态（hh..aa）择一；9 项概率总和恒为 1.0。",
				pool_regime: "active",
				effective_return_ratio: 0.872,
				state: {
					sales_amount: 3_500_000,
					rollover_in: 1_250_000,
					prize_tiers: null,
					published_at: "2027-01-08T10:00:00+00:00",
					source: "sporttery-carryover",
				},
				matches: [
					{
						match_seq: 1,
						league: "英超",
						home_team: "阿森纳",
						away_team: "切尔西",
						kickoff_utc: "2027-01-09T15:00:00+00:00",
						fixture_id: 101,
						selections: [
							{ code: "hh", label: "胜胜", prob: 0.281, prob_source: "model" },
							{ code: "hd", label: "胜平", prob: 0.062, prob_source: "model" },
							{ code: "ha", label: "胜负", prob: 0.025, prob_source: "model" },
							{ code: "dh", label: "平胜", prob: 0.214, prob_source: "model" },
							{ code: "dd", label: "平平", prob: 0.168, prob_source: "model" },
							{ code: "da", label: "平负", prob: 0.089, prob_source: "model" },
							{ code: "ah", label: "负胜", prob: 0.031, prob_source: "model" },
							{ code: "ad", label: "负平", prob: 0.045, prob_source: "model" },
							{ code: "aa", label: "负负", prob: 0.085, prob_source: "model" },
						],
					},
					{
						match_seq: 2,
						league: "意甲",
						home_team: "AC米兰",
						away_team: "国际米兰",
						kickoff_utc: "2027-01-09T19:45:00+00:00",
						fixture_id: null,
						selections: [
							{ code: "hh", label: "胜胜", prob: null, prob_source: "none" },
							{ code: "hd", label: "胜平", prob: null, prob_source: "none" },
							{ code: "ha", label: "胜负", prob: null, prob_source: "none" },
							{ code: "dh", label: "平胜", prob: null, prob_source: "none" },
							{ code: "dd", label: "平平", prob: null, prob_source: "none" },
							{ code: "da", label: "平负", prob: null, prob_source: "none" },
							{ code: "ah", label: "负胜", prob: null, prob_source: "none" },
							{ code: "ad", label: "负平", prob: null, prob_source: "none" },
							{ code: "aa", label: "负负", prob: null, prob_source: "none" },
						],
					},
				],
			}),
		),
	);

	renderPool6();
	const stateSummary = await screen.findByTestId("pool6-state-summary");
	expect(stateSummary).toHaveTextContent("滚存 ¥125.0 万");
	expect(stateSummary).toHaveTextContent("销量 ¥350.0 万");
	expect(stateSummary).toHaveTextContent("87.2%");

	const summaries = await screen.findAllByTestId("pool6-hafu-summary");
	expect(summaries).toHaveLength(2);
	expect(summaries[0]).toHaveTextContent("首选 胜胜 28.1%");
	expect(summaries[0]).toHaveTextContent("平胜 21%");
	expect(summaries[0]).toHaveTextContent("负负 9%");
	expect(summaries[1]).toHaveTextContent("暂无模型概率");

	// Anti-overengineering invariant: keep lightweight inspection only (no slip submit button).
	expect(screen.queryByRole("button", { name: /建纸面池票|生成复式|缩水优化/ })).not.toBeInTheDocument();
});
