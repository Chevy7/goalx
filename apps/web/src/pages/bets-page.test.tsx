import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, expect, test } from "vitest";
import { basketStore } from "../lib/basket-store";
import { betsFixture, resetBetExecutionMockState, todayFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

beforeEach(() => {
	basketStore.reset();
	resetBetExecutionMockState();
});

/**
 * 票 16 投注生命周期测试：三段分组（未锁定建议/已锁定/已结算）+ 组头计数与
 * 状态徽章（胜=profit 红、负=loss 绿、底纹文字前景色）、真实回录右侧 Drawer
 * （建议快照 vs 实际条款对照 + 金额≠建议提示）、赛果同步面板点亮态（票 42：
 * 上次同步/来源/待出数 + 待人工清单 + 主动触发）与待出列表、人工兜底表单
 * （更正必填原因/影响预览）、锁定开赛 <5 分钟警示（不阻止）。
 */

async function renderBets() {
	await router.navigate({ to: "/bets" });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("groups suggestions, locked and settled with strict dual-ledger isolation and semantic status badges", async () => {
	const user = userEvent.setup();
	renderBets();

	expect(await screen.findByTestId("section-suggestions")).toHaveTextContent("未锁定建议");
	expect(screen.getByTestId("section-locked")).toHaveTextContent("已锁定");
	expect(screen.getByTestId("section-settled")).toHaveTextContent("已结算");

	// 默认纸面账本（WC-05 强隔离）：仅显示纸面建议 #1（¥100.00）与纸面已结算 #2（+26.60）
	const paperSuggestions = within(screen.getByTestId("section-suggestions")).getAllByTestId("bet-row");
	expect(paperSuggestions).toHaveLength(1);
	expect(paperSuggestions[0]).toHaveTextContent("¥100.00");
	expect(screen.getByTestId("section-locked")).toHaveTextContent("无已锁定注——建议锁定后在这里等待开奖。");

	const paperSettledRows = within(screen.getByTestId("section-settled")).getAllByTestId("bet-row");
	expect(paperSettledRows).toHaveLength(1);
	const paperSettled = paperSettledRows[0];
	if (!paperSettled) throw new Error("expected a settled paper row");
	expect(within(paperSettled).getByTestId("mode-paper")).toHaveTextContent("纸面");
	expect(within(paperSettled).getByText("胜")).toHaveClass("bg-profit/10", "text-foreground");
	expect(within(paperSettled).getByText("+26.60")).toHaveClass("text-profit");
	expect(within(paperSettled).getByText("缺 closing")).toBeInTheDocument();

	// 切换至真金实盘账本：仅显示真金建议 #3（¥50.00）与真金已结算 #4（+10.80），不混排纸面行
	await user.click(screen.getByTestId("ledger-switch-live"));
	const liveSuggestions = within(await screen.findByTestId("section-suggestions")).getAllByTestId("bet-row");
	expect(liveSuggestions).toHaveLength(1);
	expect(liveSuggestions[0]).toHaveTextContent("¥50.00");

	const liveSettledRows = within(screen.getByTestId("section-settled")).getAllByTestId("bet-row");
	expect(liveSettledRows).toHaveLength(1);
	const liveSettled = liveSettledRows[0];
	if (!liveSettled) throw new Error("expected a settled live row");
	expect(within(liveSettled).getByTestId("mode-live")).toHaveTextContent("真金");
	expect(within(liveSettled).getByText("¥10.00→¥12.00")).toBeInTheDocument();
	expect(within(liveSettled).getByText(/2\.00→1\.90/)).toBeInTheDocument();
	expect(within(liveSettled).getByText("live 单独分组")).toBeInTheDocument();
});

test("locked-open bets wait in the locked section with pending hint", async () => {
	const lockedOpen = {
		...betsFixture[1],
		id: 21,
		status: "open",
		payout: null,
		profit: null,
		settled_at: null,
	};
	server.use(http.get("*/api/v1/bets", () => HttpResponse.json([lockedOpen])));
	renderBets();

	const section = await screen.findByTestId("section-locked");
	expect(section).toHaveTextContent("已锁定 1");
	expect(section).toHaveTextContent("1 注待开奖/结算");
	const row = within(section).getByTestId("bet-row");
	expect(within(row).getByText("未结")).toHaveClass("bg-muted", "text-muted-foreground");
	// 未结注盈亏列中性占位
	expect(row).toHaveTextContent("—");
	expect(screen.getByTestId("section-suggestions")).toHaveTextContent("无未锁定建议。");
	expect(screen.getByTestId("section-settled")).toHaveTextContent("尚无已结算注——开奖导入并结算后在这里复盘。");
});

test("locks a paper suggestion as a slip without touching bankroll", async () => {
	const user = userEvent.setup();
	renderBets();

	await user.click(await screen.findByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已锁定纸面票 #1（¥100.00");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("不产生真金流水");
});

test("warns when locking within 5 minutes of kickoff, then continues on confirm", async () => {
	const user = userEvent.setup();
	let lockPosts = 0;
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json([{ ...todayFixture[0], kickoff_utc: new Date(Date.now() + 3 * 60_000).toISOString() }]),
		),
		http.post("*/api/v1/bet-slips", async () => {
			lockPosts += 1;
			return HttpResponse.json({
				id: 1,
				mode: "paper",
				placed_at: null,
				note: null,
				created_at: "2026-09-12T19:00:00+00:00",
				bet_count: 1,
				stake_total: 100,
				profit_total: 0,
			});
		}),
	);
	renderBets();

	// 第一次点击：只警示不锁定（规则前置不阻止，警示后可继续）
	await user.click(await screen.findByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("3 分钟后开赛（不足 5 分钟）");
	expect(lockPosts).toBe(0);

	// 再次点击：确认继续锁定
	await user.click(screen.getByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已锁定纸面票 #1");
	expect(lockPosts).toBe(1);
});

test("warns on already-kicked-off fixtures before locking", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json([{ ...todayFixture[0], kickoff_utc: new Date(Date.now() - 60 * 60_000).toISOString() }]),
		),
	);
	renderBets();

	await user.click(await screen.findByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("含已开赛场次");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("锁定晚于开赛");
});

test("records a live purchase in the unified execution receipt sheet", async () => {
	const user = userEvent.setup();
	let captured: unknown = null;
	server.use(
		http.post("*/api/v1/bets/:betId/execution-receipt", async ({ params, request }) => {
			captured = await request.json();
			return HttpResponse.json(
				{
					id: 9,
					bet_id: Number(params["betId"]),
					slip_id: 9,
					outcome: "purchased",
					decision_joint_odds: 1.9,
					walk_away_floor: null,
					terminal_odds: 1.85,
					slippage_odds: -0.05,
					slippage_ev_delta: null,
					printed_stake: 60,
					printed_at: "2026-09-12T10:30:00.000Z",
					bankroll_delta: -60,
					expected_payout: 111,
					note: null,
					recorded_at: "2026-09-12T10:30:05.000Z",
				},
				{ status: 201 },
			);
		}),
	);
	await router.navigate({ to: "/portfolio", search: { tab: "lifecycle", mode: "live" } });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);

	await user.click(await screen.findByTestId("open-shop-sheet-3"));
	expect(await screen.findByTestId("shop-execution-sheet")).toBeInTheDocument();
	await user.clear(screen.getByTestId("shop-printed-stake"));
	await user.type(screen.getByTestId("shop-printed-stake"), "60");
	await user.clear(screen.getByTestId("shop-terminal-odds"));
	await user.type(screen.getByTestId("shop-terminal-odds"), "1.85");
	await user.type(screen.getByTestId("shop-printed-at"), "2026-09-12T18:30");
	await user.click(screen.getByTestId("shop-confirm-purchased"));

	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已回录实票 @1.85");
	expect(captured).toMatchObject({
		outcome: "purchased",
		printed_stake: 60,
		terminal_odds: 1.85,
		leg_actual_odds: { "2": 1.85 },
	});
	await waitFor(() => expect(screen.queryByTestId("shop-execution-sheet")).not.toBeInTheDocument());
});

