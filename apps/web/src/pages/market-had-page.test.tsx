import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, expect, test } from "vitest";
import { bankrollFixture, poolListTodayFixture, todayFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { mockSelection } from "../mocks/valuations";
import { MarketHadPage } from "./market-had-page";

/**
 * 票 wb-03 胜平负玩法页测试：直接挂载独立 MarketHadPage 保留引擎/选注坞覆盖
 * （生产路由 /markets/had 已按 MD-06 收敛重定向至 /desk?view=tape&venue=sporttery）。
 */

beforeEach(() => {
	localStorage.clear();
});

const authorizedRows = todayFixture.map((row) =>
	row.fixture_id === 1
		? { ...row, valuations: [mockSelection(1, "had", "h", 1.92, null, 0.053)] }
		: row.fixture_id === 2
			? {
					...row,
					valuations: [
						mockSelection(2, "had", "h", 3.0, null, 0.05, false),
						mockSelection(2, "had", "a", 2.2, null, 0.05, false),
					],
				}
			: row,
);
async function renderAt(path: string) {
	const rootRoute = createRootRoute();
	const hadRoute = createRoute({ getParentRoute: () => rootRoute, path: "/markets/had", component: MarketHadPage });
	const deskRoute = createRoute({ getParentRoute: () => rootRoute, path: "/desk", component: MarketHadPage });
	const portfolioRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: "/portfolio",
		component: () => <div>portfolio</div>,
	});
	const labRoute = createRoute({ getParentRoute: () => rootRoute, path: "/lab", component: () => <div>lab</div> });
	const opsRoute = createRoute({ getParentRoute: () => rootRoute, path: "/ops", component: () => <div>ops</div> });
	const fixtureRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: "/fixtures/$id",
		component: () => <div>fixture</div>,
	});
	const glossaryRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: "/glossary",
		component: () => <div>glossary</div>,
	});
	const testRouter = createRouter({
		routeTree: rootRoute.addChildren([
			hadRoute,
			deskRoute,
			portfolioRoute,
			labRoute,
			opsRoute,
			fixtureRoute,
			glossaryRoute,
		]),
		history: createMemoryHistory({ initialEntries: [path] }),
	});
	await testRouter.load();
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={testRouter} />
		</QueryClientProvider>,
	);
}

function mockCreatedBet(id: number, captured: { body: unknown }) {
	server.use(
		http.post("*/api/v1/bets", async ({ request }) => {
			captured.body = await request.json();
			return HttpResponse.json(
				{
					id,
					slip_id: null,
					mode: "paper",
					market_kind: "fixed",
					purchased: false,
					stake: 100.08,
					actual_stake: null,
					strategy_version: null,
					placed_at: null,
					locked_at: null,
					created_at: "2026-09-17T10:00:00+00:00",
					status: "open",
					payout: null,
					profit: null,
					settled_at: null,
					legs: [
						{
							fixture_id: 1,
							market_code: "had",
							selection_code: "h",
							locked_odds: 1.92,
							actual_odds: null,
							goal_line: null,
						},
					],
					review: null,
				},
				{ status: 201 },
			);
		}),
	);
}

/** 默认 mock 下唯一正 EV：fixture 1 主胜 +5.3%（books 2 → 置信 0.4）。 */
const F1_STAKE = 100.08; // bankroll 5004.2 × 2%，在 1–5% 区间内

