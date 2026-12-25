/**
 * Pure ECharts option builders for /portfolio dual equity curve and 4-step
 * after-tax PnL attribution waterfall (Ticket 18 / Rule U5).
 */

import { resolveChartPalette } from "../../lib/oklch";
import type { Theme } from "../../lib/theme";
import type { EChartsOption } from "./echarts";

export interface FourStepAttributionInput {
	theoreticalEv: number;
	slippageDelta: number;
	clvAdjustment: number;
	taxDeducted: number;
	realizedAfterTaxPnl: number;
}

export interface FourStepAttributionResult {
	theoreticalEv: number;
	slippageDelta: number;
	clvAdjustment: number;
	taxDeducted: number;
	luckResidual: number;
	realizedAfterTaxPnl: number;
	closureError: number;
}

export interface EquityCurvePoint {
	date: string;
	preTaxValue: number;
	afterTaxValue: number;
}

function round2(value: number): number {
	return Math.round((value + Number.EPSILON) * 100) / 100;
}

/**
 * Computes the exact 4-step after-tax attribution bridge:
 * theoreticalEv + slippageDelta + clvAdjustment - taxDeducted + luckResidual == realizedAfterTaxPnl (±¥0.01).
 */
export function computeFourStepAttribution(input: FourStepAttributionInput): FourStepAttributionResult {
	const theoreticalEv = round2(input.theoreticalEv);
	const slippageDelta = round2(input.slippageDelta);
	const clvAdjustment = round2(input.clvAdjustment);
	const taxDeducted = round2(input.taxDeducted);
	const realizedAfterTaxPnl = round2(input.realizedAfterTaxPnl);
	const explained = theoreticalEv + slippageDelta + clvAdjustment - taxDeducted;
	const luckResidual = round2(realizedAfterTaxPnl - explained);
	const closureError = round2(explained + luckResidual - realizedAfterTaxPnl);
	return {
		theoreticalEv,
		slippageDelta,
		clvAdjustment,
		taxDeducted,
		luckResidual,
		realizedAfterTaxPnl,
		closureError,
	};
}

export function buildAttributionWaterfallOption(
	attr: FourStepAttributionResult,
	theme: Theme = "light",
): EChartsOption {
	const palette = resolveChartPalette(theme);
	const labels = ["① 理论期望", "② 锁单滑点", "③ CLV修正", "④ 税负扣减", "⑤ 运气残差", "税后净盈亏"];
	// Signed contribution bars + running cumulative line avoid stack inversion when crossing 0.
	const deltas = [
		attr.theoreticalEv,
		attr.slippageDelta,
		attr.clvAdjustment,
		attr.taxDeducted === 0 ? 0 : -attr.taxDeducted,
		attr.luckResidual,
		attr.realizedAfterTaxPnl,
	];
	let running = 0;
	const cumulative: number[] = [];
	for (let i = 0; i < 5; i += 1) {
		running = round2(running + (deltas[i] ?? 0));
		cumulative.push(running);
	}
	cumulative.push(attr.realizedAfterTaxPnl);

	return {
		animation: false,
		tooltip: {
			trigger: "axis",
			axisPointer: { type: "shadow" },
		},
		legend: {
			top: 0,
			textStyle: { color: palette.muted, fontSize: 11 },
		},
		grid: { left: 56, right: 16, top: 30, bottom: 32 },
		xAxis: {
			type: "category",
			data: labels,
			axisLabel: { color: palette.muted, fontSize: 11 },
			axisLine: { lineStyle: { color: palette.muted } },
		},
		yAxis: {
			type: "value",
			axisLabel: { color: palette.muted, fontSize: 11, formatter: "¥{value}" },
			splitLine: { lineStyle: { type: "dashed", opacity: 0.25 } },
		},
		series: [
			{
				name: "分步贡献",
				type: "bar",
				itemStyle: { color: palette.primary },
				markLine: {
					silent: true,
					symbol: "none",
					lineStyle: { color: palette.muted, type: "dashed" },
					data: [{ yAxis: 0 }],
				},
				label: {
					show: true,
					color: palette.muted,
					fontSize: 10,
				},
				data: deltas.map((val) => ({
					value: val === 0 ? 0 : val,
					label: { position: val >= 0 ? "top" : "bottom" },
				})),
			},
			{
				name: "累计桥接",
				type: "line",
				symbolSize: 6,
				lineStyle: { color: palette.secondary, width: 2 },
				itemStyle: { color: palette.secondary },
				data: cumulative,
			},
		],
	};
}

export function buildDualEquityCurveOption(points: readonly EquityCurvePoint[], theme: Theme = "light"): EChartsOption {
	const palette = resolveChartPalette(theme);
	const dates = points.map((p) => p.date);
	const preTax = points.map((p) => round2(p.preTaxValue));
	const afterTax = points.map((p) => round2(p.afterTaxValue));

	return {
		animation: false,
		tooltip: { trigger: "axis" },
		legend: {
			top: 0,
			textStyle: { color: palette.muted, fontSize: 11 },
		},
		grid: { left: 56, right: 16, top: 32, bottom: 28 },
		xAxis: {
			type: "category",
			data: dates,
			axisLabel: { color: palette.muted, fontSize: 11 },
		},
		yAxis: {
			type: "value",
			scale: true,
			axisLabel: { color: palette.muted, fontSize: 11, formatter: "¥{value}" },
			splitLine: { lineStyle: { type: "dashed", opacity: 0.25 } },
		},
		series: [
			{
				name: "税前净值",
				type: "line",
				smooth: false,
				showSymbol: points.length <= 12,
				lineStyle: { color: palette.secondary, width: 2, type: "dashed" },
				itemStyle: { color: palette.secondary },
				data: preTax,
			},
			{
				name: "税后净值",
				type: "line",
				smooth: false,
				showSymbol: points.length <= 12,
				lineStyle: { color: palette.primary, width: 2 },
				itemStyle: { color: palette.primary },
				areaStyle: { opacity: 0.1 },
				data: afterTax,
			},
		],
	};
}
