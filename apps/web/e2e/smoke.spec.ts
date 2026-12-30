import { test as base, expect } from "@playwright/test";
import { mockSelection } from "../src/mocks/valuations";
import { expectNoSeriousAxeViolations } from "./axe-baseline";

/**
 * Ticket v4-01: zero-tolerance pageerror fixture attached to every smoke test
 * so any uncaught production bundle / ECharts constructor error fails immediately.
 */
const test = base.extend<{ _noPageErrors: undefined }>({
	_noPageErrors: [
		async ({ page }, use) => {
			const errors: Error[] = [];
			const onPageError = (error: Error) => errors.push(error);
			page.on("pageerror", onPageError);
			await use(undefined);
			page.off("pageerror", onPageError);
			expect(
				errors.map((err) => `${err.name}: ${err.message}`),
				"uncaught pageerror(s) detected in production build",
			).toEqual([]);
		},
		{ auto: true },
	],
});

/**
 * 票 13 IA 落地后的 smoke：导航/占位路由/主题切换 + 每页 axe 基调。
 * smoke 假定后端不可用也能跑（降级路径），除环境里恰有常驻后端时数据路径照常。
 */

const ALL_ROUTES = [
	{ path: "/desk", heading: "GoalX · 作战台 · 盘面扫描" },
	{ path: "/desk?view=triage", heading: "GoalX · 作战台 · 分诊归因" },
	{ path: "/fixtures/1", heading: "GoalX · 单场深研" },
	{ path: "/desk?view=tape&venue=sporttery&marketGroup=had_hhad", heading: "GoalX · 作战台 · 盘面扫描" },
	{ path: "/desk?view=tape&venue=sporttery&marketGroup=goals", heading: "GoalX · 作战台 · 盘面扫描" },
	{ path: "/desk?view=pool", heading: "GoalX · 作战台 · 彩池构票" },
	{ path: "/portfolio?tab=lifecycle", heading: "GoalX · 投注" },
	{ path: "/portfolio?tab=history", heading: "GoalX · 历史" },
	{ path: "/lab?tab=lifecycle", heading: "GoalX · 验证" },
	{ path: "/portfolio?tab=ledger", heading: "GoalX · 资金" },
	{ path: "/portfolio?tab=attribution", heading: "GoalX · 纸面账户" },
	{ path: "/lab?tab=calibration", heading: "GoalX · 准确率" },
	{ path: "/glossary", heading: "GoalX · 词典" },
	{ path: "/lab?tab=review", heading: "GoalX · 复核" },
	{ path: "/ops", heading: "GoalX · 语料与哨兵" },
] as const;

test("overview triage is accessible under converged /desk and home lands on tape", async ({ page }) => {
	await page.goto("/");

	await expect(page).toHaveURL(/\/desk\?view=tape$/);
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await expect(page.getByRole("navigation", { name: "主导航" })).toBeVisible();
	await page.getByTestId("desk-tabs").getByRole("link", { name: "分诊归因" }).click();
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 分诊归因" })).toBeVisible();
	await expect(page.getByTestId("overview-todos").or(page.getByTestId("empty-state")).first()).toBeVisible({
		timeout: 20_000,
	});
});

test("4+1 navigation rail matches Workstation v3 IA and 3-mode /desk convergence", async ({ page }) => {
	await page.goto("/desk?view=tape");

	const primary = page.getByRole("navigation", { name: "主导航" });
	for (const label of ["作战台", "单场深研", "票据与账本", "量化实验室", "语料与哨兵"]) {
		await expect(primary.getByRole("link", { name: label })).toBeVisible();
	}
	const secondary = page.getByRole("navigation", { name: "次级导航" });
	await expect(secondary.getByRole("link", { name: "词典" })).toBeVisible();
	await expect(primary.getByRole("link", { name: "作战台" })).toHaveAttribute("aria-current", "page");

	const tabs = page.getByTestId("desk-tabs");
	await expect(tabs.getByRole("link", { name: "盘面扫描" })).toHaveAttribute("aria-current", "page");

	await page.getByTestId("market-group-goals").click();
	await expect(page).toHaveURL(/marketGroup=goals/);
	await expect(page.getByTestId("goals-caliber")).toContainText("比分矩阵推导");

	await tabs.getByRole("link", { name: "彩池构票" }).click();
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 彩池构票" })).toBeVisible();
	await page.getByTestId("pool-game-switcher").getByRole("link", { name: "四场进球" }).click();
	await expect(page.getByTestId("pool4-caliber")).toContainText("比分矩阵格聚合");

	await primary.getByRole("link", { name: "票据与账本" }).click();
	await expect(page).toHaveURL(/\/portfolio$/);
	await expect(primary.getByRole("link", { name: "票据与账本" })).toHaveAttribute("aria-current", "page");
	await expect(primary.getByRole("link", { name: "作战台" })).not.toHaveAttribute("aria-current");
});

test("legacy routes redirect losslessly without dropping basket draft", async ({ page }) => {
	await page.addInitScript(() => {
		localStorage.setItem(
			"goalx:basket",
			JSON.stringify({
				hadLegs: [
					{
						fixture_id: 1,
						match_code: "周三001",
						home_team: "阿森纳",
						away_team: "切尔西",
						kickoff_utc: "2026-12-26T12:00:00Z",
						selection: "h",
						odds: 2.42,
						single_eligible: true,
						request_id: "e2e-keep-1",
					},
				],
				goalsLegs: [],
				stake: "100",
				strategyVersion: "",
				mode: "paper",
				hadPending: false,
				goalsPending: false,
			}),
		);
	});
	await page.goto("/today");
	await expect(page).toHaveURL(/\/desk\?view=tape$/);
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();

	await page.goto("/markets/had");
	await expect(page).toHaveURL(/\/desk\?view=tape.*venue=sporttery/);

	await page.goto("/bets");
	await expect(page).toHaveURL(/\/portfolio\?tab=lifecycle$/);

	await page.goto("/settings");
	await expect(page).toHaveURL(/\/ops\?tab=sentinel$/);
	await expect(page.getByTestId("ops-panel-sentinel")).toBeVisible();

	const persisted = await page.evaluate(() => JSON.parse(localStorage.getItem("goalx:basket") || "{}"));
	expect(persisted.hadLegs).toHaveLength(1);
	expect(persisted.hadLegs[0].request_id).toBe("e2e-keep-1");
});