test("renders the combo card from the engine and the feed in engine order", async () => {
	await renderAt("/markets/had");

	expect(await screen.findByText("GoalX · 胜平负")).toBeInTheDocument();

	// 组合卡：注数 1、flat 档注额、EV×注额 口径、约束说明
	const combo = await screen.findByTestId("market-combo");
	expect(within(combo).getByTestId("market-combo-count")).toHaveTextContent("1");
	expect(within(combo).getByTestId("market-combo-pick-1")).toHaveTextContent("周六001");
	expect(within(combo).getByTestId("market-combo-pick-1")).toHaveTextContent("主胜");
	expect(within(combo).getByTestId("market-combo-pick-1")).toHaveTextContent(`¥${F1_STAKE.toFixed(2)}`);
	expect(within(combo).getByTestId("market-combo-pick-1")).toHaveTextContent("+5.3%");
	expect(within(combo).getByTestId("market-combo-total")).toHaveTextContent(`总注额 ¥${F1_STAKE.toFixed(2)}`);
	expect(within(combo).getByTestId("market-combo-total")).toHaveTextContent("共识口径");
	const notes = within(combo).getByTestId("market-combo-notes");
	expect(notes).toHaveTextContent("EV≤0 不入选");
	expect(notes).toHaveTextContent("flat");
	expect(notes).toHaveTextContent("串关 ≤2 腿");

	// flat 档口径行：bankroll 真金余额 + 2% 建议
	expect(screen.getByTestId("market-bankroll-note")).toHaveTextContent(`flat 档单注 ¥${F1_STAKE.toFixed(2)}`);
	expect(screen.getByTestId("market-bankroll-note")).toHaveTextContent("5004.20");

	// 票 wb-06 组合卡建议仓位（只读）：后端口径 = 引擎 flat 数字 + 档位理由
	const comboAdvice = await within(combo).findByTestId("market-combo-stake-advice");
	expect(comboAdvice).toHaveTextContent(`¥${F1_STAKE.toFixed(2)}`);
	expect(within(comboAdvice).getByTestId("market-combo-stake-advice-reason")).toHaveTextContent(
		"纸面期一律 flat（红线）",
	);

	// 推荐流：唯一正 EV 场置顶；其余按开赛时间（fixture 3 已完赛复盘行
	// → 1.5h → 26h——裁决③后 mock fixture 3 是过去场，可带 ou 复盘 flag）
	const feed = screen.getByTestId("market-feed");
	const cards = within(feed).getAllByTestId(/^market-card-/);
	expect(cards.map((card) => card.getAttribute("data-testid"))).toEqual([
		"market-card-1",
		"market-card-3",
		"market-card-2",
		"market-card-4",
	]);
	// 非可投场（fixture 3 停售且已开赛）：按钮禁用 + 资格徽章说明原因；跨日场（4）带"明天"标签
	expect(screen.getByTestId("market-pick-3-h")).toBeDisabled();
	expect(within(screen.getByTestId("market-card-3")).getByTestId("had-quote-rejected")).toHaveTextContent("已停售");
	expect(within(screen.getByTestId("market-card-4")).getByText("明天")).toBeInTheDocument();
	expect(screen.getByTestId("market-pick-1-h")).toBeEnabled();
});

test("apply combo loads legs into the UnifiedSlipDock with the flat stake prefilled", async () => {
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(authorizedRows)));
	const user = userEvent.setup();
	const captured: { body: unknown } = { body: null };
	mockCreatedBet(88, captured);
	await renderAt("/markets/had");

	await screen.findByTestId("market-combo-pick-1");
	await user.click(screen.getByTestId("market-combo-apply"));

	expect(await screen.findByTestId("unified-slip-stake")).toHaveValue(F1_STAKE);
	expect(screen.getByTestId("market-message")).toHaveTextContent("已带入 1 条推荐至右侧选注坞");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周六001");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("主胜");
	expect(screen.queryByTestId("basket-open")).not.toBeInTheDocument();

	// 统一选注坞强校验 ¥2 整数倍偶数元
	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("已建建议 #88");
	expect(captured.body).toMatchObject({
		mode: "paper",
		stake: 100,
		legs: [{ fixture_id: 1, market_code: "had", selection_code: "h", locked_odds: 1.92 }],
	});
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(0)");
});