test("imports a draw result and shows the settlement summary", async () => {
	const user = userEvent.setup();
	renderBets();

	await screen.findByText("周六003 A 队 vs B 队");
	await user.selectOptions(screen.getByTestId("draw-fixture"), "3");
	await user.type(screen.getByTestId("draw-home"), "2");
	await user.type(screen.getByTestId("draw-away"), "1");
	await user.click(screen.getByRole("button", { name: "导入" }));

	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已导入 1 条开奖结果");

	await user.click(screen.getByRole("button", { name: "结算批跑" }));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("结算完成：1 注落定");
});

test("previews a correction with affected bets before importing", async () => {
	const user = userEvent.setup();
	renderBets();

	// fixture 1 已有结果 → 更正原因必填 + 预览面板
	await screen.findByText("周六001 阿森纳 vs 切尔西");
	await user.selectOptions(screen.getByTestId("draw-fixture"), "1");
	expect(screen.getByTestId("draw-correction-reason")).toBeRequired();
	await user.type(screen.getByTestId("draw-home"), "0");
	await user.type(screen.getByTestId("draw-away"), "1");
	await user.type(screen.getByTestId("draw-correction-reason"), "official fix");
	await user.click(screen.getByTestId("draw-preview"));

	const panel = await screen.findByTestId("draw-preview-result");
	expect(panel).toHaveTextContent("更正");
	expect(await screen.findByTestId("preview-affected-row")).toHaveTextContent("-28.60");
});

