import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import { basketStore } from "../lib/basket-store";
import { bankrollFixture, goalsMarketFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { mockSelection } from "../mocks/valuations";
import { router } from "../router";

/**
 * 票 wb-05 / MD-02 进球玩法页测试：
 * - 口径行（矩阵推导/模型×竞彩价/单关为主三处词典标注）
 * - 组合头部卡（引擎产出/合计/约束说明）
 * - 一键带入 / 选注统一收口至右侧 UnifiedSlipDock（不再渲染旧版底部 BasketBar / BasketDrawer）
 * - 推荐流（玩法切换/停售禁用/选注规则）与空态诚实降级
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

/** 默认 mock 下唯一正 EV：fixture 2 总进球 2 @4.50 → 模型 EV≈+10.3%。 */
const F2_STAKE = 100.08; // bankroll 5004.2 × 2%

test("renders caliber line, combo card from the engine, and the feed in engine order", async () => {
	await renderAt("/markets/goals");

	expect(await screen.findByText("GoalX · 作战台 · 盘面扫描")).toBeInTheDocument();

	const caliber = await screen.findByTestId("goals-caliber");
	expect(caliber).toHaveTextContent("比分矩阵推导");
	expect(caliber).toHaveTextContent("模型概率 × 竞彩价");
	expect(caliber).toHaveTextContent("单关为主");
	const note = screen.getByTestId("goals-research-note");
	expect(note).toHaveTextContent("研究样本");
	expect(note).toHaveTextContent("manual_research");
	expect(note).toHaveTextContent("不计入正式纸面验证分母");
	expect(note).toHaveTextContent("自动结算");
	expect(note).toHaveTextContent("模型概率 × 竞彩价");

	const tabs = screen.getByTestId("desk-tabs");
	expect(within(tabs).getByRole("link", { name: "盘面扫描" })).toHaveAttribute("aria-current", "page");
	expect(screen.getByTestId("market-group-goals")).toHaveAttribute("aria-pressed", "true");

	const combo = await screen.findByTestId("goals-combo");
	expect(within(combo).getByTestId("goals-combo-count")).toHaveTextContent("1");
	const pick = within(combo).getByTestId("goals-combo-pick-2");
	expect(pick).toHaveTextContent("周六002");
	expect(pick).toHaveTextContent("总进球 2");
	expect(pick).toHaveTextContent("@4.50");
	expect(pick).toHaveTextContent("24.5%");
	expect(pick).toHaveTextContent("¥100.08");
	expect(within(combo).getByTestId("goals-combo-total")).toHaveTextContent(`总注额 ¥${F2_STAKE.toFixed(2)}`);
	expect(within(combo).getByTestId("goals-combo-total")).toHaveTextContent("模型×竞彩价口径");
	const notes = within(combo).getByTestId("goals-combo-notes");
	expect(notes).toHaveTextContent("不组串");
	expect(notes).toHaveTextContent("不加权");
	expect(notes).toHaveTextContent("flat");

	const feed = screen.getByTestId("goals-feed");
	const cards = within(feed).getAllByTestId(/^goals-card-\d+$/);
	expect(cards.map((card) => card.getAttribute("data-testid"))).toEqual([
		"goals-card-2",
		"goals-card-1",
		"goals-card-3",
	]);
	expect(screen.getByTestId("goals-model-note-1")).toHaveTextContent("无模型覆盖");
	expect(screen.getByTestId("goals-pick-3-ttg-2")).toBeDisabled();
	expect(screen.getByTestId("goals-status-3")).toHaveTextContent("已停售");
	expect(screen.getByTestId("goals-pick-1-ttg-2")).toBeEnabled();
});

test("market toggle switches the feed between ttg and crs grids", async () => {
	const user = userEvent.setup();
	await renderAt("/markets/goals");

	await screen.findByTestId("goals-card-1");
	expect(screen.getAllByTestId(/^goals-pick-1-ttg-/)).toHaveLength(8);
	expect(screen.getByTestId("goals-pick-1-ttg-7")).toHaveTextContent("7+");

	await user.click(screen.getByTestId("goals-market-tab-crs"));
	expect(screen.getAllByTestId(/^goals-pick-1-crs-/)).toHaveLength(31);
	expect(screen.getByTestId("goals-pick-1-crs-h_other")).toHaveTextContent("胜其他");
	expect(screen.queryAllByTestId(/^goals-pick-1-ttg-/)).toHaveLength(0);
});

test("apply combo loads legs into the single UnifiedSlipDock without legacy basket bar", async () => {
	const user = userEvent.setup();
	await renderAt("/markets/goals");

	await screen.findByTestId("goals-combo-pick-2");
	await user.click(screen.getByTestId("goals-combo-apply"));

	expect(screen.getByTestId("goals-market-message")).toHaveTextContent("已带入 1 条推荐至右侧选注坞");
	expect(screen.queryByTestId("goals-basket-open")).not.toBeInTheDocument();
	expect(screen.queryByTestId("basket-open")).not.toBeInTheDocument();

	const dock = await screen.findByTestId("unified-slip-dock");
	expect(within(dock).getByTestId("unified-slip-legs")).toHaveTextContent("周六002");
	expect(within(dock).getByTestId("unified-slip-legs")).toHaveTextContent("TTG");
	expect(within(dock).getByTestId("unified-slip-stake")).toHaveValue(F2_STAKE);
	expect(basketStore.getSnapshot().goalsLegs[0]?.business_date).toBeTruthy();
});

test("feed picks follow the single-bet basket rules (toggle off, cap, same-fixture coexistence)", async () => {
	const user = userEvent.setup();
	await renderAt("/markets/goals");

	await screen.findByTestId("goals-card-2");
	await user.click(screen.getByTestId("goals-pick-2-ttg-2"));
	expect(basketStore.getSnapshot().goalsLegs).toHaveLength(1);
	expect(basketStore.getSnapshot().goalsLegs[0]?.match_code).toBe("周六002");

	// 独立单关：同场另一选项是另一注（不替换）
	await user.click(screen.getByTestId("goals-pick-2-ttg-3"));
	expect(basketStore.getSnapshot().goalsLegs).toHaveLength(2);

	// 再点同选项 = 取消
	await user.click(screen.getByTestId("goals-pick-2-ttg-3"));
	expect(basketStore.getSnapshot().goalsLegs).toHaveLength(1);

	// 上限 3 注拦下第四选
	await user.click(screen.getByTestId("goals-pick-2-ttg-3"));
	await user.click(screen.getByTestId("goals-pick-1-ttg-0"));
	await user.click(screen.getByTestId("goals-pick-1-ttg-1"));
	expect(basketStore.getSnapshot().goalsLegs).toHaveLength(3);
	await user.click(screen.getByTestId("goals-pick-1-ttg-2"));
	expect(screen.getByTestId("goals-market-message")).toHaveTextContent("已达 3 注上限");
	await waitFor(() => {
		expect(basketStore.getSnapshot().goalsLegs).toHaveLength(3);
	});
});

test("shows the honest empty combo when no positive EV exists", async () => {
	server.use(
		http.get("*/api/v1/markets/goals", () =>
			HttpResponse.json(
				goalsMarketFixture.map((row) =>
					row.fixture_id === 2
						? {
								...row,
								ttg: {
									...row.ttg,
									selections: row.ttg.selections.map((sel) => (sel.code === "2" ? { ...sel, ev: -0.05 } : sel)),
								},
							}
						: row,
				),
			),
		),
	);
	await renderAt("/markets/goals");

	const combo = await screen.findByTestId("goals-combo");
	expect(within(combo).getByTestId("goals-combo-empty")).toHaveTextContent("无正 EV 选项");
	expect(within(combo).queryByTestId("goals-combo-apply")).not.toBeInTheDocument();
	expect(within(screen.getByTestId("goals-feed")).getAllByTestId(/^goals-card-\d+$/)).toHaveLength(3);
});

test("shows the loading skeleton, no-data and backend-unavailable states honestly", async () => {
	const user = userEvent.setup();
	server.use(http.get("*/api/v1/markets/goals", () => new Promise<Response>(() => {})));
	const loading = await renderAt("/markets/goals");
	expect(await screen.findByTestId("goals-loading")).toBeInTheDocument();
	expect(screen.queryByTestId("empty-state")).not.toBeInTheDocument();
	loading.unmount();

	server.use(http.get("*/api/v1/markets/goals", () => HttpResponse.json([])));
	const emptyView = await renderAt("/markets/goals");
	const empty = await screen.findByTestId("empty-state");
	expect(empty).toHaveAttribute("data-variant", "no-data");
	emptyView.unmount();

	server.use(http.get("*/api/v1/markets/goals", () => HttpResponse.json(goalsMarketFixture, { status: 503 })));
	await renderAt("/markets/goals");
	const unavailable = await screen.findByTestId("empty-state");
	expect(unavailable).toHaveAttribute("data-variant", "backend-unavailable");
	expect(unavailable).toHaveTextContent("后端服务");

	server.use(http.get("*/api/v1/markets/goals", () => HttpResponse.json(goalsMarketFixture)));
	await user.click(within(unavailable).getByRole("button", { name: "重试" }));
	expect(await screen.findAllByTestId(/^goals-card-\d+$/)).toHaveLength(3);
});

test("bankroll 未入金：组合按最低注 ¥2 建议并说明", async () => {
	server.use(http.get("*/api/v1/bankroll", () => HttpResponse.json({ ...bankrollFixture, balance: 0, events: [] })));
	await renderAt("/markets/goals");

	const combo = await screen.findByTestId("goals-combo");
	expect(await within(combo).findByTestId("goals-combo-pick-2")).toHaveTextContent("¥2.00");
	expect(within(combo).getByTestId("goals-combo-bankroll-warning")).toHaveTextContent("未入金");
});

test("bankroll 读取失败：组合注额建议诚实缺席，推荐流照常", async () => {
	server.use(http.get("*/api/v1/bankroll", () => HttpResponse.json({ detail: "down" }, { status: 503 })));
	await renderAt("/markets/goals");

	const combo = await screen.findByTestId("goals-combo");
	expect(within(combo).getByTestId("goals-combo-pending")).toHaveTextContent("资金池读取失败");
	expect(within(combo).queryByTestId("goals-combo-apply")).not.toBeInTheDocument();
	expect(within(screen.getByTestId("goals-feed")).getAllByTestId(/^goals-card-\d+$/)).toHaveLength(3);
});

test("Ex-A4: CRS 3-group structured matrix, EV_lower color firewall, and Dutching ¥52/¥48 import", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/markets/goals", () =>
			HttpResponse.json(
				goalsMarketFixture.map((row) =>
					row.fixture_id === 2
						? {
								...row,
								valuations: [mockSelection(2, "ttg", "2", 3.4), mockSelection(2, "ttg", "3", 3.8)],
								ttg: {
									...row.ttg,
									selections: row.ttg.selections.map((sel) => {
										if (sel.code === "2") return { ...sel, odds: 3.4, ev: 0.05, ev_lower: 0.02 };
										if (sel.code === "3") return { ...sel, odds: 3.8, ev: -0.05, ev_lower: -0.12 };
										return sel;
									}),
								},
								crs: {
									...row.crs,
									selections: row.crs.selections.map((sel) =>
										sel.code === "4:2"
											? { ...sel, odds: 80.0, probability: 0.015, ev: 0.2, p_lower: 0.008, ev_lower: -0.36 }
											: sel,
									),
								},
							}
						: row,
				),
			),
		),
	);
	await renderAt("/markets/goals");
	await screen.findByTestId("goals-card-2");

	// 1. 切换至 CRS：31 项按主胜(13) / 平局(5) / 客胜(13) 三组渲染，且 4:2 @80.00 不亮盈利红、不进组合
	await user.click(screen.getByTestId("goals-market-tab-crs"));
	const homeGroup = screen.getByTestId("goals-crs-group-2-home");
	const drawGroup = screen.getByTestId("goals-crs-group-2-draw");
	const awayGroup = screen.getByTestId("goals-crs-group-2-away");
	expect(within(homeGroup).getAllByRole("button")).toHaveLength(13);
	expect(within(drawGroup).getAllByRole("button")).toHaveLength(5);
	expect(within(awayGroup).getAllByRole("button")).toHaveLength(13);

	const tailBtn = screen.getByTestId("goals-pick-2-crs-4:2");
	expect(tailBtn.innerHTML).not.toContain("text-profit");
	expect(screen.getByTestId("goals-combo")).not.toHaveTextContent("4:2");

	// 2. 切回 TTG，选同场 2球 @3.40 + 3球 @3.80，输入预算 ¥100 -> ¥52 / ¥48 一键导入统一选注坞
	await user.click(screen.getByTestId("goals-market-tab-ttg"));
	await user.click(screen.getByTestId("goals-pick-2-ttg-2"));
	await user.click(screen.getByTestId("goals-pick-2-ttg-3"));

	const dutching = await screen.findByTestId("goals-dutching-panel");
	const budgetInput = within(dutching).getByTestId("goals-dutching-budget");
	await user.clear(budgetInput);
	await user.type(budgetInput, "100");
	expect(dutching).toHaveTextContent("¥52");
	expect(dutching).toHaveTextContent("¥48");
	expect(dutching).toHaveTextContent("¥176.80");
	expect(dutching).toHaveTextContent("¥182.40");

	await user.click(within(dutching).getByTestId("goals-dutching-import"));
	const dock = await screen.findByTestId("unified-slip-dock");
	expect(within(dock).getByTestId("unified-slip-legs")).toHaveTextContent("¥52");
	expect(within(dock).getByTestId("unified-slip-legs")).toHaveTextContent("¥48");

	// 回归验证 (Correctness F1): 点击「建立投注建议」必须按逐腿配比 [52, 48] 提交（合计 ¥100 ≤ 预算，绝不退回两笔 ¥52 = ¥104）
	const submittedStakes: number[] = [];
	server.use(
		http.post("*/api/v1/bets", async ({ request }) => {
			const payload = (await request.json()) as {
				stake: number;
				legs: Array<{ selection_code: string; locked_odds: number }>;
			};
			submittedStakes.push(payload.stake);
			return HttpResponse.json(
				{
					id: 700 + submittedStakes.length,
					mode: "paper",
					market_kind: "fixed",
					status: "open",
					stake: payload.stake,
					actual_stake: null,
					payout: null,
					profit: null,
					purchased: false,
					decision_stage: "draft",
					price_source: "system_paper",
					strategy_version: null,
					slip_id: null,
					created_at: new Date().toISOString(),
					placed_at: new Date().toISOString(),
					locked_at: null,
					settled_at: null,
					cancelled_at: null,
					cancel_reason: null,
					legs: payload.legs.map((l, i) => ({
						id: i + 1,
						fixture_id: 2,
						match_code: "周六002",
						home_team: "利物浦",
						away_team: "曼城",
						market_code: "ttg",
						selection_code: l.selection_code,
						locked_odds: l.locked_odds,
						actual_odds: null,
					})),
					review: null,
					execution_receipt: null,
				},
				{ status: 201 },
			);
		}),
	);
	await waitFor(() => expect(within(dock).getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(within(dock).getByTestId("unified-slip-submit"));
	await within(dock).findByTestId("unified-slip-notice");
	expect(submittedStakes).toEqual([52, 48]);

	// 预算不足边界：重新选两腿后输入 ¥2 不足以分配 2 项 -> 禁用导入按钮
	await user.click(screen.getByTestId("goals-pick-2-ttg-2"));
	await user.click(screen.getByTestId("goals-pick-2-ttg-3"));
	const dutchingAgain = await screen.findByTestId("goals-dutching-panel");
	const budgetAgain = within(dutchingAgain).getByTestId("goals-dutching-budget");
	await user.clear(budgetAgain);
	await user.type(budgetAgain, "2");
	expect(within(dutchingAgain).getByTestId("goals-dutching-import")).toBeDisabled();
});