test("two positive-EV picks: slip form explicit (default singles), preview == submitted caliber", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
	);
	const bodies: Array<Record<string, unknown>> = [];
	server.use(
		http.post("*/api/v1/bets", async ({ request }) => {
			bodies.push((await request.json()) as Record<string, unknown>);
			return HttpResponse.json({ id: 90 + bodies.length, mode: "paper", stake: 100, legs: [] }, { status: 201 });
		}),
	);
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	expect(await within(combo).findByTestId("market-combo-pick-4")).toHaveTextContent("主胜");
	expect(within(combo).getByTestId("market-combo-pick-1")).toBeInTheDocument();
	expect(within(combo).getByTestId("market-combo-count")).toHaveTextContent("2");

	const forms = within(combo).getByTestId("market-combo-forms");
	expect(within(forms).getByTestId("market-combo-form-singles")).toBeChecked();
	expect(within(forms).getByTestId("market-combo-form-plan-singles")).toHaveTextContent(
		`两笔单关：2 注 · 总注 ¥${(F1_STAKE * 2).toFixed(2)} · 预期 +¥11.31`,
	);
	expect(within(forms).getByTestId("market-combo-form-plan-parlay")).toHaveTextContent("联合 EV 11.6%");
	expect(within(forms).getByTestId("market-combo-form-plan-parlay")).toHaveTextContent("全部命中才赢");
	expect(within(combo).getByTestId("market-combo-total")).toHaveTextContent("两笔单关");

	await user.click(within(combo).getByTestId("market-combo-apply"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("已带入 2 条推荐");
	expect(screen.getByTestId("market-message")).toHaveTextContent("按两笔单关提交");
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");
	expect(screen.getByTestId("slip-form-singles")).toHaveAttribute("aria-pressed", "true");

	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("已建建议 #91、#92");
	expect(bodies).toHaveLength(2);
	for (const body of bodies) {
		expect(body).toMatchObject({ mode: "paper", stake: 100, legs: [expect.anything()] });
	}
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(0)");
});

test("applyCombo frozen while a submission is in flight (批A #20a：飞行中所见即所提交)", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
		http.post("*/api/v1/bets", () => new Promise(() => {})),
	);
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	await user.click(within(combo).getByTestId("market-combo-apply"));
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");
	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");

	await user.click(screen.getAllByLabelText(/移除/)[0]!);
	await user.click(screen.getByTestId("market-pick-2-h"));
	expect(screen.queryByTestId("market-message")).toBeNull();

	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeDisabled());
	await expect(within(combo).getByTestId("market-combo-apply")).toBeDisabled();
	await expect(within(combo).getByTestId("market-combo-form-parlay")).toBeDisabled();
	expect(screen.queryByTestId("market-message")).toBeNull();
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");
});

test("slip form explicitly switched to parlay: one 2串1 bet at the parlay caliber", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
	);
	const captured: { body: unknown } = { body: null };
	mockCreatedBet(93, captured);
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	await within(combo).findByTestId("market-combo-pick-4");
	await user.click(within(combo).getByTestId("market-combo-form-parlay"));
	expect(within(combo).getByTestId("market-combo-total")).toHaveTextContent(`总注额 ¥${F1_STAKE.toFixed(2)}`);
	expect(within(combo).getByTestId("market-combo-total")).toHaveTextContent("联合 EV 口径");

	await user.click(within(combo).getByTestId("market-combo-apply"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("按一注 2串1提交");
	expect(screen.getByTestId("market-message")).toHaveTextContent("联合 EV 11.6%");
	expect(screen.getByTestId("slip-form-parlay")).toHaveAttribute("aria-pressed", "true");

	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("已建建议 #93");
	expect(captured.body).toMatchObject({ mode: "paper", stake: 100, legs: [expect.anything(), expect.anything()] });
});

test("singles submit partial failure: created bets stay booked, failed leg stays in basket", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
	);
	let calls = 0;
	server.use(
		http.post("*/api/v1/bets", async () => {
			calls += 1;
			if (calls === 1) {
				return HttpResponse.json({ id: 95, mode: "paper", stake: 100, legs: [] }, { status: 201 });
			}
			return HttpResponse.json({ detail: "fixture 4 不可投: sale_stopped" }, { status: 400 });
		}),
	);
	await renderAt("/markets/had");
	const combo = await screen.findByTestId("market-combo");
	await within(combo).findByTestId("market-combo-pick-4");
	await user.click(within(combo).getByTestId("market-combo-apply"));
	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));

	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("成功 1 · 失败 1");
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(1)");
});