test("void result entry carries the void reason", async () => {
	const user = userEvent.setup();
	let captured: unknown = null;
	server.use(
		http.post("*/api/v1/draw-results", async ({ request }) => {
			captured = await request.json();
			return HttpResponse.json({ imported: 1 }, { status: 201 });
		}),
	);
	renderBets();

	await screen.findByText("周六003 A 队 vs B 队");
	await user.selectOptions(screen.getByTestId("draw-fixture"), "3");
	await user.type(screen.getByTestId("draw-home"), "0");
	await user.type(screen.getByTestId("draw-away"), "0");
	await user.click(screen.getByTestId("draw-void"));
	await user.type(screen.getByTestId("draw-void-reason"), "腰斩");
	await user.click(screen.getByRole("button", { name: "导入" }));

	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已导入 1 条开奖结果");
	expect(captured).toMatchObject({
		results: [{ fixture_id: 3, void: true, void_reason: "腰斩" }],
	});
});

test("sync panel shows last run, manual list and triggers sync; pending fixtures list kept", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json([
				{
					...todayFixture[0],
					fixture_id: 9,
					match_code: "周五001",
					home_team: "C 队",
					away_team: "D 队",
					kickoff_utc: new Date(Date.now() - 60 * 60_000).toISOString(),
				},
			]),
		),
		http.get("*/api/v1/bets", () =>
			HttpResponse.json([
				{
					...betsFixture[0],
					id: 30,
					legs: [
						{
							fixture_id: 9,
							market_code: "had",
							selection_code: "h",
							locked_odds: 2.05,
							actual_odds: null,
							goal_line: null,
						},
					],
				},
			]),
		),
	);
	renderBets();

	// 票 42 点亮态：上次同步（时点/来源/计数）+ 待出数 + 待人工清单
	const status = await screen.findByTestId("sync-status");
	await waitFor(() => expect(status).toHaveTextContent("上次同步"));
	expect(status).toHaveTextContent("来源 sporttery.cn");
	expect(status).toHaveTextContent("新 12 / 一致 3");
	expect(status).toHaveTextContent("待出 2 场");
	const manual = await screen.findByTestId("sync-pending-manual");
	expect(manual).toHaveTextContent("周三014：not_finished");
	expect(manual).toHaveTextContent("周三009：stored_differs");

	const row = await screen.findByTestId("draw-pending-row");
	expect(row).toHaveTextContent("周五001");
	expect(row).toHaveTextContent("C 队 vs D 队");
	expect(row).toHaveTextContent("开赛");
	expect(row).toHaveTextContent("挂未结注");

	// 待出场次一键带入人工录入表单
	await user.click(screen.getByRole("button", { name: "录入 周五001" }));
	expect(screen.getByTestId("draw-fixture")).toHaveValue("9");

	// 主动触发：成功消息带来源与计数（刷新后状态仍可查）
	await user.click(screen.getByTestId("sync-trigger"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent(
		"同步完成：新落库 12 场、一致 3 场、待人工 2 场（来源 sporttery.cn）",
	);
});