test("Cmd+K command palette navigates to /ops and /fixtures/1", async ({ page }) => {
	await page.goto("/desk");
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await page.getByTestId("cmdk-trigger").click();
	await expect(page.getByTestId("command-palette")).toBeVisible();
	await page.getByTestId("command-palette-input").fill("哨兵");
	await page.getByTestId("command-item-ops-sentinel").click();
	await expect(page).toHaveURL(/\/ops\?tab=sentinel$/);
	await expect(page.getByTestId("ops-panel-sentinel")).toBeVisible();
});

test("ops sentinel workspace degrades honestly when backend offline and renders live sentinel data", async ({
	page,
}) => {
	await page.route("**/api/v1/ops/sentinel", (route) =>
		route.fulfill({
			json: {
				checked_at: "2026-12-25T12:00:00+00:00",
				overall_status: "degraded",
				headline: "哨兵降级 · 1 项待查",
				degraded_reasons: ["night_summary_unavailable"],
				pending_adjudications: 0,
				findings: [],
				publications: [],
				watermarks: [],
				quarantine: { status: "ok", total: 0, bronze_count: 0, raw_count: 0, recent: [] },
				disk: { path: "/tmp", free_gib: 80.0, total_gib: 256.0, threshold_gib: 25.0, status: "ok" },
				channels: { macos_enabled: true, smtp_configured: false },
				recent_alerts: [],
			},
		}),
	);
	await page.route("**/api/v1/ops/anchors**", (route) =>
		route.fulfill({
			json: {
				status: "degraded",
				degraded_reason: "no_fixtures_in_window",
				checked_at: "2026-12-25T12:00:00+00:00",
				weekly_axes: [],
				competitions: [],
			},
		}),
	);
	await page.goto("/ops");
	await expect(page.getByTestId("ops-overall-banner")).toContainText("哨兵降级");
	await expect(page.getByTestId("status-bar-sentinel")).toContainText("哨兵降级");
	await expectNoSeriousAxeViolations(page);

	await page.getByTestId("ops-tabs").getByRole("link", { name: "尖锐锚覆盖" }).click();
	await expect(page.getByTestId("ops-anchors-degraded")).toBeVisible();
});

// 票 18：词典页真实落地——词条常显、检索过滤、无结果 no-data 空状态
// （票 wb-05 起含进球矩阵词条，票 wb-06 起 Kelly/建议仓位两词条，票 39 起
// 共识低置信，票 40 起 CLV 基准分层，票 41 起注级 EV 快照，票 43 起彩池 EV，共 19）
test("glossary page lists first-batch entries, searches, and empties honestly", async ({ page }) => {
	await page.goto("/glossary");

	await expect(page.getByRole("heading", { name: "GoalX · 词典" })).toBeVisible();
	const list = page.getByTestId("glossary-list");
	await expect(list.getByTestId("glossary-card-ev")).toBeVisible();
	// 词条计数随票增补（WC-01 补齐 Workstation v3 十大核心词条后共 32 条）
	expect(await list.locator("article").count()).toBe(32);

	const search = page.getByTestId("glossary-search");
	await search.fill("clv_prob");
	await expect(list.getByTestId("glossary-card-clv")).toBeVisible();
	await expect(list.locator("article")).toHaveCount(1);

	await search.fill("量子纠缠");
	const empty = page.getByTestId("empty-state");
	await expect(empty).toBeVisible();
	await empty.getByRole("button", { name: "清空检索" }).click();
	await expect(list.locator("article")).toHaveCount(32);
});

// 票 17：历史页真实落地——口径行常显，聚合区/空态/降级三选一都算通过
test("history page shows the caliber line and renders aggregation or degrades honestly", async ({ page }) => {
	await page.goto("/history");
	await expect(page.getByRole("heading", { name: "GoalX · 历史" })).toBeVisible();
	await expect(page.getByTestId("history-caliber")).toContainText("统计已锁定且已结算的注");
	// 数据路径（常驻后端含已结算注）与无已结算注/后端不可用的三态空状态都算通过
	// （react-query 默认重试后才进 error 态，放宽超时；常驻后端下空态也在页内，
	// or() 会双命中 → .first() 放行严格模式）
	await expect(page.getByTestId("history-metrics").or(page.getByTestId("empty-state")).first()).toBeVisible({
		timeout: 20_000,
	});
	// 模式大标签常显，默认纸面
	await expect(page.getByTestId("mode-paper")).toHaveAttribute("aria-pressed", "true");
	await expectNoSeriousAxeViolations(page);
});

test("fixtures page renders data or degrades honestly", async ({ page }) => {
	await page.goto("/fixtures");

	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await expect(page.getByTestId("desk-filter-ribbon")).toBeVisible();
	await expect(page.getByTestId("fixtures-row").first().or(page.getByTestId("empty-state"))).toBeVisible({
		timeout: 20_000,
	});
});

test("fixture research page renders books or degrades honestly", async ({ page }) => {
	await page.goto("/fixtures/1");

	await expect(page.getByRole("heading", { name: "GoalX · 单场深研" })).toBeVisible();
	await expect(page.getByTestId("research-page").or(page.getByTestId("empty-state")).first()).toBeVisible({
		timeout: 20_000,
	});
});

test("evidence chain renders on the research page or the page degrades honestly", async ({ page }) => {
	await page.goto("/fixtures/1?tab=evidence");

	await expect(page.getByRole("heading", { name: "GoalX · 单场深研" })).toBeVisible();
	const pageData = page.getByTestId("research-page");
	await expect(pageData.or(page.getByTestId("empty-state")).first()).toBeVisible({ timeout: 20_000 });
	if (await pageData.isVisible()) {
		await expect(page.getByTestId("research-chain")).toBeVisible({ timeout: 20_000 });
	}
});

// 票 14：复核页点亮——队列（行/空态/降级三态其一）+ 盲评区块常驻
test("review page renders queue and blind review or degrades honestly", async ({ page }) => {
	await page.goto("/review");

	await expect(page.getByRole("heading", { name: "GoalX · 复核" })).toBeVisible();
	await expect(page.getByTestId("review-caliber")).toContainText("只进评测集");
	await expect(
		page
			.getByTestId("review-queue-row")
			.first()
			.or(page.getByTestId("review-queue-empty"))
			.or(page.getByTestId("empty-state")),
	).toBeVisible({ timeout: 20_000 });
});