test("singles submit mid-loop price drift clears basket (票 04 裁决① 同流)", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
	);
	let calls = 0;
	server.use(
		http.post("*/api/v1/bets", async () => {
			calls += 1;
			if (calls === 1) {
				return HttpResponse.json({ id: 96, mode: "paper", stake: 100, legs: [] }, { status: 201 });
			}
			return HttpResponse.json(
				{
					detail: {
						message: "报价已变: fixture 4 h: 3.1（快照 #147）",
						current_quotes: [
							{
								fixture_id: 4,
								selection_code: "h",
								server_odds: 3.1,
								snapshot_id: 147,
								observed_at: "2026-11-03T10:00:00+00:00",
							},
						],
					},
				},
				{ status: 409 },
			);
		}),
	);
	await renderAt("/markets/had");
	const combo = await screen.findByTestId("market-combo");
	await within(combo).findByTestId("market-combo-pick-4");
	await user.click(within(combo).getByTestId("market-combo-apply"));
	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "100");
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));

	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("第 2 笔报价已变");
	expect(screen.getByTestId("unified-slip-notice")).toHaveTextContent("已建 #96");
	expect(screen.getByTestId("unified-slip-notice")).toHaveTextContent("成功 1 · 冲突 1 · 未提交 0");
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(1)");
});

test("slip form choice persists across visits (记住上次选择)", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((row) =>
					row.fixture_id === 4
						? {
								...row,
								valuations: [mockSelection(4, "had", "h", 2.4, null, 0.06)],
								ev: { h: 0.06, d: -0.109, a: -0.076 },
							}
						: row,
				),
			),
		),
	);
	const firstView = await renderAt("/markets/had");
	const combo = await screen.findByTestId("market-combo");
	await within(combo).findByTestId("market-combo-pick-4");
	expect(within(combo).getByTestId("market-combo-form-singles")).toBeChecked();
	await user.click(within(combo).getByTestId("market-combo-form-parlay"));
	expect(localStorage.getItem("goalx:slip-form")).toBe("parlay");

	// 二次访问：默认 = 上次选择（parlay），非首试引擎本义值
	firstView.unmount();
	await renderAt("/markets/had");
	const comboAgain = await screen.findByTestId("market-combo");
	await within(comboAgain).findByTestId("market-combo-pick-4");
	expect(within(comboAgain).getByTestId("market-combo-form-parlay")).toBeChecked();
});