test("pending entry button resets stale form values instead of carrying them over", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/today", () =>
			HttpResponse.json([
				{
					...todayFixture[0],
					fixture_id: 9,
					match_code: "周五001",
					home_team: "C 队",
					away_team: "D 队",
					kickoff_utc: new Date(Date.now() - 60 * 60_000).toISOString(),
				},
				{
					...todayFixture[0],
					fixture_id: 10,
					match_code: "周五002",
					home_team: "E 队",
					away_team: "F 队",
					kickoff_utc: new Date(Date.now() - 55 * 60_000).toISOString(),
				},
			]),
		),
		http.get("*/api/v1/bets", () => HttpResponse.json([])),
	);
	renderBets();

	// 给 A 场输入 2:1 未导入,点 B 场「录入」——修复前 2:1 残留,再导入即记成 B 的官方赛果(票 A4)
	await user.click(await screen.findByRole("button", { name: "录入 周五001" }));
	await user.type(screen.getByTestId("draw-home"), "2");
	await user.type(screen.getByTestId("draw-away"), "1");
	await user.click(screen.getByRole("button", { name: "录入 周五002" }));
	expect(screen.getByTestId("draw-fixture")).toHaveValue("10");
	// number input 空值断言走 .value（jest-dom 的 toHaveValue 对 number 空值是 null 语义）
	expect((screen.getByTestId("draw-home") as HTMLInputElement).value).toBe("");
	expect((screen.getByTestId("draw-away") as HTMLInputElement).value).toBe("");
});