// 票 wb-03：玩法页数据路径（推荐流/组合卡）或空态（组合无正 EV 机会是诚实结果）
// 或后端不可用降级——三者都算通过；组合空窗时推荐流照常渲染
test("had market page redirects into converged tape sporttery lens", async ({ page }) => {
	await page.goto("/markets/had");

	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await expect(page.getByTestId("venue-chip-sporttery")).toHaveAttribute("aria-pressed", "true");
	await expect(page.getByTestId("fixtures-row").first().or(page.getByTestId("empty-state"))).toBeVisible({
		timeout: 20_000,
	});
});

// 票 43：14场任9 页点亮——真实期次/对阵/分布（源B 同步）或后端不可用/
// 尚无期次数据的诚实降级，双路径都算通过（骨架横幅已随首期完整数据移除）
test("pool market page renders real periods or degrades honestly", async ({ page }) => {
	await page.goto("/markets/pool");

	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 彩池构票" })).toBeVisible();
	// 口径行常显：彩池口径（返奖率/份额）或降级态的兜底说明
	await expect(page.getByTestId("pool-caliber")).toBeVisible();
	// 同步状态行常显（后端不可用时也渲染"尚未同步"）
	await expect(page.getByTestId("pool-sync-info")).toBeVisible();
	// 数据路径（期次列表 + 真实槽位 + AI 代采待命/销量）或降级空态二选一
	const hasPeriods = page.getByTestId("pool-period-select");
	const degraded = page.getByTestId("empty-state").filter({ hasText: /连不上后端|尚无彩池期次/ });
	await expect(hasPeriods.or(degraded).first()).toBeVisible({ timeout: 20_000 });
	if (await hasPeriods.isVisible()) {
		// 真实数据路径：14 槽位（对阵或虚线缺场）+ 销量区块（AI 代采待命或实数据）
		const slots = page.getByTestId("pool-slots");
		await expect(slots.locator('[data-testid^="pool-slot-"]').first()).toBeVisible({ timeout: 20_000 });
		await expect(page.getByTestId("pool-sales")).toBeVisible();
		// 额度建议：奖池红线（只纸面 flat；live 档禁用占位）
		await expect(page.getByTestId("pool-tier-mapping")).toContainText("只纸面");
		// 提交：纸面池票（休眠态默认隐藏，需展开仅供份额研究）
		const studyBtn = page.getByRole("button", { name: "展开仅供份额研究" });
		if (await studyBtn.isVisible()) {
			await studyBtn.click();
		}
		const submit = page.getByTestId("pool-submit");
		await expect(submit).toContainText("任9");
		// 票 14：AI 证据总结转正为证据卡区块（卡片/加载/降级三态其一，不空缺）
		await expect(page.getByTestId("pool-evidence")).toBeVisible({ timeout: 20_000 });
	}
});

// 票 wb-05：进球玩法页数据路径（推荐流/组合卡）或空态/降级都算通过
// （常驻后端为旧版本无 /markets/goals 时按后端不可用降级——契约先行的双路径）
test("goals market page renders the feed and combo or degrades honestly", async ({ page }) => {
	await page.goto("/markets/goals");

	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	// 口径行常显（矩阵推导 + 模型×竞彩价 + 单关为主）
	await expect(page.getByTestId("goals-caliber")).toContainText("比分矩阵推导");
	// 推荐流卡片 / 页面级空态（无数据/后端不可用/旧后端无该端点）先到其一
	await expect(
		page
			.getByTestId(/^goals-card-\d+$/)
			.first()
			.or(page.getByTestId("empty-state")),
	).toBeVisible({
		timeout: 20_000,
	});
	// 组合区在数据路径常驻：推荐腿 / 诚实占位（无正 EV/无模型/计算中）三选一；
	// 降级路径（empty-state 已命中）不再要求组合区
	await expect(
		page
			.getByTestId(/^goals-combo-pick-\d+$/)
			.first()
			.or(page.getByTestId("goals-combo-empty"))
			.or(page.getByTestId("goals-combo-pending"))
			.or(page.getByTestId("empty-state")),
	).toBeVisible({ timeout: 20_000 });
});

test("validation page degrades gracefully without backend", async ({ page }) => {
	// 票 03 根因钉死：原"双路径"版在常驻后端机上确定性挂——实测
	// /api/v1/validation/progress 是无界重报表（真语料 201s），20s 内既非
	// verdict 也非 error。钉死降级路径：路由级断 /api/**，重试快速走完进
	// error 态；verdict 路径由 validation-page 组件测试（msw fixture）覆盖。
	// 注：只断 /api/v1/**——宽glob **/api/** 会误杀 vite 模块 /src/api/*.ts 白屏
	await page.route("**/api/v1/**", (route) => route.abort());
	await page.goto("/validation");
	await expect(page.getByRole("heading", { name: "GoalX · 验证" })).toBeVisible();
	// react-query 默认重试 3 次(指数退避)后才进入 error 态——放宽超时等重试走完
	await expect(page.getByTestId("validation-error")).toBeVisible({ timeout: 20_000 });
	await expect(page.getByTestId("metric-回测 skill").or(page.getByTestId("validation-error")).first()).toBeVisible();
});

// 票 20：资金页重设计——口径行常显，余额大数字（含未入金引导）/降级双路径都算通过
test("bankroll page shows the caliber line and renders balance or degrades honestly", async ({ page }) => {
	await page.goto("/bankroll");
	await expect(page.getByRole("heading", { name: "GoalX · 资金" })).toBeVisible();
	await expect(page.getByTestId("bankroll-caliber")).toContainText("只受真金");
	// 常驻后端：余额大数字（未入金也在）或降级提示；后端不可达：error 态
	await expect(page.getByTestId("bankroll-balance").or(page.getByTestId("bankroll-error")).first()).toBeVisible({
		timeout: 20_000,
	});
	await expectNoSeriousAxeViolations(page);
});

test("theme toggle switches to dark and persists across reload", async ({ page }) => {
	await page.goto("/");
	// Playwright 默认 colorScheme=light 且无持久化 → 初始浅色
	await expect(page.locator("html")).not.toHaveClass(/dark/);

	await page.getByRole("button", { name: "切换到暗色主题" }).click();
	await expect(page.locator("html")).toHaveClass(/dark/);
	await expect(page.getByRole("button", { name: "切换到浅色主题" })).toBeVisible();

	// 重载保留暗色（localStorage 持久化 + main.tsx 首帧前应用）
	await page.reload();
	await expect(page.locator("html")).toHaveClass(/dark/);
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await expectNoSeriousAxeViolations(page);
});