test("feed picks follow the shared basket rules (same-fixture replace, deselect, cap)", async () => {
	const user = userEvent.setup();
	await renderAt("/markets/had");
	await user.click(screen.getByTestId("dock-tab-slip"));

	await screen.findByTestId("market-card-4");
	await user.click(screen.getByTestId("market-pick-4-h"));
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(1)");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("周日004");

	await user.click(screen.getByTestId("market-pick-4-d"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("同场只能选一腿");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("平");
	await user.click(screen.getByTestId("market-pick-4-d"));
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(0)");

	await user.click(screen.getByTestId("market-pick-1-h"));
	await user.click(screen.getByTestId("market-pick-4-a"));
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");
	await user.click(screen.getByTestId("market-pick-2-a"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("已达 2串1 上限");

	await user.click(screen.getByTestId("market-pick-1-d"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("同场只能选一腿");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("平");
	expect(screen.getByTestId("unified-slip-legs")).toHaveTextContent("客胜");
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");
	await user.click(screen.getByTestId("market-pick-2-a"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("已达 2串1 上限");
});

test("unified slip dock manages legs, non-single hint, and surfaces server rejection", async () => {
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				authorizedRows.map((r) => (r.fixture_id === 4 ? { ...r, valuations: [mockSelection(4, "had", "a", 2.8)] } : r)),
			),
		),
	);
	const user = userEvent.setup();
	const captured: { body: unknown } = { body: null };
	mockCreatedBet(89, captured);
	await renderAt("/markets/had");
	await user.click(screen.getByTestId("dock-tab-slip"));

	await screen.findByTestId("market-card-2");
	await user.click(screen.getByTestId("market-pick-2-a"));
	expect(screen.getByTestId("market-message")).toHaveTextContent("非单固");

	await user.click(screen.getByRole("button", { name: "移除 周六002" }));
	expect(screen.getByText(/统一选注坞为空/)).toBeInTheDocument();
	await user.click(screen.getByTestId("market-pick-1-h"));
	await user.click(screen.getByTestId("market-pick-4-a"));
	await user.click(screen.getByTestId("slip-form-parlay"));
	await user.clear(screen.getByTestId("unified-slip-stake"));
	await user.type(screen.getByTestId("unified-slip-stake"), "50");
	await user.click(screen.getByTestId("global-mode-toggle"));
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));

	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("已建建议 #89");
	expect(captured.body).toMatchObject({
		mode: "live",
		stake: 50,
		legs: [
			{ fixture_id: 1, market_code: "had", selection_code: "h", locked_odds: 1.92 },
			{ fixture_id: 4, market_code: "had", selection_code: "a", locked_odds: 2.8 },
		],
	});

	await user.click(screen.getByTestId("market-pick-1-h"));
	server.use(
		http.post("*/api/v1/bets", () => HttpResponse.json({ detail: "fixture 1 不可投: sale_stopped" }, { status: 400 })),
	);
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	expect(await screen.findByTestId("unified-slip-notice")).toHaveTextContent("建注失败");
	expect(screen.getByTestId("unified-slip-notice")).toHaveTextContent("sale_stopped");
});

test("shows the honest empty combo when no positive EV exists (EV≤0 excluded)", async () => {
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json(
				todayFixture.map((row) =>
					row.fixture_id === 1 ? { ...row, ev: { h: -0.053, d: -0.12, a: -0.175 }, flags: [] } : row,
				),
			),
		),
	);
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	expect(within(combo).getByTestId("market-combo-empty")).toHaveTextContent("无正 EV 机会");
	expect(within(combo).queryByTestId("market-combo-apply")).not.toBeInTheDocument();
	// 推荐流照常渲染（全部场次沉底按开赛时间），不因组合空窗塌掉
	expect(within(screen.getByTestId("market-feed")).getAllByTestId(/^market-card-/)).toHaveLength(4);
});

test("shows the loading skeleton before data arrives", async () => {
	server.use(http.get("*/api/v1/fixtures/today", () => new Promise<Response>(() => {})));
	await renderAt("/markets/had");
	expect(await screen.findByTestId("market-loading")).toBeInTheDocument();
	expect(screen.queryByTestId("empty-state")).not.toBeInTheDocument();
});

test("shows the unified no-data state when nothing is on sale, and refresh recovers", async () => {
	const user = userEvent.setup();
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([])));
	await renderAt("/markets/had");
	const empty = await screen.findByTestId("empty-state");
	expect(empty).toHaveAttribute("data-variant", "no-data");
	expect(empty).toHaveTextContent("3 天内无在售场次");

	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(todayFixture)));
	await user.click(within(empty).getByRole("button", { name: "刷新" }));
	expect(await screen.findAllByTestId(/^market-card-/)).toHaveLength(4);
});

test("shows the backend-unavailable state with startup guidance, and retry recovers", async () => {
	const user = userEvent.setup();
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(todayFixture, { status: 503 })));
	await renderAt("/markets/had");
	const unavailable = await screen.findByTestId("empty-state");
	expect(unavailable).toHaveAttribute("data-variant", "backend-unavailable");
	expect(unavailable).not.toHaveTextContent("task server");

	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(todayFixture)));
	await user.click(within(unavailable).getByRole("button", { name: "重试" }));
	expect(await screen.findAllByTestId(/^market-card-/)).toHaveLength(4);
});

test("bankroll 未入金：组合按最低注 ¥2 建议并给出说明", async () => {
	server.use(http.get("*/api/v1/bankroll", () => HttpResponse.json({ ...bankrollFixture, balance: 0, events: [] })));
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	expect(await within(combo).findByTestId("market-combo-pick-1")).toHaveTextContent("¥2.00");
	expect(within(combo).getByTestId("market-combo-bankroll-warning")).toHaveTextContent("未入金");
});

