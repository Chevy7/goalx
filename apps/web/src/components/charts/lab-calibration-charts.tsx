/**
 * Presentational ECharts wrappers for /lab calibration reliability curve and
 * ±2SE accuracy forest plot (Ticket 18 / Rule U5).
 */

import { useMemo } from "react";
import { ChartErrorBoundary } from "./chart-error-boundary";
import {
	buildCalibrationReliabilityOption,
	buildForestPlotOption,
	type CalibrationBinInput,
	type ForestSliceInput,
} from "./lab-charts-option";
import { useECharts, useThemeSnapshot } from "./use-echarts";

function ReliabilityCanvas({ bins }: { bins: readonly CalibrationBinInput[] }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => buildCalibrationReliabilityOption(bins, theme), [bins, theme]);
	const ref = useECharts(option);
	return (
		<div
			ref={ref}
			data-testid="lab-reliability-chart"
			className="h-48 w-full"
			role="img"
			aria-label="校准可靠性曲线图"
		/>
	);
}

function ForestCanvas({ slices }: { slices: readonly ForestSliceInput[] }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => buildForestPlotOption(slices, theme), [slices, theme]);
	const ref = useECharts(option);
	return (
		<div
			ref={ref}
			data-testid="lab-forest-chart"
			className="h-52 w-full"
			role="img"
			aria-label="模型相对基准误差棒森林图"
		/>
	);
}

export function LabCalibrationCharts({
	bins,
	slices,
	calibrationLabel,
}: {
	bins: readonly CalibrationBinInput[];
	slices: readonly ForestSliceInput[];
	calibrationLabel?: string;
}) {
	return (
		<div className="grid gap-4 lg:grid-cols-2" data-testid="lab-calibration-charts">
			<div className="rounded-lg border border-border bg-card p-3">
				<div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
					<span className="font-medium text-foreground">
						校准可靠性曲线{calibrationLabel ? `（${calibrationLabel}）` : ""}
					</span>
					<span className="text-muted-foreground">虚线为理想校准 y = x</span>
				</div>
				{bins.length === 0 ? (
					<div className="flex h-48 items-center justify-center rounded border border-dashed border-border text-xs text-muted-foreground">
						暂无校准分箱样本
					</div>
				) : (
					<ChartErrorBoundary
						label="校准可靠性曲线"
						className="h-48 w-full"
						resetKeys={[calibrationLabel, bins.length, bins[0]?.mean_conf, bins[bins.length - 1]?.mean_conf]}
					>
						<ReliabilityCanvas bins={bins} />
					</ChartErrorBoundary>
				)}
			</div>

			<div className="rounded-lg border border-border bg-card p-3">
				<div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
					<span className="font-medium text-foreground">模型 − 市场基准 ±2SE 森林图</span>
					<span className="text-muted-foreground">负值优于基准 · 未满门槛置灰</span>
				</div>
				{slices.every((s) => s.diff === null) ? (
					<div className="flex h-48 items-center justify-center rounded border border-dashed border-border text-xs text-muted-foreground">
						暂无可对比基准切片
					</div>
				) : (
					<ChartErrorBoundary
						label="模型基准森林图"
						className="h-52 w-full"
						resetKeys={[slices.length, slices[0]?.label, slices[slices.length - 1]?.label]}
					>
						<ForestCanvas slices={slices} />
					</ChartErrorBoundary>
				)}
			</div>
		</div>
	);
}