// auto-paper 票 04 验收：样本不足横幅渲染（<200 注不判盈亏）——route mock
// 自包含（运行栈未换版前真后端无此端点，e2e 不依赖部署版本）
test("paper account renders strategy split and insufficient-sample banner", async ({ page }) => {
	await page.route("**/api/v1/paper-account", (route) =>
		route.fulfill({
			contentType: "application/json",
			body: JSON.stringify({
				initial_bankroll: 1000,
				strategies: [
					{
						strategy: "auto-v1",
						bets_n: 2,
						settled_n: 2,
						open_n: 0,
						stake_settled: 4,
						profit_settled: 0,
						realized_roi: 0,
						mean_decision_ev: 0.05,
						ev_realization_gap: -0.05,
						curve: [{ date: "2026-11-09", value: 1002 }],
						max_drawdown: 2,
					},
					{
						strategy: "manual",
						bets_n: 2,
						settled_n: 1,
						open_n: 1,
						stake_settled: 10,
						profit_settled: 14990,
						realized_roi: 1499,
						mean_decision_ev: null,
						ev_realization_gap: null,
						curve: [],
						max_drawdown: 0,
					},
				],
				total_bets_n: 4,
				total_profit_settled: 14990,
				bankroll_now: 15990,
				sample_sufficient: false,
				floating_stake_fixed: 5,
				floating_stake_pool: 4,
				per_market: [{ market: "ttg", bets_n: 3, profit: 14992 }],
				tax_total: 3000,
				profit_after_tax: 11992,
			}),
		}),
	);
	await page.goto("/paper-account");
	await expect(page.getByTestId("paper-account-insufficient")).toContainText("样本不足");
	await expect(page.getByTestId("paper-account-auto-v1")).toContainText("auto-v1");
	await expect(page.getByTestId("paper-account-manual")).toContainText("人工纸面");
});

// 票 13 验收基调：逐页跑 axe，零严重违例（Workstation v3 4+1 双主题基线）
for (const route of ALL_ROUTES) {
	test(`axe baseline: ${route.path} has no serious violations`, async ({ page }) => {
		await page.goto(route.path);
		await expect(page.getByRole("heading", { name: route.heading })).toBeVisible();
		await expectNoSeriousAxeViolations(page);
	});
}

test("dark-theme axe baseline across 4+1 workspaces", async ({ page }) => {
	await page.addInitScript(() => localStorage.setItem("goalx-theme", "dark"));
	for (const path of ["/desk", "/fixtures/1", "/portfolio", "/lab", "/ops", "/glossary"]) {
		await page.goto(path);
		await expect(page.locator("html")).toHaveClass(/dark/);
		await expectNoSeriousAxeViolations(page);
	}
});

// 票 15：AG-UI 追问流式 e2e——route mock 完整 SSE 事件序列
// （RUN_STARTED → TEXT_MESSAGE_* → RUN_FINISHED），断言流式回答渲染与引用徽章
test("ask analyst streams AG-UI events end to end", async ({ page }) => {
	// 后端三端点全 mock：研究视图 + 证据链 + 追问 SSE
	const now = new Date().toISOString();
	await page.route("**/api/v1/fixtures/1/research", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				fixture_id: 1,
				match_code: "周六001",
				business_date: "2026-09-20",
				competition: "英超",
				tier: "tier1",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: now,
				is_single: true,
				joined: false,
				jc_odds: { h: 1.9, d: 3.5, a: 3.8 },
				jc_updated_at: now,
				books: [],
				had_quote: null,
			}),
		}),
	);
	await page.route("**/api/v1/fixtures/1/evidence", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				fixture_id: 1,
				generated_at: now,
				caliber: "证据链 = 已存证工件渲染。",
				tracks: { ml: null, llm: null, fused: null },
				divergence: { js: null, routed: false },
				intels: [
					{
						kind: "formation",
						text: "主队主力中卫伤缺",
						source: "okooo formation",
						collected_at: "2026-09-19T09:00:00Z",
					},
				],
				reviews: [],
			}),
		}),
	);
	await page.route("**/api/v1/fixtures/1/ask", async (route) =>
		route.fulfill({
			status: 200,
			contentType: "text/event-stream",
			// SSE 事件以空行（\n\n）分界
			body: [
				'data: {"type":"RUN_STARTED","threadId":"fixture-1","runId":"e2e"}\n\n',
				'data: {"type":"TEXT_MESSAGE_START","messageId":"a1","role":"assistant"}\n\n',
				'data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"a1","delta":"依据伤停情报，"}\n\n',
				'data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"a1","delta":"主力中卫缺阵削弱防线。"}\n\n',
				'data: {"type":"TEXT_MESSAGE_CONTENT","messageId":"a1","delta":"证据弱点：情报仅一条。"}\n\n',
				'data: {"type":"TEXT_MESSAGE_END","messageId":"a1"}\n\n',
				'data: {"type":"RUN_FINISHED","threadId":"fixture-1","runId":"e2e"}\n\n',
			].join(""),
		}),
	);

	await page.goto("/fixtures/1?tab=evidence");
	const chain = page.getByTestId("research-chain");
	await expect(chain).toBeVisible({ timeout: 20_000 });
	await chain.getByTestId("chain-ask-toggle").click();
	await chain.getByTestId("ask-input").fill("这场防守端怎么看？");
	await chain.getByTestId("ask-submit").click();

	const answer = chain.getByTestId("ask-msg-assistant");
	await expect(answer).toContainText("主力中卫缺阵削弱防线", { timeout: 20_000 });
	await expect(answer).toContainText("证据弱点：情报仅一条");
	await expect(chain.getByTestId("ask-citations")).toContainText("okooo formation");
});

