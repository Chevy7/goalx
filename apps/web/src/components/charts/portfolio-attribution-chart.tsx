/**
 * Presentational ECharts wrappers for /portfolio dual equity curve and
 * 4-step after-tax attribution waterfall (Ticket 18 / Rule U5).
 */

import { useMemo } from "react";
import { TABULAR_NUMS } from "../../lib/ui";
import { ChartErrorBoundary } from "./chart-error-boundary";
import {
	buildAttributionWaterfallOption,
	buildDualEquityCurveOption,
	type EquityCurvePoint,
	type FourStepAttributionResult,
} from "./portfolio-attribution-option";
import { useECharts, useThemeSnapshot } from "./use-echarts";

function WaterfallCanvas({ attribution }: { attribution: FourStepAttributionResult }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => buildAttributionWaterfallOption(attribution, theme), [attribution, theme]);
	const ref = useECharts(option);
	return (
		<div
			ref={ref}
			data-testid="portfolio-attribution-waterfall"
			className="h-52 w-full"
			role="img"
			aria-label="四步税后利润归因瀑布图"
		/>
	);
}

function EquityCurveCanvas({ curvePoints }: { curvePoints: readonly EquityCurvePoint[] }) {
	const theme = useThemeSnapshot();
	const option = useMemo(() => buildDualEquityCurveOption(curvePoints, theme), [curvePoints, theme]);
	const ref = useECharts(option);
	return (
		<div
			ref={ref}
			data-testid="portfolio-equity-curve"
			className="h-52 w-full"
			role="img"
			aria-label="税前与税后累计净值曲线图"
		/>
	);
}

export function PortfolioAttributionChart({
	attribution,
	curvePoints,
	attributionNote,
}: {
	attribution: FourStepAttributionResult;
	curvePoints: readonly EquityCurvePoint[];
	attributionNote?: string;
}) {
	return (
		<div className="grid gap-4 lg:grid-cols-2" data-testid="portfolio-attribution-charts">
			<div className="rounded-lg border border-border bg-card p-3">
				<div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs">
					<span className="font-medium text-foreground">四步税后利润归因瀑布</span>
					<span className={`text-muted-foreground ${TABULAR_NUMS}`} data-testid="attribution-closure-badge">
						闭合误差 ¥{Math.abs(attribution.closureError).toFixed(2)}
					</span>
				</div>
				<ChartErrorBoundary
					label="四步税后利润归因瀑布"
					className="h-52 w-full"
					resetKeys={[
						attribution.theoreticalEv,
						attribution.slippageDelta,
						attribution.clvAdjustment,
						attribution.taxDeducted,
						attribution.realizedAfterTaxPnl,
					]}
				>
					<WaterfallCanvas attribution={attribution} />
				</ChartErrorBoundary>
				{attributionNote ? (
					<p className="mt-1 text-[11px] text-muted-foreground" data-testid="attribution-caveat-note">
						{attributionNote}
					</p>
				) : null}
			</div>

			<div className="rounded-lg border border-border bg-card p-3">
				<div className="mb-2 flex items-center justify-between gap-2 text-xs">
					<span className="font-medium text-foreground">账户税前 / 税后累计净值曲线</span>
					<span className="text-muted-foreground">全策略合并 · 纸面零资金变动</span>
				</div>
				{curvePoints.length === 0 ? (
					<div
						data-testid="portfolio-equity-empty"
						className="flex h-52 items-center justify-center rounded border border-dashed border-border text-xs text-muted-foreground"
					>
						尚无已结算日净值点
					</div>
				) : (
					<ChartErrorBoundary
						label="累计净值曲线"
						className="h-52 w-full"
						resetKeys={[curvePoints.length, curvePoints[0]?.date, curvePoints[curvePoints.length - 1]?.date]}
					>
						<EquityCurveCanvas curvePoints={curvePoints} />
					</ChartErrorBoundary>
				)}
			</div>
		</div>
	);
}