test("sync trigger surfaces source errors without losing the panel", async () => {
	const user = userEvent.setup();
	server.use(
		http.post("*/api/v1/draw-sync/run", () =>
			HttpResponse.json({ detail: "draw sync source error: boom" }, { status: 502 }),
		),
	);
	renderBets();

	await user.click(await screen.findByTestId("sync-trigger"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("同步失败");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("draw sync source error");
	// 状态区不受触发失败影响（上次同步仍在）
	expect(screen.getByTestId("sync-status")).toHaveTextContent("上次同步");
});

test("surfaces lock and import errors", async () => {
	const user = userEvent.setup();
	server.use(
		http.post("*/api/v1/bet-slips", () =>
			HttpResponse.json({ detail: "fixture 3 不可投: sale_stopped" }, { status: 400 }),
		),
	);
	renderBets();

	await user.click(await screen.findByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("锁定失败");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("sale_stopped");

	// detail 为对象时 JSON 透出，不显示 [object Object]
	server.use(
		http.post("*/api/v1/bet-slips", () => HttpResponse.json({ detail: { code: "bad_leg" } }, { status: 400 })),
	);
	await user.click(screen.getByTestId("lock-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("bad_leg");

	server.use(http.post("*/api/v1/draw-results", () => HttpResponse.json({ detail: "404" }, { status: 404 })));
	await user.selectOptions(screen.getByTestId("draw-fixture"), "2");
	await user.type(screen.getByTestId("draw-home"), "1");
	await user.type(screen.getByTestId("draw-away"), "1");
	await user.click(screen.getByRole("button", { name: "导入" }));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("导入失败");
});

test("empty scores disable preview and import buttons (票 02 B14 捎车)", async () => {
	const user = userEvent.setup();
	renderBets();

	await screen.findByText("周六003 A 队 vs B 队");
	await user.selectOptions(screen.getByTestId("draw-fixture"), "3");
	// 只选场次、比分留空——修复前 Number("") coercion 0:0 会被预览/导入
	expect(screen.getByTestId("draw-preview")).toBeDisabled();
	expect(screen.getByTestId("draw-import")).toBeDisabled();
	// 补齐比分即解禁
	await user.type(screen.getByTestId("draw-home"), "2");
	await user.type(screen.getByTestId("draw-away"), "0");
	expect(screen.getByTestId("draw-preview")).toBeEnabled();
	expect(screen.getByTestId("draw-import")).toBeEnabled();
});

test("surfaces preview errors", async () => {
	const user = userEvent.setup();
	server.use(
		http.post("*/api/v1/draw-results/preview", () => HttpResponse.json({ detail: { code: "stale" } }, { status: 400 })),
	);
	renderBets();

	await screen.findByText("周六003 A 队 vs B 队");
	await user.selectOptions(screen.getByTestId("draw-fixture"), "3");
	await user.type(screen.getByTestId("draw-home"), "1");
	await user.type(screen.getByTestId("draw-away"), "1");
	await user.click(screen.getByTestId("draw-preview"));

	expect(await screen.findByTestId("bets-message")).toHaveTextContent("预览失败");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("stale");
});

test("surfaces live recording errors with object details", async () => {
	const user = userEvent.setup();
	server.use(
		http.post("*/api/v1/bets/:betId/execution-receipt", () =>
			HttpResponse.json({ detail: { code: "double_record" } }, { status: 400 }),
		),
	);
	await router.navigate({ to: "/portfolio", search: { tab: "lifecycle", mode: "live" } });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);

	await user.click(await screen.findByTestId("open-shop-sheet-3"));
	await user.click(screen.getByTestId("shop-confirm-purchased"));

	expect(await screen.findByTestId("shop-receipt-error")).toHaveTextContent("double_record");
});

test("surfaces settlement errors", async () => {
	const user = userEvent.setup();
	server.use(http.post("*/api/v1/settlements/run", () => HttpResponse.json({ detail: "x" }, { status: 500 })));
	renderBets();

	await user.click(await screen.findByRole("button", { name: "结算批跑" }));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("结算失败");
});

test("lists slip-level status with stake and profit totals", async () => {
	renderBets();

	const rows = await screen.findAllByTestId("slip-row");
	const section = screen.getByTestId("section-slips");
	expect(section).toHaveTextContent("票级状态");
	// 固定票行：注数/票金/盈亏读 bets 口径
	const fixed = rows[0] as HTMLElement;
	expect(fixed).toHaveTextContent("纸面");
	expect(fixed).toHaveTextContent("¥100.00");
	// 池票行（票 07 案例 4）：bet_count/stake_total 恒 0——回读组合口径
	// 10 注 ¥20，奖金引擎未实现不把默认零当实绩
	const pool = rows[1] as HTMLElement;
	expect(pool).toHaveTextContent("10");
	expect(pool).toHaveTextContent("¥20.00");
	expect(within(pool).getByTestId("slip-pool-pending")).toHaveTextContent("待结算");
	expect(pool).not.toHaveTextContent("+0.00");
	// 全隔离池票（correctness F1）：活口径 0 组合但有隔离行——仍按池票待结算，
	// 不冒充固定票把默认零当实绩
	const quarantined = rows[2] as HTMLElement;
	expect(within(quarantined).getByTestId("slip-pool-pending")).toHaveTextContent("待结算");
	expect(quarantined).not.toHaveTextContent("+0.00");
});

test("shows empty states honestly when there are no bets", async () => {
	server.use(
		http.get("*/api/v1/bets", () => HttpResponse.json([])),
		http.get("*/api/v1/bet-slips", () => HttpResponse.json([])),
	);
	renderBets();

	expect(await screen.findByText("无未锁定建议。")).toBeInTheDocument();
	expect(screen.getByText("无已锁定注——建议锁定后在这里等待开奖。")).toBeInTheDocument();
	expect(screen.getByText("尚无已结算注——开奖导入并结算后在这里复盘。")).toBeInTheDocument();
	expect(screen.getByText("无回录票。")).toBeInTheDocument();
});

// ---- boundary-hardening 票 04：价变确认 + 价格来源维度 ----

test("lock price-drift 409 → confirm at server price (票 04 裁决①)", async () => {
	const user = userEvent.setup();
	await renderBets();
	await screen.findByTestId("section-suggestions");
	const bodies: Array<Record<string, unknown>> = [];
	let calls = 0;
	server.use(
		http.post("*/api/v1/bet-slips", async ({ request }) => {
			calls += 1;
			bodies.push((await request.json()) as Record<string, unknown>);
			if (calls === 1) {
				return HttpResponse.json(
					{
						detail: {
							message: "报价已变: fixture 1 h: 5.8（快照 #147）",
							current_quotes: [
								{
									fixture_id: 1,
									selection_code: "h",
									server_odds: 5.8,
									snapshot_id: 147,
									observed_at: "2026-11-03T10:00:00+00:00",
								},
							],
						},
					},
					{ status: 409 },
				);
			}
			return HttpResponse.json(
				{
					id: 77,
					mode: "paper",
					placed_at: "t",
					note: null,
					created_at: "t",
					bet_count: 1,
					stake_total: 100,
					profit_total: 0,
				},
				{ status: 201 },
			);
		}),
	);
	await user.click(screen.getByTestId("lock-1"));
	const confirm = await screen.findByTestId("price-confirm-1");
	expect(confirm).toHaveTextContent("按新价 5.80 确认锁定");
	expect(screen.getByTestId("bets-message")).toHaveTextContent("报价已变");
	await user.click(confirm);
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已锁定纸面票 #77");
	expect(bodies[1]?.["allow_price_update"]).toBe(true);
});

test("price source dimension visible on rows across isolated ledgers (票 04 裁决②)", async () => {
	const user = userEvent.setup();
	await renderBets();
	await screen.findByTestId("section-suggestions");
	expect(screen.getAllByTestId("price-source-system_paper")[0]).toHaveTextContent("系统纸面");
	await user.click(screen.getByTestId("ledger-switch-live"));
	expect((await screen.findAllByTestId("price-source-live_backfill"))[0]).toHaveTextContent("真实回录");
});

test("expands and collapses cross-venue hedge calculator on open locked single HAD bet", async () => {
	const user = userEvent.setup();
	const lockedSingle = {
		...betsFixture[1],
		id: 301,
		status: "open",
		purchased: true,
		payout: null,
		profit: null,
		settled_at: null,
		legs: [
			{
				fixture_id: 1,
				match_code: "周六001",
				home_team: "阿森纳",
				away_team: "切尔西",
				market_code: "had",
				selection_code: "h",
				locked_odds: 2.15,
				actual_odds: null,
				goal_line: null,
			},
		],
	};
	server.use(
		http.get("*/api/v1/bets", () => HttpResponse.json([lockedSingle])),
		http.get("*/api/v1/polymarket/shadow", () => HttpResponse.json([])),
	);
	await renderBets();

	const toggle = await screen.findByTestId("bet-hedge-toggle-301");
	expect(toggle).toHaveTextContent("跨场域对冲试算");
	await user.click(toggle);
	expect(await screen.findByTestId("bet-hedge-panel-301")).toBeInTheDocument();
	expect(toggle).toHaveTextContent("收起对冲");

	await user.click(toggle);
	expect(screen.queryByTestId("bet-hedge-panel-301")).not.toBeInTheDocument();
});

test("WC-05 & WC-10: /portfolio?tab=lifecycle isolates paper/live ledgers, cancels drafts, batch-locks, shows overnight pending & pool payout states", async () => {
	const user = userEvent.setup();
	let batchBody: unknown = null;
	let cancelBody: unknown = null;
	const p2 = {
		...betsFixture[0],
		id: 12,
		stake: 24,
		created_at: "2026-09-12T10:30:00+00:00",
	};
	server.use(
		http.get("*/api/v1/bets", ({ request }) => {
			const sp = new URL(request.url).searchParams;
			const all = [...betsFixture, p2];
			return HttpResponse.json(sp.get("only_open") === "true" ? all.filter((b) => b.status === "open") : all);
		}),
		http.get("*/api/v1/draw-results/pending", () =>
			HttpResponse.json([
				{
					fixture_id: 88,
					match_code: "周五012",
					business_date: "2026-09-11",
					competition: "西甲",
					home_team: "皇马",
					away_team: "塞维利亚",
					kickoff_utc: "2026-09-11T19:00:00+00:00",
					has_open_bet: true,
					kicked_off: true,
				},
			]),
		),
		http.get("*/api/v1/bet-slips", () =>
			HttpResponse.json([
				{
					id: 51,
					mode: "paper",
					placed_at: null,
					note: null,
					created_at: "2026-09-18T07:00:00+00:00",
					bet_count: 0,
					stake_total: 0,
					profit_total: 0,
					combination_count: 4,
					pool_stake_total: 8,
					quarantined_combinations: 0,
					pool_period_id: 1,
					pool_period_no: "26180",
					pool_market_code: "pick9",
					pool_settlement_status: "awaiting_payout_tier",
				},
				{
					id: 52,
					mode: "paper",
					placed_at: null,
					note: null,
					created_at: "2026-09-18T08:00:00+00:00",
					bet_count: 0,
					stake_total: 0,
					profit_total: 0,
					combination_count: 2,
					pool_stake_total: 4,
					quarantined_combinations: 0,
					pool_period_id: 1,
					pool_period_no: "26180",
					pool_market_code: "pick9",
					pool_settlement_status: "settled",
					pool_tier_hits: { "1": 1 },
					pool_gross_payout: 12000,
					pool_tax_withheld: 2400,
					pool_net_payout: 9600,
					pool_net_profit: 9596,
				},
			]),
		),
		http.post("*/api/v1/bet-slips", async ({ request }) => {
			batchBody = await request.json();
			return HttpResponse.json(
				{
					id: 88,
					mode: "paper",
					placed_at: "t",
					note: null,
					created_at: "t",
					bet_count: 2,
					stake_total: 124,
					profit_total: 0,
					combination_count: 0,
					pool_stake_total: 0,
					quarantined_combinations: 0,
				},
				{ status: 201 },
			);
		}),
		http.post("*/api/v1/bets/:betId/cancel", async ({ params, request }) => {
			cancelBody = { betId: Number(params["betId"]), ...((await request.json()) as Record<string, unknown>) };
			return HttpResponse.json({
				...betsFixture[0],
				id: Number(params["betId"]),
				status: "cancelled",
				cancelled_at: "2026-09-12T12:00:00+00:00",
				cancel_reason: "误选作废",
			});
		}),
	);

	await router.navigate({ to: "/portfolio", search: { tab: "lifecycle", mode: "live" } });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);

	// 真金实盘视角：严禁展示纸面建议与“锁定纸面”按钮，且合并为单一“实票回录 / 打票”入口
	const liveSuggestions = await screen.findByTestId("section-suggestions");
	expect(within(liveSuggestions).queryByTestId("lock-1")).not.toBeInTheDocument();
	expect(within(liveSuggestions).queryByTestId("mode-paper")).not.toBeInTheDocument();
	expect(within(liveSuggestions).queryByTestId("open-actual-3")).not.toBeInTheDocument();
	expect(within(liveSuggestions).getByTestId("open-shop-sheet-3")).toHaveTextContent("实票回录 / 打票");

	// 待出赛果包含跨夜场次（皇马 vs 塞维利亚 + 挂未结注）
	expect(await screen.findByTestId("draw-pending")).toHaveTextContent("皇马 vs 塞维利亚");
	expect(screen.getByTestId("draw-pending")).toHaveTextContent("挂未结注");

	// 切换至纸面模拟盘：展示纸面建议、批量锁单、作废与池票派彩状态
	await user.click(screen.getByTestId("ledger-switch-paper"));
	expect(await screen.findByTestId("lock-1")).toBeInTheDocument();
	expect(screen.queryByTestId("open-shop-sheet-3")).not.toBeInTheDocument();

	// 池票状态：待补官方派彩奖金 & 已结算税后净利
	expect(screen.getByTestId("slip-pool-awaiting-payout")).toHaveTextContent("待补官方派彩奖金");
	expect(screen.getByTestId("slip-pool-settled")).toHaveTextContent(
		"+9596.00（命中 1注一等奖 · 毛奖 ¥12000.00 · 已扣税 ¥2400.00）",
	);

	// 勾选两笔纸面草稿批量锁定为同一张票据
	await user.click(screen.getByTestId("select-bet-1"));
	await user.click(screen.getByTestId("select-bet-12"));
	await user.click(screen.getByTestId("batch-lock-btn"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已批量锁定 2 笔纸面建议为票 #88");
	expect(batchBody).toMatchObject({ bet_ids: [12, 1] });

	// 作废未锁定建议
	await user.click(screen.getByTestId("cancel-bet-1"));
	await user.type(screen.getByTestId("cancel-reason-1"), "误选作废");
	await user.click(screen.getByTestId("confirm-cancel-1"));
	expect(await screen.findByTestId("bets-message")).toHaveTextContent("已作废建议 #1");
	expect(cancelBody).toEqual({ betId: 1, reason: "误选作废" });
});