test("Rule U4: unified slip dock tax-cliff snap and mobile ShopExecutionSheet", async ({ page }) => {
	await page.addInitScript(
		({ had, hhad }) => {
			window.localStorage.setItem(
				"goalx:basket",
				JSON.stringify({
					hadLegs: [
						{
							fixture_id: 101,
							match_code: "周三001",
							home_team: "阿森纳",
							away_team: "拜仁",
							kickoff_utc: "2026-12-26T20:00:00Z",
							selection: "h",
							odds: 1.66,
							single_eligible: true,
							request_id: "e2e-had-101",
							valuation: had,
						},
					],
					goalsLegs: [],
					hhadLegs: [
						{
							fixture_id: 104,
							match_code: "周三004",
							home_team: "巴萨",
							away_team: "皇马",
							kickoff_utc: "2026-12-26T22:00:00Z",
							market: "hhad",
							selection: "h",
							goal_line: -1,
							label: "让球胜",
							odds: 2.42,
							single_eligible: true,
							valuation: hhad,
							request_id: "e2e-hhad-104",
						},
					],
					slipForm: "parlay",
					stake: "2600",
					strategyVersion: "",
					mode: "paper",
				}),
			);
		},
		{ had: mockSelection(101, "had", "h", 1.66), hhad: mockSelection(104, "hhad", "h", 2.42, -1) },
	);
	const taxCliff = (isDead: boolean) => ({
		joint_odds: 4.0172,
		base_ticket_prize: 8.03,
		gross_prize: isDead ? 10439 : 9989.32,
		same_group_existing_prize: 0,
		combined_gross_prize: isDead ? 10439 : 9989.32,
		tax_free_threshold: 10000,
		dead_zone_upper_prize: 12500,
		tax_free_stake_cap: 2488,
		zone: isDead ? "dead_zone" : "tax_free",
		estimated_tax: isDead ? 2087.8 : 0,
		combined_net_payout: isDead ? 8351.2 : 9989.32,
		net_payout_after_tax: isDead ? 8351.2 : 9989.32,
		pre_tax_ev: 0.084,
		after_tax_ev: isDead ? -0.132 : 0.084,
		blocked_by_default: isDead,
		allow_cross_cliff_override: false,
		walk_away_odds_floor: isDead ? 4.63 : 3.71,
		warning_message: isDead ? "触发 20% 全额偶然所得税，建议吸附免税上限 ¥2,488。" : null,
		cap_notes: [],
	});
	// The shop sheet prices printed odds independently of the slip's versioned decision.
	await page.route("**/api/v1/tax-cliff/evaluate", async (route) => {
		expect(route.request().postDataJSON()).toMatchObject({
			stake: 2488,
			leg_odds: [2.42, 1.66],
			conservative_prob: 0.27,
			same_group_existing_prize: 0,
		});
		return route.fulfill({ json: taxCliff(false) });
	});
	await page.route("**/api/v1/bets/ticket-valuation", async (route) => {
		const body = route.request().postDataJSON() as { stake: number; legs: { valuation_id: string }[] };
		const isDead = body.stake > 2488;
		return route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				valuation_ids: body.legs.map((leg) => leg.valuation_id),
				p_lower: 0.27,
				after_tax_lower: isDead ? -0.132 : 0.084,
				reasons: isDead ? ["tax_exposure_blocked"] : [],
				cliff: taxCliff(isDead),
			}),
		});
	});
	await page.goto("/desk");
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "dead_zone");
	await expect(page.getByTestId("unified-slip-submit")).toBeDisabled();
	await page.getByTestId("tax-cliff-snap-cap").click();
	await expect(page.getByTestId("tax-cliff-meter")).toHaveAttribute("data-zone", "tax_free");
	await expect(page.getByTestId("unified-slip-submit")).toBeEnabled();

	// Mobile 390x844 ShopExecutionSheet check on /portfolio?tab=lifecycle
	await page.setViewportSize({ width: 390, height: 844 });
	await page.route("**/api/v1/bets/tax-group-exposure", async (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({ open_tax_group_exposure: {}, groups: [], open_bets: [] }),
		}),
	);
	await page.route(/\/api\/v1\/bets(\?.*)?$/, async (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify([
				{
					id: 901,
					slip_id: null,
					mode: "live",
					market_kind: "fixed",
					purchased: false,
					decision_stage: "draft",
					stake: 2488,
					actual_stake: null,
					strategy_version: "w2-11",
					placed_at: null,
					locked_at: null,
					created_at: "2026-12-25T12:00:00Z",
					status: "open",
					payout: null,
					profit: null,
					settled_at: null,
					legs: [
						{ fixture_id: 101, market_code: "hhad", selection_code: "h", locked_odds: 2.42, goal_line: -1 },
						{ fixture_id: 104, market_code: "had", selection_code: "h", locked_odds: 1.66 },
					],
					review: null,
					ev_snapshot: { prob_model: 0.27, prob_consensus: 0.27, ev_model: 0.0846, ev_consensus: 0.0846 },
					price_source: null,
					edge_source: null,
					clv: null,
					client_request_id: null,
					execution_receipt: null,
				},
			]),
		}),
	);
	await page.goto("/portfolio?tab=lifecycle");
	await expect(page.getByTestId("open-shop-sheet-901")).toHaveCount(0);
	await page.getByTestId("ledger-switch-live").click();
	await page.getByTestId("open-shop-sheet-901").click();
	await expect(page.getByTestId("shop-execution-sheet")).toBeVisible();
	await expect(page.getByTestId("walk-away-floor-value")).toContainText("3.71");
	await expectNoSeriousAxeViolations(page);
});

const FOUR_QUADRANTS = [
	{ name: "desktop-light", width: 1440, height: 900, theme: "light" },
	{ name: "desktop-dark", width: 1440, height: 900, theme: "dark" },
	{ name: "mobile-light", width: 390, height: 844, theme: "light" },
	{ name: "mobile-dark", width: 390, height: 844, theme: "dark" },
] as const;

