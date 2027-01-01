import { describe, expect, it } from "vitest";
import {
	areTaxLegsCompatible,
	computeConditionalGroupPrize,
	formatTicketCommand,
	taxGroupForLegs,
} from "./tax-exposure";

describe("tax-exposure (MD-02 / Ex-1)", () => {
	it("computes tax group from latest match_code business_date", () => {
		expect(
			taxGroupForLegs([
				{ business_date: "2026-12-27", kickoff_utc: "2026-12-27T12:00:00Z" },
				{ business_date: "2026-12-28", kickoff_utc: "2026-12-27T23:00:00Z" },
			]),
		).toBe("2026-12-28");
	});

	it("handles same-group stacking, same-fixture mutex, and cross-group isolation", () => {
		const openBets = [
			{
				bet_id: 1,
				tax_group: "2026-12-27",
				stake: 4000,
				gross_prize: 8000,
				legs: [{ fixture_id: 8, market_code: "had", selection_code: "h" }],
			},
			{
				bet_id: 2,
				tax_group: "2026-12-27",
				stake: 4000,
				gross_prize: 8000,
				legs: [{ fixture_id: 15, market_code: "had", selection_code: "h" }],
			},
		];
		// Draft on fixture 15 away win: excludes bet #2 (mutex), keeps bet #1 (different fixture)
		expect(
			computeConditionalGroupPrize(openBets, "2026-12-27", [
				{ fixture_id: 15, market_code: "had", selection_code: "a" },
			]),
		).toBe(8000);
		// Cross-day group 2026-12-28: 0 occupied
		expect(
			computeConditionalGroupPrize(openBets, "2026-12-28", [
				{ fixture_id: 15, market_code: "had", selection_code: "a" },
			]),
		).toBe(0);
		// Exclude self when evaluating open bet in ShopExecutionSheet
		expect(
			computeConditionalGroupPrize(
				openBets,
				"2026-12-27",
				[{ fixture_id: 8, market_code: "had", selection_code: "h" }],
				1,
			),
		).toBe(8000);
		expect(
			areTaxLegsCompatible(
				{ fixture_id: 15, market_code: "had", selection_code: "h" },
				{ fixture_id: 15, market_code: "crs", selection_code: "0:1" },
			),
		).toBe(false);
		expect(
			areTaxLegsCompatible(
				{ fixture_id: 15, market_code: "had", selection_code: "h" },
				{ fixture_id: 15, market_code: "crs", selection_code: "2:1" },
			),
		).toBe(true);
	});

	it("formats standardized offline ticket command text", () => {
		expect(
			formatTicketCommand({
				betId: 42,
				legs: [
					{ match_code: "周六012", market: "had", selection: "h", odds: 1.85 },
					{ match_code: "周六019", market: "hhad", selection: "a", goal_line: -1, odds: 1.62 },
				],
				stake: 50,
				walkAwayFloor: 2.94,
			}),
		).toBe(
			"[竞彩建议 #42] 周六012 主胜 @1.85 × 周六019 让负(-1) @1.62 | 2串1 | 25倍 合计¥50 | 最低可买联合赔率红线 ≥2.94（低于 @2.94 停打）",
		);
		expect(
			areTaxLegsCompatible(
				{ fixture_id: 15, market_code: "hhad", selection_code: "h", goal_line: -1 },
				{ fixture_id: 15, market_code: "crs", selection_code: "0:0" },
			),
		).toBe(false);
		expect(
			areTaxLegsCompatible(
				{ fixture_id: 15, market_code: "ttg", selection_code: "0" },
				{ fixture_id: 15, market_code: "crs", selection_code: "1:0" },
			),
		).toBe(false);
		expect(
			formatTicketCommand({
				betId: 43,
				legs: [{ match_code: "周日001", market: "ttg", selection: "2", odds: 3.4 }],
				stake: 20,
			}),
		).toContain("单关 | 10倍 合计¥20");
		expect(
			formatTicketCommand({
				betId: 44,
				legs: [
					{ match_code: "周日002", market: "ttg", selection: "7", odds: 15.0 },
					{ match_code: "周日003", market: "crs", selection: "h_other", odds: 20.0 },
				],
				stake: 4,
			}),
		).toContain("7+球");
		expect(
			formatTicketCommand({
				betId: 45,
				legs: [
					{ match_code: "周日004", market: "crs", selection: "d_other", odds: 12.0 },
					{ match_code: "周日005", market: "crs", selection: "a_other", odds: 18.0 },
					{ match_code: "周日006", market: "crs", selection: "2:1", odds: 8.5 },
				],
				stake: 6,
			}),
		).toContain("平其他");
		expect(
			formatTicketCommand({
				betId: 46,
				legs: [{ match_code: "周日007", market: "hhad", selection: "h", goal_line: 1, odds: 1.5 }],
				stake: 10,
			}),
		).toContain("让胜(+1)");
		expect(
			formatTicketCommand({
				betId: 47,
				legs: [{ match_code: "周日008", market: "hhad", selection: "d", odds: 3.3 }],
				stake: 10,
			}),
		).toContain("让平");
		expect(
			computeConditionalGroupPrize(
				[
					{
						bet_id: 10,
						tax_group: "2026-12-27",
						stake: 1000,
						gross_prize: 3000,
						legs: [{ fixture_id: 20, market_code: "had", selection_code: "h" }],
					},
					{
						bet_id: 11,
						tax_group: "2026-12-27",
						stake: 1000,
						gross_prize: 4000,
						legs: [{ fixture_id: 20, market_code: "had", selection_code: "a" }],
					},
					{
						bet_id: 12,
						tax_group: "2026-12-27",
						stake: 100,
						gross_prize: 500,
						legs: [
							{ fixture_id: 21, market_code: "had", selection_code: "h" },
							{ fixture_id: 22, market_code: "had", selection_code: "h" },
						],
					},
				],
				"2026-12-27",
				[],
			),
		).toBe(4500);
		expect(taxGroupForLegs([{ business_date: null, kickoff_utc: "2026-12-27T18:00:00Z" }])).toBe("2026-12-28");
	});
});
