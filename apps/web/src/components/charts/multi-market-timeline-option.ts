/**
 * Pure ECharts option builder for the multi-market implied-probability timeline (Ticket 16 / U3).
 *
 * Isolates all timeframe filtering and markLine construction from React so unit tests
 * can assert exact series, -75m lineup anchor, and SaleStop anchor without canvas.
 */

import { resolveChartPalette } from "../../lib/oklch";
import type { Theme } from "../../lib/theme";
import type { EChartsOption } from "./echarts";

export type TimelineWindow = "all" | "24h" | "2h";

export interface TimelinePointInput {
	captured_at: string;
	pinnacle_prob?: number | null | undefined;
	crown_prob?: number | null | undefined;
	jc_prob?: number | null | undefined;
	sharp_ah_line?: number | null | undefined;
	polymarket_prob?: number | null | undefined;
}

export interface TimelineAnchorInput {
	at: string;
	label: string;
	kind: "lineup_75m" | "salestop" | "injury_alert";
}

function formatShortTime(iso: string, includeDate: boolean): string {
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return iso;
	if (includeDate) {
		return d.toLocaleString("zh-CN", {
			timeZone: "Asia/Shanghai",
			month: "2-digit",
			day: "2-digit",
			hour: "2-digit",
			minute: "2-digit",
			hour12: false,
		});
	}
	return d.toLocaleTimeString("zh-CN", {
		timeZone: "Asia/Shanghai",
		hour: "2-digit",
		minute: "2-digit",
		hour12: false,
	});
}

function beijingDayKey(iso: string): string | null {
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return null;
	return d.toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
}

export function filterTimelinePoints(
	points: readonly TimelinePointInput[],
	window: TimelineWindow,
): TimelinePointInput[] {
	if (window === "all" || points.length === 0) return [...points];
	const latestMs = Math.max(...points.map((p) => new Date(p.captured_at).getTime()).filter((t) => !Number.isNaN(t)));
	if (!Number.isFinite(latestMs)) return [...points];
	const spanMs = window === "2h" ? 2 * 3_600_000 : 24 * 3_600_000;
	const cutoff = latestMs - spanMs;
	const filtered = points.filter((p) => {
		const t = new Date(p.captured_at).getTime();
		return !Number.isNaN(t) && t >= cutoff;
	});
	return filtered.length > 0 ? filtered : [...points];
}

export function buildMultiMarketTimelineOption(
	points: readonly TimelinePointInput[],
	anchors: readonly TimelineAnchorInput[],
	window: TimelineWindow,
	theme: Theme,
): EChartsOption {
	const palette = resolveChartPalette(theme);
	const visible = filterTimelinePoints(points, window);
	const uniqueDays = new Set(visible.map((p) => beijingDayKey(p.captured_at)).filter((k): k is string => k !== null));
	const includeDate = uniqueDays.size > 1;
	const labels = visible.map((p) => formatShortTime(p.captured_at, includeDate));
	const visibleMs = visible.map((p) => new Date(p.captured_at).getTime()).filter((t) => Number.isFinite(t));
	const minMs = visibleMs.length > 0 ? Math.min(...visibleMs) : Number.NaN;
	const maxMs = visibleMs.length > 0 ? Math.max(...visibleMs) : Number.NaN;

	const markLines = anchors.flatMap((anchor) => {
		if (labels.length === 0 || !Number.isFinite(minMs) || !Number.isFinite(maxMs)) return [];
		const targetMs = new Date(anchor.at).getTime();
		// 仅渲染落入当前可见时间窗内的事件锚点（禁止把窗外锚吸附到边缘）
		if (Number.isNaN(targetMs) || targetMs < minMs || targetMs > maxMs) return [];
		let bestIdx = 0;
		let bestDiff = Number.POSITIVE_INFINITY;
		for (let i = 0; i < visible.length; i++) {
			const pt = visible[i];
			if (!pt) continue;
			const diff = Math.abs(new Date(pt.captured_at).getTime() - targetMs);
			if (diff < bestDiff) {
				bestDiff = diff;
				bestIdx = i;
			}
		}
		return [
			{
				name: anchor.label,
				// 传数值索引而非字符串标签，防止跨日同 "HH:MM" 碰撞
				xAxis: bestIdx,
				label: { formatter: anchor.label, fontSize: 10 },
				lineStyle: { type: "dashed" as const, color: palette.muted },
			},
		];
	});

	return {
		tooltip: { trigger: "axis" },
		legend: { top: 0, textStyle: { color: palette.muted, fontSize: 11 } },
		grid: { left: 40, right: 16, top: 32, bottom: 26 },
		xAxis: {
			type: "category",
			data: labels,
			axisLabel: { color: palette.muted, fontSize: 10 },
		},
		yAxis: {
			type: "value",
			scale: true,
			axisLabel: {
				color: palette.muted,
				fontSize: 10,
				formatter: (val: number) => `${Math.round(val * 100)}%`,
			},
		},
		series: [
			{
				name: "平博尖锐锚",
				type: "line",
				step: "end",
				showSymbol: false,
				data: visible.map((p) => p.pinnacle_prob ?? null),
				lineStyle: { color: palette.primary, width: 2 },
				itemStyle: { color: palette.primary },
				...(markLines.length > 0 ? { markLine: { silent: true, symbol: "none", data: markLines } } : {}),
			},
			{
				name: "竞彩官方 SP",
				type: "line",
				step: "end",
				showSymbol: false,
				data: visible.map((p) => p.jc_prob ?? null),
				lineStyle: { color: palette.secondary, width: 2, type: "dashed" },
				itemStyle: { color: palette.secondary },
			},
			{
				name: "皇冠共识",
				type: "line",
				step: "end",
				showSymbol: false,
				data: visible.map((p) => p.crown_prob ?? null),
				lineStyle: { color: palette.muted, width: 1.5 },
				itemStyle: { color: palette.muted },
			},
			...(visible.some((p) => p.polymarket_prob !== null && p.polymarket_prob !== undefined)
				? [
						{
							name: "Polymarket ($500 VWAP)",
							type: "line" as const,
							step: "end" as const,
							showSymbol: false,
							data: visible.map((p) => p.polymarket_prob ?? null),
							lineStyle: { color: palette.venuePm, width: 2 },
							itemStyle: { color: palette.venuePm },
						},
					]
				: []),
		],
	};
}