for (const q of FOUR_QUADRANTS) {
	test(`Rule U5 / UX-4 (${q.name}): portfolio, lab, pool, and polymarket E2E & axe`, async ({ page }) => {
		await page.setViewportSize({ width: q.width, height: q.height });
		await page.addInitScript((theme) => {
			localStorage.setItem("goalx-theme", theme);
		}, q.theme);

		await page.route("**/api/v1/paper-account", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					initial_bankroll: 1000,
					bankroll_now: 12988.8,
					total_profit_settled: 14990,
					profit_after_tax: 11988.8,
					tax_total: 3001.2,
					floating_stake_fixed: 0,
					floating_stake_pool: 0,
					independent_exposures_n: 3,
					sample_sufficient: false,
					strategies: [
						{
							strategy: "auto-v1",
							bets_n: 2,
							settled_n: 2,
							open_n: 0,
							stake_settled: 200,
							profit_settled: 0,
							realized_roi: 0,
							realized_roi_per_match: 0,
							mean_decision_ev: 0.05,
							ev_realization_gap: -0.05,
							max_drawdown: 2,
							curve: [
								{ date: "2026-12-01", value: 1002 },
								{ date: "2026-12-02", value: 1000 },
							],
						},
						{
							strategy: "manual",
							bets_n: 1,
							settled_n: 1,
							open_n: 0,
							stake_settled: 10,
							profit_settled: 14990,
							realized_roi: 1499,
							realized_roi_per_match: 1499,
							mean_decision_ev: null,
							ev_realization_gap: null,
							max_drawdown: 0,
							curve: [{ date: "2026-12-01", value: 15990 }],
						},
					],
					per_market: [{ market: "had", bets_n: 3, profit: 14990 }],
				}),
			}),
		);
		await page.route("**/api/v1/bankroll", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					balance: 50000,
					deposited_total: 50000,
					withdrawn_total: 0,
					net_settled_profit: 0,
					events: [],
				}),
			}),
		);
		await page.route("**/api/v1/validation/progress", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					yield_curve_mode: "paper",
					yield_curve: [],
					conditions: [
						{ key: "clv", label: "CLV beat", current: "0%", target: "≥60%", achieved: false },
						{ key: "forward_skill", label: "前瞻 skill", current: "0", target: "≥0", achieved: false },
						{ key: "review", label: "复核零系统错", current: "0", target: "0", achieved: false },
					],
					paper: { bets: 3, unique_bets: 3, legs: 3, fixtures: 3, staked: 210, profit: 14990 },
					live: { bets: 0, unique_bets: 0, legs: 0, fixtures: 0, staked: 0, profit: 0 },
					unpurchased_open: 0,
					latest_run: null,
					clv: {
						singles: {
							paper: { n_bets: 3, beat_rate: 0.5, avg_clv: 0.01 },
							live: { n_bets: 0, beat_rate: null, avg_clv: null },
						},
						parlay2: {
							paper: { n_bets: 0, beat_rate: null, avg_clv: null },
							live: { n_bets: 0, beat_rate: null, avg_clv: null },
						},
						independence_assumed: true,
						close_basis_note: "pinnacle 主锚",
						by_close_basis: {},
						denominator: {
							settled_bets: 3,
							legs: 3,
							no_close_bets: 0,
							unsupported_bets: 0,
							raw_bets: 3,
							reconciled_bets: 3,
							unique_bets: 3,
							deduped_duplicates: 0,
							fixtures: 3,
						},
						by_minutes_bucket_single: {},
						regression: { n: 3, slope: 0, r_squared: 0, note: "singles only" },
					},
					forward: {
						rule: "latest_forecast_before_kickoff_v1",
						track: "ml",
						coverage: { settled_fixtures: 3, no_forecast: 0, post_kickoff_only: 0, no_market_baseline: 0, scored: 3 },
						groups: {},
					},
				}),
			}),
		);
		await page.route("**/api/v1/costs/summary", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({ since: null, total_cny: 0, credits_used: 0, items: [] }),
			}),
		);
		await page.route("**/api/v1/backtest/runs", (route) =>
			route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
		);
		await page.route("**/api/v1/accuracy/report", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({
					reading_rule: "n>=1800 且 |差|>2SE 才可定论",
					months: [
						{
							coverage: {
								month: "2026-12",
								covered: 120,
								total: 140,
								not_fd_league: 10,
								no_model: 5,
								no_mapping: 5,
								unknown: 0,
							},
							rows: [
								{
									month: "2026-12",
									market: "had",
									competition: null,
									n: 120,
									skipped: 0,
									model_metric: 0.201,
									model_logloss: 0.98,
									jc_baseline: 0.21,
									eu_baseline: 0.205,
									diff_jc: -0.009,
									diff_jc_se: 0.004,
									diff_eu: -0.004,
									diff_eu_se: 0.003,
									verdict_ready: false,
									cum_n_baseline: 120,
									calibration: [
										{ bin_index: 1, hit_rate: 0.3, mean_conf: 0.32, count: 40 },
										{ bin_index: 2, hit_rate: 0.62, mean_conf: 0.6, count: 80 },
									],
								},
							],
						},
					],
				}),
			}),
		);
		await page.route("**/api/v1/polymarket/shadow", (route) =>
			route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
		);
		await page.route("**/api/v1/pool/periods*", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify(
					route.request().url().includes("/periods/")
						? {
								period_no: "26999",
								pool_period_id: 1,
								sales_deadline: "2026-12-26T12:00:00Z",
								matches: [],
								state: null,
								shares_captured_at: null,
								caliber: "彩池口径",
								pool_regime: "dormant",
								effective_return_ratio: null,
								bonus_yuan: null,
								share_snapshot_count: 0,
								share_drift: {},
							}
						: [
								{
									period_no: "26999",
									sales_deadline: "2026-12-26T12:00:00Z",
									match_count: 14,
									first_kickoff: "2026-12-26T14:00:00Z",
									last_kickoff: "2026-12-27T02:00:00Z",
									shares_captured_at: null,
									state: null,
									status: "on_sale",
									pool_regime: "dormant",
									effective_return_ratio: null,
									bonus_yuan: null,
								},
							],
				),
			}),
		);
		await page.route("**/api/v1/pool-sync/status", (route) =>
			route.fulfill({
				status: 200,
				contentType: "application/json",
				body: JSON.stringify({ last_run: null, period_count: 1 }),
			}),
		);

		const checkNoOverflow = async (label: string) => {
			if (q.width <= 390) {
				const overflow = await page.evaluate(
					() => document.documentElement.scrollWidth - document.documentElement.clientWidth,
				);
				expect(overflow, `${q.name} ${label} horizontal overflow`).toBeLessThanOrEqual(2);
			}
		};

		await page.goto("/portfolio?tab=attribution");
		if (q.theme === "dark") {
			await expect(page.locator("html")).toHaveClass(/dark/);
		}
		await expect(page.getByTestId("portfolio-ledger-switcher")).toBeVisible();
		await expect(page.getByTestId("portfolio-attribution-charts")).toBeVisible();
		await expect(page.getByTestId("portfolio-attribution-waterfall")).toBeVisible();
		await checkNoOverflow("portfolio");
		await expectNoSeriousAxeViolations(page);

		// Switching to live ledger from attribution must navigate to live Bankroll tab
		await page.getByTestId("ledger-switch-live").click();
		await expect(page).toHaveURL(/tab=ledger/);

		await page.goto("/lab?tab=lifecycle");
		await expect(page.getByTestId("strategy-state-machine")).toBeVisible();
		await expect(page.getByTestId("strategy-promote-btn")).toBeDisabled();
		await expect(page.getByTestId("lab-polymarket-summary")).toBeVisible();
		await checkNoOverflow("lab-lifecycle");
		await expectNoSeriousAxeViolations(page);

		await page.goto("/lab?tab=calibration");
		await expect(page.getByTestId("lab-calibration-charts")).toBeVisible();
		await checkNoOverflow("lab-calibration");
		await expectNoSeriousAxeViolations(page);

		await page.goto("/desk?view=pool");
		await expect(page.getByTestId("pool-dormant-shield")).toBeVisible();
		await checkNoOverflow("desk-pool");
		await expectNoSeriousAxeViolations(page);

		await page.goto("/desk?view=polymarket");
		await expect(page.getByTestId("venue-chip-polymarket")).toHaveAttribute("aria-pressed", "true");
		await checkNoOverflow("desk-polymarket");
		await expectNoSeriousAxeViolations(page);

		// MD-10 / Ex-7: PIT replay banner & hard exit across 4 quadrants
		await page.goto("/desk?view=tape&asOf=2026-12-27T08:00:00Z");
		await expect(page.getByTestId("pit-replay-banner")).toBeVisible();
		await checkNoOverflow("desk-pit");
		await expectNoSeriousAxeViolations(page);
		await page.getByTestId("pit-replay-exit").click();
		await expect(page.getByTestId("pit-replay-banner")).toBeHidden();
	});
}

