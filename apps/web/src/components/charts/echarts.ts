/** ECharts 按需显式注册：全项目唯一 `echarts.use` 入口，新增图表/组件在此追加（票 11 / v4-01）。
 *
 * 显式幂等函数（非模块顶层副作用），防止 `sideEffects: ["*.css"]` 下
 * Vite 8 / Rolldown 将 CanvasRenderer 与图表组件摇树剔除。
 */

import type { BarSeriesOption, LineSeriesOption } from "echarts/charts";
import { BarChart, LineChart } from "echarts/charts";
import type {
	GridComponentOption,
	LegendComponentOption,
	MarkLineComponentOption,
	TooltipComponentOption,
} from "echarts/components";
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";

let registered = false;

export function ensureEChartsRegistered(): void {
	if (registered) {
		return;
	}
	echarts.use([
		LineChart,
		BarChart,
		GridComponent,
		TooltipComponent,
		MarkLineComponent,
		LegendComponent,
		CanvasRenderer,
	]);
	registered = true;
}

export type EChartsOption = echarts.ComposeOption<
	| LineSeriesOption
	| BarSeriesOption
	| GridComponentOption
	| TooltipComponentOption
	| MarkLineComponentOption
	| LegendComponentOption
>;

export type { ECharts } from "echarts/core";
export { echarts };
