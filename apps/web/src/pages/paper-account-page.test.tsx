import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { expect, test, vi } from "vitest";
import { paperAccountFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

const chartMock = { setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn() };
vi.mock("echarts/core", () => ({
	init: () => chartMock,
	use: vi.fn(),
}));

/**
 * auto-paper 票 04：纸面账户页——两策略分列不混数、样本不足横幅
 * （独立暴露<200，票 13 分母）、ROI 双栏（等注/按场）、浮仓单列、
 * 归集计税注记；纯函数 evGapText 缺数据显 — 不冒充。
 */

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("renders strategy split, insufficient-sample banner, floating and tax note", async () => {
	await renderAt("/paper-account");

	expect(await screen.findByTestId("paper-account")).toBeInTheDocument();
	// 样本不足横幅（独立暴露 3 场 < 200，票 13 分母语义）
	const banner = screen.getByTestId("paper-account-insufficient");
	expect(banner).toHaveTextContent("样本不足");
	expect(banner).toHaveTextContent("独立暴露 3 场");
	expect(banner).toHaveTextContent("不判盈亏");
	// 两策略分列不混数
	const auto = screen.getByTestId("paper-account-auto-v1");
	expect(auto).toHaveTextContent("auto-v1（系统组合）");
	expect(auto).toHaveTextContent("2（2/0）");
	const manual = screen.getByTestId("paper-account-manual");
	expect(manual).toHaveTextContent("人工纸面");
	// ROI 双栏并列（等注 149900.0% 与按场 149900.0% 同现于行）
	expect(manual).toHaveTextContent("149900.0%");
	// 浮仓单列（open ¥5 + 池 ¥4）
	expect(screen.getByText("¥9.00")).toBeInTheDocument();
	// 税后注记（同期同游戏归集计税）
	expect(screen.getByTestId("paper-account-tax-note")).toHaveTextContent("¥3001.20");
	// 按月可折叠汇总表 + 计税组所属业务日（2026-11-09）当日扣税 ¥3001.20，次日（11-10）扣税 ¥0.00（无末日假断崖）
	expect(screen.getByTestId("paper-account-monthly-summary")).toBeInTheDocument();
	expect(screen.getByTestId("paper-account-month-2026-11")).toHaveTextContent("2026-11（2 个结算业务日）");
	expect(screen.getByTestId("paper-account-day-2026-11-09")).toHaveTextContent("¥3001.20");
	expect(screen.getByTestId("paper-account-day-2026-11-10")).toHaveTextContent("¥0.00");
	expect(screen.getByTestId("portfolio-attribution-charts")).toBeVisible();
	expect(screen.getByTestId("attribution-closure-badge")).toHaveTextContent("¥0.00");
	expect(screen.getByTestId("attribution-caveat-note")).toHaveTextContent("滑点待回执录入 · CLV 待收盘快照");
	const curveCall = chartMock.setOption.mock.calls.find(
		(args) =>
			Array.isArray((args[0] as { series?: Array<{ name?: string }> })?.series) &&
			(args[0] as { series: Array<{ name?: string }> }).series.some((s) => s.name === "税后净值"),
	);
	const afterTaxSeries = (curveCall?.[0] as { series: Array<{ name: string; data: number[] }> })?.series.find(
		(s) => s.name === "税后净值",
	);
	expect(afterTaxSeries?.data).toEqual([12990.8, 12988.8]);
});

test("renders real slippage and CLV attribution counts when receipts exist", async () => {
	server.use(
		http.get("*/api/v1/paper-account", () =>
			HttpResponse.json({
				...paperAccountFixture,
				receipts_n: 2,
				slippage_delta_total: -3.5,
				clv_bets_n: 4,
				clv_delta_total: 8.2,
			}),
		),
	);
	await renderAt("/paper-account");
	expect(await screen.findByTestId("attribution-caveat-note")).toHaveTextContent(
		"滑点基于 2 张已结实票回执 · CLV 基于 4 注收盘快照",
	);
});

test("evGapText: 缺 EV 快照显 — 不冒充", async () => {
	const { evGapText } = await import("./paper-account-page");
	expect(evGapText(paperAccountFixture.strategies[1]!)).toBe("—");
	expect(evGapText(paperAccountFixture.strategies[0]!)).toBe("-5.0%");
});

test("handles legacy strategy-curve fallback without daily_equity, empty curve, sufficient samples, and error retry", async () => {
	const { cleanup } = await import("@testing-library/react");
	const { default: userEvent } = await import("@testing-library/user-event");
	const user = userEvent.setup();

	// 1. Legacy response without daily_equity + sample_sufficient=true + tax_total=0
	server.use(
		http.get("*/api/v1/paper-account", () =>
			HttpResponse.json({
				...paperAccountFixture,
				daily_equity: [],
				sample_sufficient: true,
				independent_exposures_n: 215,
				tax_total: 0,
				profit_after_tax: 0,
				strategies: [
					{
						...paperAccountFixture.strategies[0]!,
						ev_realization_gap: 0.032,
						curve: [
							{ date: "2026-10-28", value: 1010 },
							{ date: "2026-11-02", value: 1005 },
						],
					},
					{
						...paperAccountFixture.strategies[1]!,
						settled_n: 0,
						realized_roi: null,
						realized_roi_per_match: null,
						curve: [],
					},
				],
			}),
		),
	);
	await renderAt("/paper-account");
	expect(await screen.findByTestId("paper-account")).toBeInTheDocument();
	expect(screen.queryByTestId("paper-account-insufficient")).not.toBeInTheDocument();
	expect(screen.queryByTestId("paper-account-tax-note")).not.toBeInTheDocument();
	expect(screen.getByTestId("paper-account-month-2026-11")).toBeInTheDocument();
	expect(screen.getByTestId("paper-account-month-2026-10")).toBeInTheDocument();

	cleanup();

	// 2. Empty curve state + backend error recovery
	let failOnce = true;
	server.use(
		http.get("*/api/v1/paper-account", () => {
			if (failOnce) {
				failOnce = false;
				return HttpResponse.json({ detail: "unavailable" }, { status: 503 });
			}
			return HttpResponse.json({
				...paperAccountFixture,
				daily_equity: [],
				strategies: paperAccountFixture.strategies.map((s) => ({ ...s, curve: [] })),
				per_market: [],
			});
		}),
	);
	await renderAt("/paper-account");
	const errState = await screen.findByTestId("empty-state");
	await user.click(errState.querySelector("button")!);
	expect(await screen.findByTestId("paper-account-curve-empty")).toHaveTextContent("尚无已结算注");
});