test("production dist mounts ECharts canvases across all 6 chart tabs with zero errors", async ({ page }) => {
	const now = Date.now();
	const nowIso = new Date(now).toISOString();
	const d1 = new Date(now - 2 * 86_400_000).toISOString();
	const d2 = new Date(now - 86_400_000).toISOString();

	await page.route("**/api/v1/fixtures/1/research", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				fixture_id: 1,
				match_code: "周六001",
				business_date: "2026-12-30",
				competition: "英超",
				tier: "tier1",
				home_team: "阿森纳",
				away_team: "切尔西",
				kickoff_utc: new Date(now + 4 * 3600_000).toISOString(),
				is_single: true,
				joined: false,
				jc_odds: { h: 1.9, d: 3.5, a: 3.8 },
				jc_updated_at: nowIso,
				books: [],
				had_quote: null,
				timeline: [
					{ captured_at: d1, pinnacle_prob: 0.51, crown_prob: 0.5, jc_prob: 0.48 },
					{ captured_at: d2, pinnacle_prob: 0.54, crown_prob: 0.53, jc_prob: 0.5 },
				],
				timeline_anchors: [{ at: d2, label: "-75m 首发", kind: "lineup_75m" }],
			}),
		}),
	);
	await page.route("**/api/v1/bankroll", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				balance: 50200,
				deposited_total: 50000,
				withdrawn_total: 0,
				net_settled_profit: 200,
				trading_net_pnl: 200,
				trading_max_drawdown: 50,
				trading_current_drawdown: 0,
				events: [
					{
						id: 1,
						occurred_at: d1,
						kind: "deposit",
						amount_cny: 50000,
						balance_after: 50000,
						bet_id: null,
						note: "初始入金",
					},
					{
						id: 2,
						occurred_at: d2,
						kind: "bet_payout",
						amount_cny: 200,
						balance_after: 50200,
						bet_id: 11,
						note: "派奖",
					},
				],
				trading_curve: [
					{ date: "2026-12-28", value: 0, after_tax_value: 0 },
					{ date: "2026-12-29", value: 200, after_tax_value: 200 },
				],
				attribution: {
					theoretical_ev: 120,
					slippage_delta: -10,
					clv_delta: 30,
					tax_total: 0,
					realized_net_pnl: 200,
					settled_n: 2,
					receipts_n: 2,
					clv_bets_n: 2,
				},
			}),
		}),
	);
	await page.route("**/api/v1/costs/summary", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({ since: null, total_cny: 0, credits_used: 0, items: [] }),
		}),
	);
	await page.route("**/api/v1/bets/summary*", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				paper: {
					mode: "paper",
					bets_n: 2,
					open_n: 0,
					settled_n: 2,
					won_n: 1,
					decided_n: 2,
					total_pnl: 150,
					stake_settled: 200,
					roi_stake_weighted: 0.75,
					max_drawdown: 50,
					avg_clv: 0.015,
					clv_beat_rate: 1,
					clv_n: 2,
					sum_ev_consensus: 0.1,
					n_ev_consensus: 2,
					sum_ev_model: 0.12,
					n_ev_model: 2,
					days: [
						{
							date: "2026-12-28",
							settled_n: 1,
							won_n: 0,
							decided_n: 1,
							pnl: -50,
							sum_ev_consensus: 0.04,
							n_ev_consensus: 1,
							sum_ev_model: 0.05,
							n_ev_model: 1,
						},
						{
							date: "2026-12-29",
							settled_n: 1,
							won_n: 1,
							decided_n: 1,
							pnl: 200,
							sum_ev_consensus: 0.06,
							n_ev_consensus: 1,
							sum_ev_model: 0.07,
							n_ev_model: 1,
						},
					],
				},
				live: {
					mode: "live",
					bets_n: 0,
					open_n: 0,
					settled_n: 0,
					won_n: 0,
					decided_n: 0,
					total_pnl: 0,
					stake_settled: 0,
					roi_stake_weighted: null,
					max_drawdown: 0,
					avg_clv: null,
					clv_beat_rate: null,
					clv_n: 0,
					sum_ev_consensus: 0,
					n_ev_consensus: 0,
					sum_ev_model: 0,
					n_ev_model: 0,
					days: [],
				},
				competitions: ["英超"],
				markets: ["had"],
				strategy_versions: ["auto-v1"],
				has_unversioned_strategy: false,
			}),
		}),
	);
	await page.route("**/api/v1/bets/history*", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({ total: 0, limit: 50, offset: 0, items: [] }),
		}),
	);
	await page.route("**/api/v1/paper-account", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				initial_bankroll: 1000,
				bankroll_now: 1200,
				total_profit_settled: 200,
				profit_after_tax: 200,
				tax_total: 0,
				floating_stake_fixed: 0,
				floating_stake_pool: 0,
				independent_exposures_n: 2,
				sample_sufficient: false,
				strategies: [
					{
						strategy: "auto-v1",
						bets_n: 2,
						settled_n: 2,
						open_n: 0,
						stake_settled: 200,
						profit_settled: 200,
						realized_roi: 1,
						realized_roi_per_match: 1,
						mean_decision_ev: 0.05,
						ev_realization_gap: 0.95,
						max_drawdown: 50,
						curve: [
							{ date: "2026-12-28", value: 950 },
							{ date: "2026-12-29", value: 1200 },
						],
					},
				],
				per_market: [{ market: "had", bets_n: 2, profit: 200 }],
			}),
		}),
	);
	await page.route("**/api/v1/validation/progress", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				yield_curve_mode: "paper",
				yield_curve: [
					{ index: 1, cumulative_yield: -0.05, rolling_yield: -0.05 },
					{ index: 2, cumulative_yield: 0.08, rolling_yield: 0.08 },
				],
				conditions: [
					{ key: "clv_beat", label: "CLV beat", current: "50%", target: "≥60%", achieved: false },
					{ key: "market_skill", label: "前瞻 skill", current: "0", target: "≥0", achieved: false },
					{ key: "review_errors", label: "复核零系统错", current: "0", target: "0", achieved: false },
				],
				paper: { bets: 2, unique_bets: 2, legs: 2, fixtures: 2, staked: 200, profit: 150 },
				live: { bets: 0, unique_bets: 0, legs: 0, fixtures: 0, staked: 0, profit: 0 },
				unpurchased_open: 0,
				latest_run: null,
				clv: {
					singles: {
						paper: { n_bets: 2, beat_rate: 0.5, avg_clv: 0.01 },
						live: { n_bets: 0, beat_rate: null, avg_clv: null },
					},
					parlay2: {
						paper: { n_bets: 0, beat_rate: null, avg_clv: null },
						live: { n_bets: 0, beat_rate: null, avg_clv: null },
					},
					independence_assumed: true,
					close_basis_note: "pinnacle 主锚",
					by_close_basis: {},
					denominator: {
						settled_bets: 2,
						legs: 2,
						no_close_bets: 0,
						unsupported_bets: 0,
						raw_bets: 2,
						reconciled_bets: 2,
						unique_bets: 2,
						deduped_duplicates: 0,
						fixtures: 2,
					},
					by_minutes_bucket_single: {},
					regression: { n: 2, slope: null, r_squared: null, note: "singles only" },
				},
				forward: {
					rule: "latest_forecast_before_kickoff_v1",
					track: "ml",
					coverage: { settled_fixtures: 2, no_forecast: 0, post_kickoff_only: 0, no_market_baseline: 0, scored: 2 },
					groups: {},
				},
			}),
		}),
	);
	await page.route("**/api/v1/backtest/runs", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
	);
	await page.route("**/api/v1/polymarket/shadow", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
	);
	await page.route("**/api/v1/accuracy/report", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				reading_rule: "n>=1800 且 |差|>2SE 才可定论",
				months: [
					{
						coverage: {
							month: "2026-12",
							covered: 120,
							total: 140,
							not_fd_league: 10,
							no_model: 5,
							no_mapping: 5,
							unknown: 0,
						},
						rows: [
							{
								month: "2026-12",
								market: "had",
								competition: null,
								n: 120,
								skipped: 0,
								model_metric: 0.201,
								model_logloss: 0.98,
								jc_baseline: 0.21,
								eu_baseline: 0.205,
								diff_jc: -0.009,
								diff_jc_se: 0.004,
								diff_eu: -0.004,
								diff_eu_se: 0.003,
								verdict_ready: false,
								cum_n_baseline: 120,
								calibration: [
									{ bin_index: 1, hit_rate: 0.3, mean_conf: 0.32, count: 40 },
									{ bin_index: 2, hit_rate: 0.62, mean_conf: 0.6, count: 80 },
								],
							},
						],
					},
				],
			}),
		}),
	);

	// 4+1 canonical route check (nav + heading) before walking all 6 chart tabs
	for (const canonical of ["/desk", "/fixtures/1", "/portfolio", "/lab", "/ops"]) {
		await page.goto(canonical);
		await expect(page.getByRole("navigation", { name: "主导航" })).toBeVisible();
		await expect(page.getByTestId("shell-error-boundary")).toHaveCount(0);
	}

	const chartTabs: ReadonlyArray<{ path: string; testIds: readonly string[] }> = [
		{ path: "/fixtures/1?tab=odds", testIds: ["multi-market-timeline-chart"] },
		{
			path: "/portfolio?tab=ledger",
			testIds: ["balance-curve", "portfolio-attribution-waterfall", "portfolio-equity-curve"],
		},
		{ path: "/portfolio?tab=history", testIds: ["history-chart"] },
		{ path: "/portfolio?tab=attribution", testIds: ["portfolio-attribution-waterfall", "portfolio-equity-curve"] },
		{ path: "/lab?tab=lifecycle", testIds: ["yield-curve"] },
		{ path: "/lab?tab=calibration", testIds: ["lab-reliability-chart", "lab-forest-chart"] },
	];

	for (const tab of chartTabs) {
		await page.goto(tab.path);
		await expect(page.getByTestId("shell-error-boundary"), `${tab.path} shell boundary`).toHaveCount(0);
		await expect(page.getByTestId("chart-error-boundary"), `${tab.path} chart boundary`).toHaveCount(0);
		for (const testId of tab.testIds) {
			const container = page.getByTestId(testId);
			await expect(container, `${tab.path} -> ${testId}`).toBeVisible({ timeout: 15_000 });
			const canvas = container.locator("canvas").first();
			await expect(canvas, `${tab.path} -> ${testId} canvas`).toBeVisible({ timeout: 15_000 });
			const box = await canvas.boundingBox();
			expect(box, `${tab.path} -> ${testId} canvas bbox`).not.toBeNull();
			expect(box?.width ?? 0, `${tab.path} -> ${testId} canvas width`).toBeGreaterThan(0);
			expect(box?.height ?? 0, `${tab.path} -> ${testId} canvas height`).toBeGreaterThan(0);
		}
	}
});
