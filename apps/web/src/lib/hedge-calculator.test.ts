import { describe, expect, it } from "vitest";
import { calculateCrossVenueHedge, type HedgeMarketInput } from "./hedge-calculator";

const COMPARABLE_HOME: HedgeMarketInput = {
	outcome: "h",
	contract_semantics: "90m_3way",
	comparable_to_90m_had: true,
	fee_bps: 0,
	bids: [
		{ price: 0.52, size_usdc: 500 },
		{ price: 0.5, size_usdc: 500 },
	],
};

describe("calculateCrossVenueHedge (MD-09 / Ex-4)", () => {
	it("blocks calculation when explicit FX rate is missing", () => {
		const res = calculateCrossVenueHedge({
			selection: "h",
			stakeCny: 1000,
			lockedOdds: 2.1,
			fxRateCnyPerUsdc: null,
			markets: [COMPARABLE_HOME],
		});
		expect(res.status).toBe("blocked");
		if (res.status === "blocked") {
			expect(res.reason).toContain("汇率");
		}
	});

	it("blocks non-90m_3way contracts under hard semantic lock", () => {
		const res = calculateCrossVenueHedge({
			selection: "h",
			stakeCny: 1000,
			lockedOdds: 2.1,
			fxRateCnyPerUsdc: 7.2,
			markets: [{ ...COMPARABLE_HOME, contract_semantics: "to_advance", comparable_to_90m_had: false }],
		});
		expect(res.status).toBe("blocked");
		if (res.status === "blocked") {
			expect(res.reason).toContain("to_advance");
		}
	});

	it("computes equalized_pnl and break_even_stop against synthetic No ladder", () => {
		const res = calculateCrossVenueHedge({
			selection: "h",
			stakeCny: 1000,
			lockedOdds: 2.1,
			fxRateCnyPerUsdc: 7.0,
			markets: [COMPARABLE_HOME],
		});
		expect(res.status).toBe("ready");
		if (res.status === "ready") {
			expect(res.jcNetPayoutIfHitCny).toBe(2100);
			const [eq, be] = res.schemes;
			expect(eq.kind).toBe("equalized_pnl");
			expect(eq.hedgeShares).toBe(300);
			expect(eq.pnlIfHitCny).toBeCloseTo(eq.pnlIfMissCny, 2);
			expect(be.kind).toBe("break_even_stop");
			expect(be.pnlIfMissCny).toBeCloseTo(0, 1);
		}
	});

	it("blocks invalid stake/odds, empty markets, and missing side depth, and applies tax & fee_bps", () => {
		expect(
			calculateCrossVenueHedge({
				selection: "h",
				stakeCny: 1,
				lockedOdds: 2.1,
				fxRateCnyPerUsdc: 7.2,
				markets: [COMPARABLE_HOME],
			}).status,
		).toBe("blocked");
		expect(
			calculateCrossVenueHedge({
				selection: "h",
				stakeCny: 1000,
				lockedOdds: 1.0,
				fxRateCnyPerUsdc: 7.2,
				markets: [COMPARABLE_HOME],
			}).status,
		).toBe("blocked");
		expect(
			calculateCrossVenueHedge({
				selection: "h",
				stakeCny: 1000,
				lockedOdds: 2.1,
				fxRateCnyPerUsdc: 7.2,
				markets: [],
			}).status,
		).toBe("blocked");
		expect(
			calculateCrossVenueHedge({
				selection: "a",
				stakeCny: 1000,
				lockedOdds: 2.1,
				fxRateCnyPerUsdc: 7.2,
				markets: [COMPARABLE_HOME],
			}).status,
		).toBe("blocked");

		// Gross payout > 10,000 triggers 20% tax; fee_bps applies; small depth marks filled=false
		const big = calculateCrossVenueHedge({
			selection: "h",
			stakeCny: 6000,
			lockedOdds: 2.5,
			fxRateCnyPerUsdc: 7.0,
			markets: [{ ...COMPARABLE_HOME, fee_bps: 50, bids: [{ price: 0.4, size_usdc: 100 }] }],
		});
		expect(big.status).toBe("ready");
		if (big.status === "ready") {
			expect(big.jcTaxCny).toBe(3000);
			expect(big.schemes[0].filled).toBe(false);
		}
	});
});
