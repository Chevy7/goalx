import { describe, expect, it } from "vitest";
import { buildMultiMarketTimelineOption, filterTimelinePoints } from "./multi-market-timeline-option";

const POINTS = [
	{ captured_at: "2026-12-26T00:00:00Z", pinnacle_prob: 0.55, crown_prob: 0.54, jc_prob: 0.5 },
	{ captured_at: "2026-12-26T12:00:00Z", pinnacle_prob: 0.58, crown_prob: 0.57, jc_prob: 0.51 },
	{ captured_at: "2026-12-26T13:30:00Z", pinnacle_prob: 0.62, crown_prob: 0.6, jc_prob: 0.53 },
];

const ANCHORS = [
	{ at: "2026-12-26T12:45:00Z", label: "-75m 官方首发", kind: "lineup_75m" as const },
	{ at: "2026-12-26T13:55:00Z", label: "SaleStop 停售锚", kind: "salestop" as const },
];

describe("buildMultiMarketTimelineOption", () => {
	it("filters points cleanly by all/24h/2h window", () => {
		expect(filterTimelinePoints(POINTS, "all")).toHaveLength(3);
		expect(filterTimelinePoints(POINTS, "24h")).toHaveLength(3);
		expect(filterTimelinePoints(POINTS, "2h")).toHaveLength(2);
	});

	it("attaches in-window markLines via numeric index and drops out-of-window anchors", () => {
		const option = buildMultiMarketTimelineOption(POINTS, ANCHORS, "all", "dark");
		const series = option.series as Array<{
			name: string;
			markLine?: { data: Array<{ name: string; xAxis: number }> };
		}>;
		expect(series).toHaveLength(3);
		expect(series[0]?.markLine?.data.map((m) => m.name)).toEqual(["-75m 官方首发"]);
		expect(typeof series[0]?.markLine?.data[0]?.xAxis).toBe("number");

		// 跨日同 HH:MM 不碰撞：xAxis 含日期
		const crossDay = buildMultiMarketTimelineOption(
			[
				{ captured_at: "2026-12-25T12:00:00Z", jc_prob: 0.5 },
				{ captured_at: "2026-12-26T12:00:00Z", jc_prob: 0.55 },
			],
			[{ at: "2026-12-26T12:00:00Z", label: "day2", kind: "salestop" }],
			"all",
			"light",
		);
		const xData = (crossDay.xAxis as { data: string[] }).data;
		expect(xData[0]).not.toBe(xData[1]);
		expect(
			(crossDay.series as Array<{ markLine?: { data: Array<{ xAxis: number }> } }>)[0]?.markLine?.data[0]?.xAxis,
		).toBe(1);
	});

	it("handles empty points, invalid timestamps, and light theme gracefully", () => {
		expect(filterTimelinePoints([], "2h")).toEqual([]);
		expect(filterTimelinePoints([{ captured_at: "bad-date" }], "2h")).toHaveLength(1);
		expect(filterTimelinePoints([{ captured_at: "2026-12-26T00:00:00Z" }], "2h")).toHaveLength(1);
		const emptyOpt = buildMultiMarketTimelineOption([], ANCHORS, "all", "light");
		expect((emptyOpt.series as Array<{ data: unknown[] }>)[0]?.data).toEqual([]);
		const badAnchor = buildMultiMarketTimelineOption(
			[{ captured_at: "2026-12-26T00:00:00Z", pinnacle_prob: null, crown_prob: null, jc_prob: null }],
			[{ at: "invalid", label: "bad", kind: "injury_alert" }],
			"all",
			"light",
		);
		expect((badAnchor.series as Array<{ markLine?: unknown }>)[0]?.markLine).toBeUndefined();
	});
});
