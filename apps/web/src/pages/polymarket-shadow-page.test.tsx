import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import type { PolymarketShadowMarket } from "../api/goalx";
import { server } from "../mocks/server";
import { PolymarketShadowPage } from "./polymarket-shadow-page";

function renderShadow() {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={qc}>
			<PolymarketShadowPage embedded />
		</QueryClientProvider>,
	);
}

test("renders honest empty state when no Polymarket shadow tape recorded", async () => {
	renderShadow();
	expect(await screen.findByText("当前尚无已录制 Polymarket 影子快照")).toBeVisible();
	expect(screen.getByTestId("polymarket-shadow-caliber")).toHaveTextContent("零钱包");
});

test("renders recorded shadow ladders read-only with semantic isolation lock", async () => {
	const sample: PolymarketShadowMarket[] = [
		{
			market_id: "pm-1",
			fixture_id: 1,
			title: "Arsenal to advance",
			contract_semantics: "to_advance",
			comparable_to_90m_had: false,
			rules_hash: "0123456789abcdef",
			postponement_clause: "If postponed >48 hours, refunds.",
			fee_bps: 0,
			observed_at: "2026-12-25T18:00:00Z",
			bids: [{ price: 0.55, size_usdc: 200 }],
			asks: [{ price: 0.57, size_usdc: 500 }],
			vwap_ladder: [
				{
					notional_usdc: 500,
					vwap_price: 0.57,
					filled_usdc: 500,
					unfilled_usdc: 0,
					fully_filled: true,
					slippage_vs_top: 0,
				},
			],
			fair_prob_90m: null,
			lag_seconds: null,
			net_edge: null,
			scoring_eligible: false,
		},
	];
	server.use(http.get("*/api/v1/polymarket/shadow", () => HttpResponse.json(sample)));

	renderShadow();
	expect(await screen.findByTestId("semantic-ladder-pm-1")).toBeVisible();
	expect(screen.getByTestId("vwap-edge-pm-1")).toHaveTextContent("—（语义隔离）");
	expect(screen.queryByRole("button", { name: /买|卖|下单|Buy|Sell|Trade/i })).toBeNull();
});
