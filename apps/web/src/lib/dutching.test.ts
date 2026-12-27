import { describe, expect, test } from "vitest";
import { allocateDutchingStakes, singleBaseTicketPayoutYuan } from "./dutching";

describe("allocateDutchingStakes (Ex-A4 同场互斥荷兰赌离散 ¥2 配比)", () => {
	test("银行家半偶舍入与非法赔率边界：四舍六入五成双、赔率 <= 1 拒绝、同回报平局决胜", () => {
		// 2 * 1.1225 = 2.245 -> 224.5 分 (floor=224 偶 -> 2.24)；2 * 1.1275 = 2.255 -> 225.5 分 (floor=225 奇 -> 2.26)
		expect(singleBaseTicketPayoutYuan(1.1225)).toBe(2.24);
		expect(singleBaseTicketPayoutYuan(1.1275)).toBe(2.26);

		const badOdds = allocateDutchingStakes(
			[
				{ code: "2", odds: 1.0 },
				{ code: "3", odds: 3.5 },
			],
			10,
		);
		expect(badOdds.ok).toBe(false);

		// 等赔率同毛回报平局决胜分支
		const tied = allocateDutchingStakes(
			[
				{ code: "2", odds: 3.0 },
				{ code: "3", odds: 3.0 },
			],
			10,
		);
		expect(tied.ok).toBe(true);
	});

	test("Ex-A4 主实例：TTG 2球 @3.40 + 3球 @3.80，预算 ¥100 → ¥52 / ¥48（全为 ¥2 偶数元）", () => {
		const res = allocateDutchingStakes(
			[
				{ code: "2", label: "2球", odds: 3.4 },
				{ code: "3", label: "3球", odds: 3.8 },
			],
			100,
		);
		expect(res.ok).toBe(true);
		if (!res.ok) return;
		expect(res.totalStake).toBe(100);
		expect(res.allocations).toHaveLength(2);
		expect(res.allocations[0]).toMatchObject({
			code: "2",
			stake: 52,
			multiple: 26,
			grossPayout: 176.8,
			netProfit: 76.8,
		});
		expect(res.allocations[1]).toMatchObject({
			code: "3",
			stake: 48,
			multiple: 24,
			grossPayout: 182.4,
			netProfit: 82.4,
		});
		expect(res.minGrossPayout).toBeCloseTo(176.8, 2);
		expect(res.maxGrossPayout).toBeCloseTo(182.4, 2);
		expect(res.minNetProfit).toBeCloseTo(76.8, 2);
		expect(res.maxNetProfit).toBeCloseTo(82.4, 2);
		// 有效综合隐含赔率 = 1 / (1/3.4 + 1/3.8) ≈ 1.7944
		expect(res.effectiveOdds).toBeCloseTo(1 / (1 / 3.4 + 1 / 3.8), 4);
	});

	test("Ex-A4 相邻边界：预算不足以每项至少 ¥2（选 3 项预算 ¥4）或非偶数预算 → 明确拒绝不静默给 ¥0/奇数", () => {
		const underBudget = allocateDutchingStakes(
			[
				{ code: "1:0", odds: 6.5 },
				{ code: "2:0", odds: 8.0 },
				{ code: "2:1", odds: 8.5 },
			],
			4,
		);
		expect(underBudget.ok).toBe(false);
		if (!underBudget.ok) {
			expect(underBudget.reason).toContain("¥6");
		}

		const oddBudget = allocateDutchingStakes(
			[
				{ code: "2", odds: 3.4 },
				{ code: "3", odds: 3.8 },
			],
			55,
		);
		expect(oddBudget.ok).toBe(false);

		const singleOnly = allocateDutchingStakes([{ code: "2", odds: 3.4 }], 20);
		expect(singleOnly.ok).toBe(false);
	});

	test("不变量：任意合法配比每项 stake >= 2 且为偶数元，总和 <= B", () => {
		const res = allocateDutchingStakes(
			[
				{ code: "1:0", odds: 6.2 },
				{ code: "2:0", odds: 7.5 },
				{ code: "2:1", odds: 8.25 },
				{ code: "1:1", odds: 6.0 },
			],
			46,
		);
		expect(res.ok).toBe(true);
		if (!res.ok) return;
		expect(res.totalStake).toBeLessThanOrEqual(46);
		for (const item of res.allocations) {
			expect(item.stake).toBeGreaterThanOrEqual(2);
			expect(item.stake % 2).toBe(0);
		}
	});
});
