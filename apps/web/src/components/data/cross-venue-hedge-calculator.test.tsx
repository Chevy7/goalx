import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CrossVenueHedgeCalculator } from "./cross-venue-hedge-calculator";
import type { SemanticOrderbookMarket } from "./semantic-orderbook-ladder";

const SAMPLE_MARKETS: SemanticOrderbookMarket[] = [
	{
		market_id: "pm-h",
		outcome: "h",
		title: "主胜 90m",
		contract_semantics: "90m_3way",
		comparable_to_90m_had: true,
		rules_hash: "abcdef1234567890",
		fee_bps: 0,
		observed_at: "2026-12-27T10:00:00Z",
		bids: [
			{ price: 0.52, size_usdc: 2000 },
			{ price: 0.5, size_usdc: 2000 },
		],
		asks: [{ price: 0.54, size_usdc: 2000 }],
	},
	{
		market_id: "pm-d",
		outcome: "d",
		title: "平局 90m",
		contract_semantics: "90m_3way",
		comparable_to_90m_had: true,
		rules_hash: "abcdef1234567890",
		fee_bps: 0,
		observed_at: "2026-12-27T10:00:00Z",
		bids: [{ price: 0.25, size_usdc: 1000 }],
		asks: [{ price: 0.27, size_usdc: 1000 }],
	},
];

describe("CrossVenueHedgeCalculator", () => {
	it("requires explicit FX rate, computes schemes including tax >10k, and switches selection", () => {
		render(
			<CrossVenueHedgeCalculator
				markets={SAMPLE_MARKETS}
				defaultSelection="h"
				defaultStakeCny={6000}
				defaultLockedOdds={2.2}
			/>,
		);
		expect(screen.getByTestId("hedge-blocked-reason")).toHaveTextContent("汇率");

		fireEvent.change(screen.getByTestId("hedge-fx-rate"), { target: { value: "7.0" } });
		expect(screen.getByTestId("hedge-ready-output")).toHaveTextContent("含税");
		expect(screen.getByTestId("hedge-scheme-equalized_pnl")).toBeInTheDocument();
		expect(screen.getByTestId("hedge-scheme-break_even_stop")).toBeInTheDocument();

		fireEvent.change(screen.getByTestId("hedge-stake"), { target: { value: "1000" } });
		fireEvent.change(screen.getByTestId("hedge-odds"), { target: { value: "2.0" } });
		fireEvent.change(screen.getByTestId("hedge-selection"), { target: { value: "d" } });
		expect(screen.getByTestId("hedge-ready-output")).toHaveTextContent("平局");

		fireEvent.change(screen.getByTestId("hedge-selection"), { target: { value: "a" } });
		expect(screen.getByTestId("hedge-blocked-reason")).toHaveTextContent("无可用深度");
	});
});
