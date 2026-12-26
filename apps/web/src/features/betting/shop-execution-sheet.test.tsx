import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Bet } from "../../api/goalx";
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

	it("shows honest missing-snapshot message when ev_snapshot is absent", async () => {
		renderSheet({ ...SAMPLE_BET, id: 902, mode: "paper", ev_snapshot: null });
		await waitFor(() => {
			expect(screen.getByTestId("walk-away-floor-value")).toHaveTextContent("缺概率快照");
		});
		expect(screen.getByTestId("shop-printed-stake")).toBeDisabled();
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
});
