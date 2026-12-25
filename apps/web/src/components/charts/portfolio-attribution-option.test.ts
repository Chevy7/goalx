import { describe, expect, test } from "vitest";
import {
	buildAttributionWaterfallOption,
	buildDualEquityCurveOption,
	computeFourStepAttribution,
} from "./portfolio-attribution-option";

describe("portfolio-attribution-option (Rule U5)", () => {
	test("exact 4-step closure matches Rule U5 primary example within ±¥0.01", () => {
		const res = computeFourStepAttribution({
			theoreticalEv: 620,
			slippageDelta: 0,
			clvAdjustment: -110,
			taxDeducted: 0,
			realizedAfterTaxPnl: 840,
		});
		expect(res.luckResidual).toBe(330);
		expect(Math.abs(res.closureError)).toBeLessThanOrEqual(0.01);

		const opt = buildAttributionWaterfallOption(res, "light");
		const series = opt.series as Array<{ name: string; data: Array<number | { value: number }> }>;
		expect(series).toHaveLength(2);
		const barValues = (series[0]?.data ?? []).map((d) => (typeof d === "number" ? d : d.value));
		expect(barValues).toStrictEqual([620, 0, -110, 0, 330, 840]);
		expect(series[1]?.data).toStrictEqual([620, 620, 510, 510, 840, 840]);
		const xData = (opt.xAxis as { data: string[] }).data;
		expect(xData).toHaveLength(6);
		expect(xData[5]).toBe("税后净盈亏");
	});

	test("dual equity curve builds pre-tax dashed and after-tax solid series", () => {
		const opt = buildDualEquityCurveOption(
			[
				{ date: "2026-12-01", preTaxValue: 1000, afterTaxValue: 1000 },
				{ date: "2026-12-02", preTaxValue: 1200, afterTaxValue: 1120 },
			],
			"dark",
		);
		const series = opt.series as Array<{ name: string; data: number[] }>;
		expect(series).toHaveLength(2);
		expect(series[0]?.name).toBe("税前净值");
		expect(series[0]?.data).toEqual([1000, 1200]);
		expect(series[1]?.name).toBe("税后净值");
		expect(series[1]?.data).toEqual([1000, 1120]);
	});
});
