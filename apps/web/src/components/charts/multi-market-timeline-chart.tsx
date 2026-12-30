/**
 * MultiMarketTimelineChart — ECharts 多市场去水隐含概率时序叠加图（Ticket 16 / U3）。
 */

import { useMemo } from "react";
import { ChartErrorBoundary } from "./chart-error-boundary";
import {
	buildMultiMarketTimelineOption,
	type TimelineAnchorInput,
	type TimelinePointInput,
	type TimelineWindow,
} from "./multi-market-timeline-option";
import { useECharts, useThemeSnapshot } from "./use-echarts";

export interface MultiMarketTimelineChartProps {
	points: readonly TimelinePointInput[];
	anchors: readonly TimelineAnchorInput[];
	window: TimelineWindow;
}

function TimelineCanvas({ points, anchors, window }: MultiMarketTimelineChartProps) {
	const theme = useThemeSnapshot();
	const option = useMemo(
		() => buildMultiMarketTimelineOption(points, anchors, window, theme),
		[points, anchors, window, theme],
	);
	const ref = useECharts(option);

	return (
		<div
			ref={ref}
			data-testid="multi-market-timeline-chart"
			className="h-56 w-full"
			role="img"
			aria-label="多市场去水隐含概率时序叠加图"
		/>
	);
}

export function MultiMarketTimelineChart({ points, anchors, window }: MultiMarketTimelineChartProps) {
	if (points.length === 0) {
		return (
			<div
				data-testid="timeline-chart-empty"
				className="flex h-48 items-center justify-center rounded-md border border-dashed border-border text-xs text-muted-foreground"
			>
				暂无多市场时序快照
			</div>
		);
	}

	return (
		<ChartErrorBoundary
			label="多市场时序轨迹"
			className="h-56 w-full"
			resetKeys={[window, points.length, points[0]?.captured_at, points[points.length - 1]?.captured_at]}
		>
			<TimelineCanvas points={points} anchors={anchors} window={window} />
		</ChartErrorBoundary>
	);
}
