/**
 * Pure ECharts option builders for /lab calibration reliability curve and
 * ±2SE accuracy forest plot (Ticket 18 / Rule U5).
 */

import { resolveChartPalette } from "../../lib/oklch";
import type { Theme } from "../../lib/theme";
import type { EChartsOption } from "./echarts";

export interface CalibrationBinInput {
	mean_conf: number;
	hit_rate: number;
	count?: number;
}

export interface ForestSliceInput {
	label: string;
	diff: number | null;
	se: number | null;
	verdict_ready: boolean;
	n: number;
}

export function buildCalibrationReliabilityOption(
	bins: readonly CalibrationBinInput[],
	theme: Theme = "light",
): EChartsOption {
	const palette = resolveChartPalette(theme);
	const ordered = [...bins].sort((a, b) => a.mean_conf - b.mean_conf);
	const points = ordered.map((b) => [Number((b.mean_conf * 100).toFixed(2)), Number((b.hit_rate * 100).toFixed(2))]);

	return {
		animation: false,
		tooltip: { trigger: "item" },
		grid: { left: 48, right: 16, top: 20, bottom: 32 },
		xAxis: {
			type: "value",
			min: 0,
			max: 100,
			name: "预测置信 (%)",
			nameLocation: "middle",
			nameGap: 22,
			axisLabel: { color: palette.muted, fontSize: 10 },
			splitLine: { lineStyle: { type: "dashed", opacity: 0.25 } },
		},
		yAxis: {
			type: "value",
			min: 0,
			max: 100,
			name: "实际命中 (%)",
			axisLabel: { color: palette.muted, fontSize: 10 },
			splitLine: { lineStyle: { type: "dashed", opacity: 0.25 } },
		},
		series: [
			{
				name: "理想对角线",
				type: "line",
				showSymbol: false,
				silent: true,
				lineStyle: { color: palette.muted, type: "dashed", width: 1 },
				data: [
					[0, 0],
					[100, 100],
				],
			},
			{
				name: "实测校准",
				type: "line",
				symbolSize: 7,
				lineStyle: { color: palette.primary, width: 2 },
				itemStyle: { color: palette.primary },
				data: points,
			},
		],
	};
}

export function buildForestPlotOption(slices: readonly ForestSliceInput[], theme: Theme = "light"): EChartsOption {
	const palette = resolveChartPalette(theme);
	const valid = slices.filter((s): s is ForestSliceInput & { diff: number } => s.diff !== null);
	const labels = valid.map((s) => (s.verdict_ready ? s.label : `${s.label}（积累中）`));
	// Omit ±2SE bounds when se is null (never fabricate zero-width intervals),
	// and mute unready slices across all 3 series.
	const lowData = valid.map((s) =>
		s.se === null
			? null
			: {
					value: Number((s.diff - 2 * s.se).toFixed(4)),
					itemStyle: { color: s.verdict_ready ? palette.secondary : palette.muted },
				},
	);
	const highData = valid.map((s) =>
		s.se === null
			? null
			: {
					value: Number((s.diff + 2 * s.se).toFixed(4)),
					itemStyle: { color: s.verdict_ready ? palette.secondary : palette.muted },
				},
	);
	const pointData = valid.map((s) => ({
		value: Number(s.diff.toFixed(4)),
		itemStyle: { color: s.verdict_ready ? palette.primary : palette.muted },
	}));

	return {
		animation: false,
		tooltip: { trigger: "axis" },
		legend: {
			top: 0,
			textStyle: { color: palette.muted, fontSize: 10 },
		},
		grid: { left: 132, right: 20, top: 28, bottom: 28 },
		xAxis: {
			type: "value",
			axisLabel: { color: palette.muted, fontSize: 10 },
			splitLine: { lineStyle: { type: "dashed", opacity: 0.25 } },
		},
		yAxis: {
			type: "category",
			data: labels,
			axisLabel: { color: palette.muted, fontSize: 10 },
		},
		series: [
			{
				name: "下界 (-2SE)",
				type: "line",
				showSymbol: true,
				symbolSize: 5,
				lineStyle: { width: 0 },
				itemStyle: { color: palette.secondary },
				data: lowData,
			},
			{
				name: "差值 (模型−基准)",
				type: "line",
				showSymbol: true,
				symbolSize: 8,
				lineStyle: { width: 0 },
				markLine: {
					silent: true,
					symbol: "none",
					lineStyle: { color: palette.muted, type: "dashed" },
					data: [{ xAxis: 0 }],
				},
				data: pointData,
			},
			{
				name: "上界 (+2SE)",
				type: "line",
				showSymbol: true,
				symbolSize: 5,
				lineStyle: { width: 0 },
				itemStyle: { color: palette.secondary },
				data: highData,
			},
		],
	};
}
