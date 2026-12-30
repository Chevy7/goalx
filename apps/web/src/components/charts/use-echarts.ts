/** use-echarts：init/dispose/setOption/ResizeObserver 薄封装（票 11）。
 *
 * 测试约定：jsdom 无 canvas，单测 `vi.mock` 本模块依赖的 `echarts/core`；
 * 数据 → option 的映射写成纯函数直接断言，渲染交给 Playwright e2e。
 */
import { type RefObject, useEffect, useRef, useSyncExternalStore } from "react";
import { THEME_CHANGE_EVENT, type Theme } from "../../lib/theme";
import { type ECharts, type EChartsOption, echarts, ensureEChartsRegistered } from "./echarts";

function readDomTheme(): Theme {
	if (typeof document === "undefined") {
		return "light";
	}
	return document.documentElement.classList.contains("dark") ||
		document.documentElement.getAttribute("data-theme") === "dark"
		? "dark"
		: "light";
}

function subscribeTheme(onChange: () => void): () => void {
	window.addEventListener(THEME_CHANGE_EVENT, onChange);
	const observer = new MutationObserver(onChange);
	observer.observe(document.documentElement, {
		attributes: true,
		attributeFilter: ["class", "data-theme"],
	});
	return () => {
		window.removeEventListener(THEME_CHANGE_EVENT, onChange);
		observer.disconnect();
	};
}

/** 订阅实时主题切换（W0-3 Bug 5）：供图表 useMemo 在浅/暗切换时重算 CSS 变量颜色。 */
export function useThemeSnapshot(): Theme {
	return useSyncExternalStore(subscribeTheme, readDomTheme, () => "light");
}

export function useECharts(option: EChartsOption): RefObject<HTMLDivElement | null> {
	const containerRef = useRef<HTMLDivElement>(null);
	const chartRef = useRef<ECharts | null>(null);

	useEffect(() => {
		const container = containerRef.current;
		if (!container) {
			return;
		}
		ensureEChartsRegistered();
		const chart = echarts.init(container);
		chartRef.current = chart;
		const observer = new ResizeObserver(() => chart.resize());
		observer.observe(container);
		return () => {
			observer.disconnect();
			chart.dispose();
			chartRef.current = null;
		};
	}, []);

	useEffect(() => {
		// notMerge：option 整体替换，避免 series 数量变化时残留旧系列。
		// 票 05 E17：依赖 [option]——无依赖数组时每渲染重置交互态（30s tick
		// 掐 tooltip）；调用方以 useMemo 供稳定 option。
		chartRef.current?.setOption(option, { notMerge: true });
	}, [option]);

	return containerRef;
}
