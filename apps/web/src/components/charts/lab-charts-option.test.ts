import { describe, expect, test } from "vitest";
import { buildCalibrationReliabilityOption, buildForestPlotOption } from "./lab-charts-option";

describe("lab-charts-option (Rule U5)", () => {
	test("builds diagonal reference line and sorted calibration bins", () => {
		const opt = buildCalibrationReliabilityOption(
			[
				{ mean_conf: 0.7, hit_rate: 0.65 },
				{ mean_conf: 0.3, hit_rate: 0.32 },
			],
			"light",
		);
		const series = opt.series as Array<{ name: string; data: number[][] }>;
		expect(series).toHaveLength(2);
		expect(series[0]?.data).toEqual([
			[0, 0],
			[100, 100],
		]);
		expect(series[1]?.data).toEqual([
			[30, 32],
			[70, 65],
		]);
	});

	test("builds ±2SE forest plot intervals and marks unready slices", () => {
		const opt = buildForestPlotOption(
			[
				{ label: "英超 had", diff: -0.012, se: 0.005, verdict_ready: true, n: 2100 },
				{ label: "荷甲 had", diff: -0.004, se: 0.01, verdict_ready: false, n: 400 },
			],
			"dark",
		);
		const yLabels = (opt.yAxis as { data: string[] }).data;
		expect(yLabels).toEqual(["英超 had", "荷甲 had（积累中）"]);
		const series = opt.series as Array<{ data: Array<null | { value: number }> }>;
		expect(series[0]?.data.map((d) => d?.value ?? null)).toEqual([-0.022, -0.024]);
		expect(series[2]?.data.map((d) => d?.value ?? null)).toEqual([-0.002, 0.016]);

		const noSe = buildForestPlotOption(
			[{ label: "意甲 had", diff: -0.005, se: null, verdict_ready: false, n: 10 }],
			"light",
		);
		const noSeSeries = noSe.series as Array<{ data: Array<null | { value: number }> }>;
		expect(noSeSeries[0]?.data).toEqual([null]);
		expect(noSeSeries[2]?.data).toEqual([null]);
	});
});
