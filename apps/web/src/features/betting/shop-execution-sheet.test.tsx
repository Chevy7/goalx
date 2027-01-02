import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";
import type { Bet } from "../../api/types";
import { mockEvaluateTaxCliff } from "../../mocks/handlers";
import { server } from "../../mocks/server";
import { ShopExecutionSheet } from "./shop-execution-sheet";

const SAMPLE_BET: Bet = {
	id: 901,
	slip_id: null,
	mode: "live",
	market_kind: "fixed",
	purchased: false,
	decision_stage: "draft",
	stake: 2488,
	actual_stake: null,
	strategy_version: "w2-11",
	placed_at: null,
	locked_at: null,
	created_at: "2026-12-25T12:00:00Z",
	status: "open",
	payout: null,
	profit: null,
	settled_at: null,
	legs: [
		{
			fixture_id: 101,
			market_code: "hhad",
			selection_code: "h",
			locked_odds: 2.42,
			goal_line: -1,
			match_code: "周六001",
			home_team: "阿森纳",
			away_team: "切尔西",
		},
		{ fixture_id: 104, market_code: "had", selection_code: "h", locked_odds: 1.66 },
	],
	review: null,
	ev_snapshot: { prob_model: 0.27, prob_consensus: 0.27, ev_model: 0.0846, ev_consensus: 0.0846 },
	conservative_prob: 0.27,
	walk_away_floor: 3.71,
	tax_group: "2026-12-26",
	price_source: null,
	edge_source: null,
	clv: null,
	client_request_id: null,
	execution_receipt: null,
};

function renderSheet(bet: Bet | null, onRecorded = vi.fn()) {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(
		<QueryClientProvider client={client}>
			<ShopExecutionSheet bet={bet} open={bet !== null} onOpenChange={vi.fn()} onRecorded={onRecorded} />
		</QueryClientProvider>,
	);
}

