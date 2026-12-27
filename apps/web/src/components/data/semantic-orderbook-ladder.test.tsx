import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import {
	formatLagBadge,
	PolymarketSynthesisPanel,
	SemanticOrderbookLadder,
	type SemanticOrderbookMarket,
} from "./semantic-orderbook-ladder";

const MARKET_90M: SemanticOrderbookMarket = {
	market_id: "m1-90m",
	title: "Arsenal vs Bayern (90m Home Win)",
	contract_semantics: "90m_3way",
	comparable_to_90m_had: true,
	rules_hash: "abcdef1234567890",
	postponement_clause: "If postponed >48 hours, resolves 50-50.",
	observed_at: "2026-12-25T18:45:00Z",
	bids: [{ price: 0.51, size_usdc: 200 }],
	asks: [
		{ price: 0.52, size_usdc: 120 },
		{ price: 0.53, size_usdc: 350 },
		{ price: 0.55, size_usdc: 800 },
	],
	vwap_ladder: [
		{
			notional_usdc: 100,
			vwap_price: 0.52,
			filled_usdc: 100,
			unfilled_usdc: 0,
			fully_filled: true,
			slippage_vs_top: 0,
			net_edge: 0.03,
		},
		{
			notional_usdc: 500,
			vwap_price: 0.5288,
			filled_usdc: 500,
			unfilled_usdc: 0,
			fully_filled: true,
			slippage_vs_top: 0.0088,
			net_edge: 0.0012,
		},
		{
			notional_usdc: 2000,
			vwap_price: 0.5416,
			filled_usdc: 1270,
			unfilled_usdc: 730,
			fully_filled: false,
			slippage_vs_top: 0.0216,
			net_edge: -0.0116,
		},
	],
	fee_bps: 200,
	fair_prob_90m: 0.55,
};

const MARKET_TO_ADVANCE: SemanticOrderbookMarket = {
	...MARKET_90M,
	market_id: "m2-adv",
	title: "Arsenal to Advance",
	contract_semantics: "to_advance",
	comparable_to_90m_had: false,
	postponement_clause: null,
};

test("90m_3way ladder renders exact 500 USDC VWAP, edge, postponement clause, and zero order controls", async () => {
	render(<SemanticOrderbookLadder market={MARKET_90M} />);

	expect(screen.getByTestId("semantic-lock-m1-90m")).toHaveTextContent("90m_3way · 同口径可对标");
	expect(screen.getByTestId("vwap-price-m1-90m")).toHaveTextContent("0.5288");
	// Displays backend single-source fee-adjusted net_edge (+0.12pp, not gross +2.12pp)
	expect(screen.getByTestId("vwap-edge-m1-90m")).toHaveTextContent("+0.12pp");
	expect(screen.getByTestId("postponement-note-m1-90m")).toHaveTextContent("50-50");

	await userEvent.click(screen.getByTestId("vwap-size-m1-90m-2000"));
	expect(screen.getByTestId("vwap-price-m1-90m")).toHaveTextContent("0.5416（深度不足）");

	expect(screen.queryByRole("button", { name: /买|卖|下单|Buy|Sell|Trade/i })).toBeNull();
});

test("to_advance ladder enforces semantic isolation lock and never subtracts 90m probability", () => {
	render(<SemanticOrderbookLadder market={MARKET_TO_ADVANCE} />);

	expect(screen.getByTestId("semantic-lock-m2-adv")).toHaveTextContent("to_advance · 含加时点球禁止与90m胜率直比");
	expect(screen.getByTestId("vwap-edge-m2-adv")).toHaveTextContent("—（语义隔离）");
});

test("PolymarketSynthesisPanel renders 3-way overround, partial depth, Yes/No savings, and lag badge", () => {
	expect(formatLagBadge(undefined, "insufficient_history")).toBe("历史不足");
	expect(formatLagBadge(null, "no_sharp_jump")).toBe("无显著跳变");
	expect(formatLagBadge(null, "unfollowed")).toBe("尚未跟随");
	expect(formatLagBadge(null, "semantic_isolated")).toBe("语义隔离");
	expect(formatLagBadge(42, "followed")).toBe("尖锐领先 42s");
	expect(formatLagBadge(-40, "pm_leads")).toBe("PM领先 40s");
	expect(formatLagBadge(135, "sharp_leads")).toBe("尖锐领先 2m");
	expect(formatLagBadge(5, "in_sync")).toBe("同步 (5s)");

	const { unmount } = render(
		<PolymarketSynthesisPanel
			synthesis={{
				comparable_to_90m_had: true,
				primary_semantics: "90m_3way",
				total_top5_depth_usdc: 5400,
				lag_seconds: 135,
				lag_status: "sharp_leads",
				overround_ladder: [
					{ notional_usdc: 500, overround: 0.024, sum_vwap: 1.024, partial_depth: false },
					{ notional_usdc: 2000, overround: null, partial_depth: true, missing_outcomes: ["d"] },
				],
				outcomes: [
					{
						outcome: "h",
						yes_vwap_500: 0.538,
						yes_full_500: true,
						no_vwap_500: 0.47,
						no_full_500: true,
						split_others_vwap_500: 0.492,
						split_others_full_500: true,
						best_complement_route: "buy_no",
						complement_savings_pp: 2.2,
						net_edge_500: 0.022,
					},
					{
						outcome: "d",
						yes_vwap_500: 0.246,
						yes_full_500: false,
						no_vwap_500: 0.76,
						split_others_vwap_500: 0.78,
						best_complement_route: "split",
						complement_savings_pp: null,
						net_edge_500: -0.01,
					},
				],
			}}
		/>,
	);
	expect(screen.getByTestId("pm-synthesis-lag")).toHaveTextContent("尖锐领先 2m");
	expect(screen.getByTestId("pm-overround-val-500")).toHaveTextContent("2.40%");
	expect(screen.getByTestId("pm-overround-partial-2000")).toHaveTextContent("缺 平局");
	expect(screen.getByTestId("pm-equiv-h")).toHaveTextContent("省 2.20pp（买 No）");
	expect(screen.getByTestId("pm-equiv-d")).toHaveTextContent("-1.00pp");

	render(
		<SemanticOrderbookLadder
			market={{
				...MARKET_90M,
				market_id: "m-lag",
				lag_seconds: 135,
				lag_status: "sharp_leads",
			}}
		/>,
	);
	expect(screen.getByTestId("lag-badge-m-lag")).toHaveTextContent("尖锐领先 PM");
	unmount();

	render(
		<PolymarketSynthesisPanel
			synthesis={{
				comparable_to_90m_had: false,
				primary_semantics: "to_advance",
				overround_ladder: [],
				outcomes: [],
			}}
		/>,
	);
	expect(screen.getByTestId("pm-synthesis-semantics")).toHaveTextContent("to_advance · 语义隔离");
});
