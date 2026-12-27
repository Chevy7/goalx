import { describe, expect, it } from "vitest";
import { classifyBookGroup, computeBookDevig, computeOddsMovement, sortBooksByGroup } from "./book-devig";

describe("book-devig (WC-02 / Ex-A2)", () => {
	it("Ex-A2: proportional 3-way de-vig gives 0.0pp deviation on 90% return-rate soft book and flags real >=5pp divergence", () => {
		const consensus = { h: 0.5, d: 0.25, a: 0.25 };

		// Soft book: 1.80 / 3.60 / 3.60 -> M = 10/9 = 1.1111, returnRate = 90.0%, de-vigged = 0.50 / 0.25 / 0.25
		const soft = computeBookDevig({ h: 1.8, d: 3.6, a: 3.6 }, consensus);
		expect(soft.complete).toBe(true);
		expect(soft.returnRate).toBeCloseTo(0.9, 6);
		expect((soft.implied?.h ?? 0) + (soft.implied?.d ?? 0) + (soft.implied?.a ?? 0)).toBeCloseTo(1.0, 6);
		expect(soft.deviation.h).toBeCloseTo(0.0, 6);
		expect(soft.deviation.d).toBeCloseTo(0.0, 6);
		expect(soft.deviation.a).toBeCloseTo(0.0, 6);
		expect(soft.flagged).toEqual({ h: null, d: null, a: null });

		// Divergent book: 1.65 / 3.90 / 4.80 -> M = 1.070804, de-vigged H = 0.565987 (+6.6pp >= 5pp)
		const divergent = computeBookDevig({ h: 1.65, d: 3.9, a: 4.8 }, consensus);
		expect(divergent.complete).toBe(true);
		expect(divergent.returnRate).toBeCloseTo(1 / (1 / 1.65 + 1 / 3.9 + 1 / 4.8), 6);
		expect((divergent.implied?.h ?? 0) + (divergent.implied?.d ?? 0) + (divergent.implied?.a ?? 0)).toBeCloseTo(1.0, 6);
		expect(divergent.deviation.h).toBeCloseTo(0.065987, 5);
		expect(divergent.deviation.a).toBeCloseTo(-0.055442, 5);
		expect(divergent.flagged.h).toBe("up");
		expect(divergent.flagged.d).toBeNull();
		expect(divergent.flagged.a).toBe("down");
	});

	it("Ex-A2 boundary: incomplete 2-way book refuses bare 1/odds deviation and marks incomplete", () => {
		const incomplete = computeBookDevig({ h: 1.95, d: null, a: 3.75 }, { h: 0.5, d: 0.25, a: 0.25 });
		expect(incomplete.complete).toBe(false);
		expect(incomplete.returnRate).toBeNull();
		expect(incomplete.implied).toBeNull();
		expect(incomplete.deviation).toEqual({ h: null, d: null, a: null });
		expect(incomplete.flagged).toEqual({ h: null, d: null, a: null });
	});

	it("sorts sharp anchors first, mainstream second, soft/other third, and computes movement arrows honestly", () => {
		expect(classifyBookGroup("srct:1x2:177", "Pinnacle")).toBe("sharp");
		expect(classifyBookGroup("cid47", null)).toBe("sharp");
		expect(classifyBookGroup("cid147", null)).toBe("other");
		expect(classifyBookGroup("odds_api:bet365", "Bet365")).toBe("mainstream");
		expect(classifyBookGroup("odds_api:softbook", null)).toBe("other");

		const sorted = sortBooksByGroup([
			{ book: "odds_api:softbook", name: null },
			{ book: "odds_api:bet365", name: "Bet365" },
			{ book: "srct:1x2:177", name: "Pinnacle" },
		]);
		expect(sorted.map((b) => b.book)).toEqual(["srct:1x2:177", "odds_api:bet365", "odds_api:softbook"]);

		expect(computeOddsMovement(2.0, 1.85)).toEqual({ direction: "down", delta: -0.15 });
		expect(computeOddsMovement(1.85, 2.0)).toEqual({ direction: "up", delta: 0.15 });
		expect(computeOddsMovement(1.9, 1.9)).toBeNull();
		expect(computeOddsMovement(null, 1.9)).toBeNull();
	});
});