test("bankroll 读取失败：组合注额建议诚实缺席（不按未入金冒充）", async () => {
	server.use(http.get("*/api/v1/bankroll", () => HttpResponse.json({ detail: "down" }, { status: 503 })));
	await renderAt("/markets/had");

	const combo = await screen.findByTestId("market-combo");
	expect(within(combo).getByTestId("market-combo-pending")).toHaveTextContent("资金池读取失败");
	expect(within(combo).queryByTestId("market-combo-apply")).not.toBeInTheDocument();
	// 推荐流不依赖 bankroll：照常渲染
	expect(within(screen.getByTestId("market-feed")).getAllByTestId(/^market-card-/)).toHaveLength(4);
});

// --- 票 38：poolList 口径单固进入组合引擎（误记时被"非单固"错误排除）---

test("poolList-derived single fixture enters the combo picks instead of being excluded", async () => {
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json([poolListTodayFixture])));
	await renderAt("/markets/had");

	// 修正前误记形状（is_single=false + single_eligible=false）会被引擎排除；
	// 修正后（池级 single=1 → single_eligible=true）唯一正 EV 场进入单关推荐
	const combo = await screen.findByTestId("market-combo");
	expect(within(combo).getByTestId("market-combo-count")).toHaveTextContent("1");
	expect(within(combo).getByTestId("market-combo-pick-6")).toHaveTextContent("周四006");
	expect(within(combo).getByTestId("market-combo-pick-6")).toHaveTextContent("主胜");

	// 推荐流卡片：不显示"仅串关"，选注钮可用
	const card = screen.getByTestId("market-card-6");
	expect(within(card).queryByText("仅串关")).not.toBeInTheDocument();
	expect(screen.getByTestId("market-pick-6-h")).toBeEnabled();
});

test("stale line read-only field renders per fixture (票 48)", async () => {
	await renderAt("/markets/had");
	const field = await screen.findByTestId("stale-line-1");
	expect(field).toHaveTextContent("上次调盘 8 分钟 前");
	expect(field).toHaveTextContent("sharp 参考 客胜 +8.1%（主锚）");
	// 只读信号：无交互元素、不参与流程
	expect(field.querySelector("button")).toBeNull();
});

// ---- 票 01：同篮跨页提交防重入（评审 A 动态探针回归）----

test("慢响应提交两笔单关 → 切页重开：票型/金额/提交冻结，只落原两笔，失败腿同键可重试", async () => {
	server.use(http.get("*/api/v1/fixtures/today", () => HttpResponse.json(authorizedRows)));
	const user = userEvent.setup();
	// 逐笔慢响应：第 1 笔 201、第 2 笔 500、同键重试 201
	const posts: { legs: { fixture_id: number }[]; client_request_id: string | null }[] = [];
	let release = () => {};
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	server.use(
		http.post("*/api/v1/bets", async ({ request }) => {
			const body = (await request.json()) as { legs: { fixture_id: number }[]; client_request_id: string | null };
			posts.push(body);
			await gate;
			return posts.length === 2
				? HttpResponse.json({ detail: "boom" }, { status: 500 })
				: HttpResponse.json({ id: 90 + posts.length, mode: "paper", stake: 100, legs: [] }, { status: 201 });
		}),
	);
	await renderAt("/markets/had");
	await screen.findByTestId("market-pick-1-h");
	await user.click(screen.getByTestId("market-pick-1-h"));
	await user.click(screen.getByTestId("market-pick-2-h"));
	await user.click(screen.getByTestId("dock-tab-slip"));
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());
	await user.click(screen.getByTestId("unified-slip-submit"));
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeDisabled());

	cleanup();
	await renderAt("/markets/had");
	await user.click(await screen.findByTestId("dock-tab-slip"));
	const submit = screen.getByTestId("unified-slip-submit");
	expect(submit).toBeDisabled();
	expect(submit).toHaveTextContent("提交中");
	expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(2)");

	release();
	await waitFor(() => expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(1)"));
	await waitFor(() => expect(screen.getByTestId("unified-slip-submit")).toBeEnabled());

	await user.click(screen.getByTestId("unified-slip-submit"));
	await waitFor(() => expect(screen.getByTestId("dock-tab-slip")).toHaveTextContent("(0)"));
	expect(posts).toHaveLength(3);
	expect(posts.every((post) => post.legs.length === 1)).toBe(true);
	expect(posts[2]?.client_request_id).toBe(posts[1]?.client_request_id);
});