describe("ShopExecutionSheet", () => {
	it("shows Walk-Away Odds Floor 3.71 and records purchased slippage receipt", async () => {
		const onRecorded = vi.fn();
		renderSheet(SAMPLE_BET, onRecorded);

		expect(screen.getByText("周六001")).toBeInTheDocument();
		expect(screen.getByText("阿森纳 vs 切尔西")).toBeInTheDocument();
		expect(screen.getByText("场次 #104")).toBeInTheDocument();

		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("≥ 3.71");
		});
		const oddsInput = screen.getByTestId("shop-terminal-odds");
		fireEvent.change(oddsInput, { target: { value: "3.92" } });
		expect(screen.getByTestId("shop-floor-verdict")).toHaveAttribute("data-below-floor", "false");

		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		await waitFor(() => {
			expect(onRecorded).toHaveBeenCalledWith(expect.stringContaining("已回录实票 @3.92"));
		});
	});

	it("flags odds below floor and records aborted_below_floor without charging bankroll", async () => {
		const onRecorded = vi.fn();
		renderSheet(SAMPLE_BET, onRecorded);

		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("≥ 3.71");
		});
		fireEvent.change(screen.getByTestId("shop-terminal-odds"), { target: { value: "3.65" } });
		expect(screen.getByTestId("shop-floor-verdict")).toHaveAttribute("data-below-floor", "true");
		expect(screen.getByTestId("shop-floor-verdict")).toHaveTextContent("跌破正边际红线");

		fireEvent.click(screen.getByTestId("shop-abort-below-floor"));
		await waitFor(() => {
			expect(onRecorded).toHaveBeenCalledWith(expect.stringContaining("跌破红线弃单"));
		});
	});

	it("shows honest missing-snapshot message when conservative_prob is absent even if legacy ev_snapshot exists", async () => {
		renderSheet({
			...SAMPLE_BET,
			id: 902,
			mode: "paper",
			conservative_prob: null,
			walk_away_floor: null,
			ev_snapshot: { prob_model: 0.45, prob_consensus: 0.44, ev_model: 0.08, ev_consensus: 0.056 },
		});
		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("缺概率快照");
		});
		expect(screen.getByTestId("shop-printed-stake")).toBeDisabled();
	});

	it("Ex-H5.1: shows @2.50 floor for non-HAD live bet, isolates tax_group from unrelated open bets, and persists walk_away_floor", async () => {
		const cliffRequests: Array<Record<string, unknown>> = [];
		let capturedReceipt: Record<string, unknown> | null = null;
		server.use(
			http.get("*/api/v1/bets/tax-group-exposure", () =>
				HttpResponse.json({
					tax_free_threshold: 10000,
					open_tax_group_exposure: { "2027-01-02": 9600 },
					groups: [
						{
							tax_group: "2027-01-02",
							open_bets_n: 1,
							conservative_gross_prize: 9600,
							remaining_tax_free_headroom: 400,
						},
					],
					open_bets: [
						{
							bet_id: 777,
							tax_group: "2027-01-02",
							stake: 4800,
							gross_prize: 9600,
							legs: [{ fixture_id: 99, market_code: "had", selection_code: "h", goal_line: null }],
						},
					],
				}),
			),
			http.post("*/api/v1/tax-cliff/evaluate", async ({ request }) => {
				const body = (await request.json()) as Parameters<typeof mockEvaluateTaxCliff>[0];
				cliffRequests.push(body as unknown as Record<string, unknown>);
				return HttpResponse.json(mockEvaluateTaxCliff(body));
			}),
			http.post("*/api/v1/bets/:betId/execution-receipt", async ({ params, request }) => {
				const body = (await request.json()) as Record<string, unknown>;
				capturedReceipt = body;
				return HttpResponse.json(
					{
						id: 55,
						bet_id: Number(params["betId"]),
						slip_id: null,
						outcome: "aborted_below_floor",
						decision_joint_odds: 2.65,
						walk_away_floor: (body["walk_away_floor"] as number | null) ?? null,
						terminal_odds: Number(body["terminal_odds"]),
						slippage_odds: -0.25,
						slippage_ev_delta: null,
						printed_stake: null,
						printed_at: "2027-01-03T11:00:00Z",
						bankroll_delta: 0,
						expected_payout: null,
						note: null,
						recorded_at: "2027-01-03T11:00:01Z",
					},
					{ status: 201 },
				);
			}),
		);

		const crsLiveBet: Bet = {
			id: 950,
			slip_id: null,
			mode: "live",
			market_kind: "fixed",
			purchased: false,
			decision_stage: "draft",
			stake: 400,
			actual_stake: null,
			strategy_version: "v401-t05",
			placed_at: null,
			locked_at: null,
			created_at: "2027-01-03T10:00:00Z",
			status: "open",
			payout: null,
			profit: null,
			settled_at: null,
			legs: [
				{
					fixture_id: 308,
					market_code: "crs",
					selection_code: "2:1",
					locked_odds: 2.65,
					match_code: "周日008",
					business_date: "2027-01-03",
					kickoff_utc: "2027-01-03T13:00:00Z",
					home_team: "利物浦",
					away_team: "热刺",
				},
			],
			review: null,
			ev_snapshot: null,
			conservative_prob: 0.4,
			walk_away_floor: 2.5,
			price_source: "live_backfill",
			edge_source: null,
			clv: null,
			client_request_id: null,
			execution_receipt: null,
		};

		const onRecorded = vi.fn();
		renderSheet(crsLiveBet, onRecorded);

		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("≥ 2.50");
		});
		expect(cliffRequests.length).toBeGreaterThan(0);
		expect(cliffRequests[cliffRequests.length - 1]).toMatchObject({
			same_group_existing_prize: 0,
			conservative_prob: 0.4,
		});

		fireEvent.change(screen.getByTestId("shop-terminal-odds"), { target: { value: "2.40" } });
		expect(screen.getByTestId("shop-floor-verdict")).toHaveAttribute("data-below-floor", "true");
		expect(screen.getByTestId("shop-floor-verdict")).toHaveTextContent("跌破正边际红线");

		fireEvent.click(screen.getByTestId("shop-abort-below-floor"));
		await waitFor(() => {
			expect(onRecorded).toHaveBeenCalledWith(expect.stringContaining("跌破红线弃单"));
		});
		expect(capturedReceipt).toMatchObject({
			outcome: "aborted_below_floor",
			terminal_odds: 2.4,
			walk_away_floor: 2.5,
		});
	});

	it("validates odd stake and surfaces server 409 conflict cleanly", async () => {
		const onRecorded = vi.fn();
		renderSheet(SAMPLE_BET, onRecorded);
		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("≥ 3.71");
		});
		fireEvent.change(screen.getByTestId("shop-printed-stake"), { target: { value: "2489" } });
		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		expect(await screen.findByTestId("shop-receipt-error")).toHaveTextContent("偶数整数倍");

		// Restore valid even stake and invalid terminal odds.
		fireEvent.change(screen.getByTestId("shop-printed-stake"), { target: { value: "2488" } });
		fireEvent.change(screen.getByTestId("shop-terminal-odds"), { target: { value: "0.9" } });
		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		expect(await screen.findByTestId("shop-receipt-error")).toHaveTextContent("> 1.00");

		// Valid purchase, then duplicate triggers 409 error.
		fireEvent.change(screen.getByTestId("shop-terminal-odds"), { target: { value: "3.95" } });
		fireEvent.change(screen.getByTestId("shop-receipt-note"), { target: { value: "实体店出票" } });
		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		await waitFor(() => {
			expect(onRecorded).toHaveBeenCalledTimes(1);
		});
		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		expect(await screen.findByTestId("shop-receipt-error")).toHaveTextContent("已存在执行回执");
	});

	it("WC-05: supports leg-by-leg parlay printed odds with ¥2 base-ticket banker's rounding and auto-advances continuous queue", async () => {
		const betA: Bet = {
			...SAMPLE_BET,
			id: 910,
			stake: 100,
			legs: [
				{
					fixture_id: 101,
					market_code: "had",
					selection_code: "h",
					locked_odds: 2.0,
					match_code: "周六001",
					home_team: "阿森纳",
					away_team: "布莱顿",
				},
				{
					fixture_id: 104,
					market_code: "had",
					selection_code: "h",
					locked_odds: 1.5,
					match_code: "周六002",
					home_team: "利物浦",
					away_team: "狼队",
				},
			],
		};
		const betB: Bet = {
			...SAMPLE_BET,
			id: 911,
			stake: 50,
			legs: [
				{
					fixture_id: 105,
					market_code: "had",
					selection_code: "h",
					locked_odds: 1.85,
					match_code: "周六003",
					home_team: "拜仁",
					away_team: "多特",
				},
			],
		};

		const onRecorded = vi.fn();
		const onSelectBet = vi.fn();
		const onOpenChange = vi.fn();
		const client = new QueryClient({
			defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
		});
		const { rerender } = render(
			<QueryClientProvider client={client}>
				<ShopExecutionSheet
					bet={betA}
					queue={[betA, betB]}
					onSelectBet={onSelectBet}
					open
					onOpenChange={onOpenChange}
					onRecorded={onRecorded}
				/>
			</QueryClientProvider>,
		);

		expect(screen.getByTestId("shop-queue-progress")).toHaveTextContent("队列 1 / 2");

		// 逐腿输入 1.95 × 1.48，¥100（50 倍）：基础票 2 * 1.95 * 1.48 = 5.772 -> 5.77，50 * 5.77 = ¥288.50
		fireEvent.change(screen.getByTestId("shop-leg-odds-101"), { target: { value: "1.95" } });
		fireEvent.change(screen.getByTestId("shop-leg-odds-104"), { target: { value: "1.48" } });
		expect(screen.getByTestId("shop-terminal-odds")).toHaveValue(2.886);

		await waitFor(() => {
			expect(screen.getByTestId("shop-expected-payout")).toHaveTextContent("¥5.77");
			expect(screen.getByTestId("shop-expected-payout")).toHaveTextContent("¥288.50");
		});

		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		await waitFor(() => {
			expect(onSelectBet).toHaveBeenCalledWith(betB);
		});
		expect(onOpenChange).not.toHaveBeenCalledWith(false);
		expect(onRecorded).toHaveBeenCalledWith(expect.stringContaining("已自动切至下一张 #911"));

		// 队列推进到第 2 张后确认出票 -> 队列完结自动收起抽屉
		rerender(
			<QueryClientProvider client={client}>
				<ShopExecutionSheet
					bet={betB}
					queue={[betA, betB]}
					onSelectBet={onSelectBet}
					open
					onOpenChange={onOpenChange}
					onRecorded={onRecorded}
				/>
			</QueryClientProvider>,
		);
		expect(screen.getByTestId("shop-queue-progress")).toHaveTextContent("队列 2 / 2");
		fireEvent.click(screen.getByTestId("shop-confirm-purchased"));
		await waitFor(() => {
			expect(onOpenChange).toHaveBeenCalledWith(false);
		});
	});
});
