/**
 * 纸面用户闭环 e2e（票 36 验收）：隔离真实 API/DB 的完整业务流程。
 *
 * 浏览器操作 → API 状态 → SQLite 落库三方断言一致；纸面流程全程真实
 * 资金变化为 0；服务器在提交时重新校验停售/过期（不止禁用按钮）。
 */
import { execSync } from "node:child_process";
import path from "node:path";
import { expect, test } from "@playwright/test";

const repoRoot = path.resolve(import.meta.dirname, "../..");

const DB_ENV = {
	...process.env,
	GOALX_STORAGE_MODE: "legacy",
	GOALX_DB_PATH: path.join(import.meta.dirname, "../test-results/loop-e2e.db"),
	GOALX_RESEARCH_DB_PATH: path.join(import.meta.dirname, "../test-results/loop-e2e-research.db"),
	GOALX_CORPUS_ROOT: path.join(import.meta.dirname, "../test-results/loop-e2e-corpus"),
};

/** 在隔离库上执行只读 SQL，返回 JSON 行。 */
function dbRows(sql: string): Array<Record<string, unknown>> {
	const script = `import json,sqlite3;conn=sqlite3.connect("${DB_ENV["GOALX_DB_PATH"]}");conn.row_factory=sqlite3.Row;print(json.dumps([dict(r) for r in conn.execute(${JSON.stringify(sql)})]))`;
	const out = execSync(`uv run --no-sync python -c ${JSON.stringify(script)}`, {
		cwd: repoRoot,
		env: DB_ENV,
		encoding: "utf8",
	});
	return JSON.parse(out) as Array<Record<string, unknown>>;
}

test.describe.configure({ mode: "serial" });

/** e2e 价变注入（报告审计票 06）：追加更新的 sporttery 快照行——服务器
 * 当前价随之后移（append-only，不改写既有行）。 */
function insertJcSnapshot(fixtureId: number, selection: string, odds: number) {
	const script =
		"import json;from goalx_backend.db import connect,utc_now_iso;" +
		"from goalx_backend.models import SnapshotInput;from goalx_backend.data import fixtures as fx;" +
		`conn=connect("${DB_ENV["GOALX_DB_PATH"]}");` +
		`fx.insert_odds_snapshot(conn,SnapshotInput(fixture_id=${fixtureId},market_code="had",` +
		`selection_code="${selection}",source="sporttery",odds=${odds},` +
		"captured_at=utc_now_iso(),observed_at=utc_now_iso(),source_updated_at=utc_now_iso()));" +
		'conn.commit();conn.close();print(json.dumps({"ok":1}))';
	execSync(`uv run --no-sync python -c ${JSON.stringify(script)}`, {
		cwd: repoRoot,
		env: DB_ENV,
		encoding: "utf8",
	});
}

test("空库状态诚实显示，无需手查 Fixture ID", async ({ page }) => {
	await page.goto("/fixtures");
	// 票 13：统一空状态组件——空库是无数据态（非后端不可用）
	await expect(page.getByTestId("empty-state")).toHaveAttribute("data-variant", "no-data");

	await page.goto("/bets");
	await expect(page.getByText("无未锁定建议。")).toBeVisible();
	await expect(page.getByText("无已锁定注——建议锁定后在这里等待开奖。")).toBeVisible();

	await page.goto("/bankroll");
	await expect(page.getByTestId("bankroll-balance")).toHaveText("尚未入金");
	await expect(page.getByTestId("cost-missing")).toBeVisible();
});

test("seed-demo 灌入隔离演示数据（动态时间，不写主库）", async () => {
	execSync("uv run --no-sync python -m goalx_backend.cli seed-demo", {
		cwd: repoRoot,
		env: DB_ENV,
		encoding: "utf8",
		stdio: "pipe",
	});
	const fixtures = dbRows("SELECT COUNT(*) AS n FROM match_codes WHERE kind='jingcai'");
	expect(Number(fixtures[0]?.["n"])).toBe(3);
});

test("场次页展示资格判定与拒绝原因", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await expect(page.getByTestId("fixtures-row")).toHaveCount(3);
	const validVerdict = page.getByTestId("had-quote-valid").first();
	await expect(validVerdict).toHaveText(/可投/);
	await expect(validVerdict).toHaveText(/单固/);
	await expect(page.getByTestId("had-quote-rejected")).toHaveText(/已停售/);
});

test("作战台盘面扫描（MD-06）：正交过滤带 + 场域透镜切换 + 停售场禁用", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
	await expect(page.getByTestId("desk-filter-ribbon")).toBeVisible();
	await expect(page.getByTestId("tape-lens-sporttery")).toBeVisible();
	await expect(page.getByTestId("pick-3-h")).toBeDisabled();

	await page.getByTestId("pick-2-a").click();
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");
	await expect(page.getByTestId("unified-slip-submit")).toBeDisabled();
});

test("场次行点进研究页：五联面板逐书赔率与共识可见，可返回", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("fixtures-link-1").click();

	await expect(page.getByRole("heading", { name: "GoalX · 单场深研" })).toBeVisible();
	await expect(page.getByTestId("research-consensus")).toContainText("家三向均价");
	await expect(page.getByTestId("research-model-missing")).toContainText("暂无模型预测");
	await expect(page.getByTestId("had-quote-valid").first()).toContainText("可投");
	await expect(
		page.getByRole("navigation", { name: "主导航" }).getByRole("link", { name: "单场深研" }),
	).toHaveAttribute("aria-current", "page");

	await page.getByTestId("research-tab-odds").click();
	await expect(page.getByTestId("research-book-row")).toHaveCount(3);

	await page.getByTestId("back-to-desk").click();
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();
});

test("had 单固纸面闭环：建议→锁定→(资金变化 0)", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("pick-1-h").click();
	await page.getByTestId("dock-tab-slip").click();
	await page.getByTestId("unified-slip-stake").fill("100");
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("已建建议");
	await expect(page.getByTestId("unified-slip-open-shop-sheet")).toBeVisible();
	await expect(page.getByTestId("unified-slip-copy-command")).toBeVisible();

	await page.goto("/bets");
	// 票 16 三段分组：未锁定建议组头计数（组头 = 标题 + 计数徽章，textContent 空格分隔）
	await expect(page.getByTestId("section-suggestions")).toContainText("未锁定建议 1");
	await page.getByTestId("lock-1").click();
	await expect(page.getByTestId("bets-message")).toContainText("已锁定纸面票");

	// 重复提交被服务器拒绝（可操作的错误提示，可重试其他操作）
	const again = await page.request.post("/api/v1/bet-slips", { data: { bet_ids: [1] } });
	expect(again.status()).toBe(400);
	expect(await again.text()).toContain("不能再次回录");

	await expect(page.getByTestId("section-locked")).toContainText("已锁定 1");
	// A priced single retains its official snapshot and enters formal paper statistics.
	const lockedBets = await page.request.get("/api/v1/bets");
	expect(lockedBets.ok()).toBe(true);
	expect(await lockedBets.json()).toContainEqual(
		expect.objectContaining({
			id: 1,
			price_source: "system_paper",
			legs: [expect.objectContaining({ snapshot_id: expect.any(Number) })],
		}),
	);

	// 真实资金变化 0：bankroll 无事件（浏览器 + API + DB 三方一致）
	await page.goto("/bankroll");
	await expect(page.getByTestId("bankroll-empty")).toBeVisible();
	const apiBank = await page.request.get("/api/v1/bankroll");
	expect((await apiBank.json())["events"]).toHaveLength(0);
	expect(dbRows("SELECT COUNT(*) AS n FROM bankroll_events")[0]?.["n"]).toBe(0);
});

test("2串1 共同可购买；无效腿由服务器拒绝（不止禁用按钮）", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("pick-1-h").click();
	await page.getByTestId("pick-2-a").click();
	await page.getByTestId("dock-tab-slip").click();
	await page.getByTestId("slip-form-parlay").click();
	await page.getByTestId("unified-slip-stake").fill("2");
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("已建建议");

	// 锁定 2串1（两腿同一 as_of 判定，共同可购买）
	await page.goto("/bets");
	await page.getByTestId("lock-2").click();
	await expect(page.getByTestId("bets-message")).toContainText("已锁定纸面票");

	// 停售场次：按钮禁用 + 行弱化（票 14 规则前置——无效组合到不了提交）
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await expect(page.getByTestId("pick-3-h")).toBeDisabled();
	await expect(page.getByTestId("fixtures-row").nth(2)).toHaveClass(/bg-muted\/50/);

	// 服务器侧：直接以 API 提交含停售腿的串关 → 400 + 原因（前端禁用不替代服务器判定）
	const today = await page.request.get("/api/v1/fixtures/today");
	const rows = (await today.json()) as Array<{
		fixture_id: number;
		match_code: string;
	}>;
	const stopped = rows.find((row) => row.match_code === "周六003");
	const ok = rows.find((row) => row.match_code === "周六001");
	expect(stopped && ok).toBeTruthy();
	const rejected = await page.request.post("/api/v1/bets", {
		data: {
			mode: "paper",
			stake: 2,
			legs: [
				{ fixture_id: ok?.fixture_id, market_code: "had", selection_code: "h", locked_odds: 6.5 },
				{ fixture_id: stopped?.fixture_id, market_code: "had", selection_code: "h", locked_odds: 2.0 },
			],
		},
	});
	expect(rejected.status()).toBe(400);
	expect(await rejected.text()).toContain("sale_stopped");
});

test("真实回录：实际条款结算、建议快照保留、账务按实际金额", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("pick-1-a").click();
	await page.getByTestId("dock-tab-slip").click();
	await page.getByTestId("global-mode-toggle").click();
	await page.getByTestId("unified-slip-stake").fill("10");
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("已建建议");

	await page.goto("/bets");
	// WC-05：统一实票回录面板（合并“回录实际条款”与“照单打票”，真金实盘强隔离视角）
	await page
		.locator('[data-testid="section-suggestions"] [data-testid="bet-row"]')
		.first()
		.getByRole("button", { name: "实票回录 / 打票" })
		.click();
	const sheet = page.getByTestId("shop-execution-sheet");
	await sheet.getByTestId("shop-printed-stake").fill("12");
	await sheet.getByTestId("shop-terminal-odds").fill("1.2");
	await sheet.getByTestId("shop-confirm-purchased").click();
	await expect(page.getByTestId("bets-message")).toContainText("已回录实票");

	// live 注金事件按实际金额 -12
	const bank = await (await page.request.get("/api/v1/bankroll")).json();
	expect(bank["balance"]).toBe(-12);
});

test("开奖→结算→复盘：胜负面目、盈亏与缺 closing 诚实展示", async ({ page }) => {
	await page.goto("/bets");
	await page.getByTestId("draw-fixture").selectOption({ label: "周六001 阿森纳 vs 切尔西" });
	await page.getByTestId("draw-home").fill("3");
	await page.getByTestId("draw-away").fill("1");
	await page.getByRole("button", { name: "导入" }).click();
	await expect(page.getByTestId("bets-message")).toContainText("已导入 1 条开奖结果");

	await page.getByTestId("draw-fixture").selectOption({ label: "周六002 利物浦 vs 曼城" });
	await page.getByTestId("draw-home").fill("0");
	await page.getByTestId("draw-away").fill("2");
	await page.getByRole("button", { name: "导入" }).click();
	await expect(page.getByTestId("bets-message")).toContainText("已导入 1 条开奖结果");

	await page.getByRole("button", { name: "结算批跑" }).click();
	await expect(page.getByTestId("bets-message")).toContainText("结算完成");

	// 复盘（WC-05 双账本强隔离：纸面账本与真金账本各自独立呈现）：
	await page.getByTestId("ledger-switch-paper").click();
	const settledSection = page.getByTestId("section-settled");
	await expect(settledSection.getByText("+550.00")).toBeVisible();
	await expect(settledSection.getByText("+26.60")).toBeVisible();
	await expect(settledSection.getByText("缺 closing").first()).toBeVisible();

	await page.getByTestId("ledger-switch-live").click();
	const liveSettledSection = page.getByTestId("section-settled");
	await expect(liveSettledSection.locator('[data-testid="bet-row"]').first()).toContainText("-12.00");
	await expect(liveSettledSection.getByText("live 单独分组")).toBeVisible();
	// live 建议快照保留：¥10@1.30 → 实际 ¥12@1.20
	await expect(liveSettledSection.getByText("¥10.00→¥12.00")).toBeVisible();
	await expect(liveSettledSection.getByText("1.30→1.20")).toBeVisible();

	const bank = await (await page.request.get("/api/v1/bankroll")).json();
	expect(bank["balance"]).toBe(-12); // live 腿未中: 只有实际注金流出
});

test("更正路径：预览影响→带原因导入→原子重算，纸面资金仍为 0 变化", async ({ page }) => {
	await page.goto("/bets");
	await page.getByTestId("draw-fixture").selectOption({ label: "周六001 阿森纳 vs 切尔西" });
	await expect(page.getByTestId("draw-correction-reason")).toBeVisible();
	await page.getByTestId("draw-home").fill("0");
	await page.getByTestId("draw-away").fill("1");
	await page.getByTestId("draw-correction-reason").fill("official corrected result");
	await page.getByTestId("draw-preview").click();
	const preview = page.getByTestId("draw-preview-result");
	await expect(preview).toBeVisible();
	await expect(preview).toContainText("更正");
	await expect(page.getByTestId("preview-affected-row").first()).toBeVisible();

	await page.getByRole("button", { name: "导入" }).click();
	await expect(page.getByTestId("bets-message")).toContainText("已导入 1 条开奖结果");

	// 原子重算：纸面单关/串关由胜转负，真金客胜腿经更正反败为胜（实际条款 12×1.2=14.4，冲正兑付后余额 +2.4）
	await page.getByTestId("ledger-switch-paper").click();
	const settledSection = page.getByTestId("section-settled");
	await expect(settledSection.getByText("+550.00")).toHaveCount(0);
	await expect(settledSection.getByText("负").first()).toBeVisible();

	await page.getByTestId("ledger-switch-live").click();
	const liveSettledAfter = page.getByTestId("section-settled");
	await expect(liveSettledAfter.locator('[data-testid="bet-row"]').first()).toContainText("+2.40");
	const bank = await (await page.request.get("/api/v1/bankroll")).json();
	expect(Number(bank["balance"])).toBeCloseTo(2.4, 2);

	// 幂等：同一更正重复导入不新增修订
	const before = dbRows("SELECT COUNT(*) AS n FROM draw_result_revisions")[0]?.["n"];
	await page.request.post("/api/v1/draw-results", {
		data: {
			source: "manual",
			results: [
				{
					fixture_id: 1,
					home_goals: 0,
					away_goals: 1,
					correction_reason: "official corrected result (replay)",
				},
			],
		},
	});
	const after = dbRows("SELECT COUNT(*) AS n FROM draw_result_revisions")[0]?.["n"];
	expect(after).toBe(before);
	expect(dbRows("SELECT COUNT(*) AS n FROM bankroll_events WHERE kind='bet_stake'")[0]?.["n"]).toBe(1);
});

test("进球玩法页（票 wb-05）：模型 EV 组合 → ttg 独立单关落地（paper 不动真金）", async ({ page }) => {
	await page.goto("/markets/goals");
	await expect(page.getByRole("heading", { name: "GoalX · 作战台 · 盘面扫描" })).toBeVisible();

	const combo = page.getByTestId("goals-combo");
	await expect(combo.getByTestId("goals-combo-pick-2")).toContainText("总进球 2");
	await expect(combo.getByTestId("goals-combo-notes")).toContainText("不组串");
	await expect(page.getByTestId("goals-model-note-1")).toContainText("无模型覆盖");
	await expect(page.getByTestId("goals-pick-3-ttg-2")).toBeDisabled();

	await combo.getByTestId("goals-combo-apply").click();
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("TTG");
	await expect(page.getByTestId("unified-slip-legs")).toContainText("利物浦 vs 曼城 · 2");
	await expect(page.getByTestId("unified-slip-stake")).toHaveValue("2");
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("已建建议");

	const goalsBets = dbRows(
		"SELECT COUNT(*) AS n FROM bets b JOIN bet_legs l ON l.bet_id = b.id WHERE l.market_code = 'ttg'",
	);
	expect(Number(goalsBets[0]?.["n"])).toBe(1);
});

test("任九预览门与历史回读（票 07）：改选后旧金额不可提交，建票回读组合口径", async ({ page }) => {
	await page.goto("/markets/pool");
	await expect(page.getByTestId("pool-period-select")).toHaveValue("26999");
	// Rule U2: 常规期 dormant 护盾默认隐藏提交主按钮，须显式展开仅供份额研究
	await expect(page.getByTestId("pool-dormant-shield")).toBeVisible();
	await expect(page.getByTestId("pool-submit")).toBeHidden();
	await page.getByTestId("pool-study-toggle").click();
	await page.getByTestId("pool-prefill-recommended").click();

	// 9 场签名预览完成 → 按确认金额（1 注 ¥2）可提交
	const submit = page.getByTestId("pool-submit");
	await expect(submit).toBeEnabled();
	await expect(submit).toContainText("1 注 × ¥2");

	// 加选第 10 场：新签名预览挂起（路由延迟）→ 旧占位金额不可提交
	let release: (() => void) | undefined;
	const gate = new Promise<void>((resolve) => {
		release = resolve;
	});
	await page.route("**/api/v1/pool-slips/preview", async (route) => {
		const body = route.request().postDataJSON() as { picks?: unknown[] };
		if ((body.picks?.length ?? 0) === 10) {
			await gate;
		}
		await route.continue();
	});
	await page.getByTestId("pool-pick-10-h").click();
	await expect(submit).toBeDisabled();
	await expect(submit).toContainText("预览更新中");
	await expect(page.getByTestId("pool-preview-status")).toContainText("未完成前不可提交");

	// 预览完成 → 按新金额 C(10,9)=10 注 × ¥2 确认建票
	release?.();
	await expect(submit).toBeEnabled();
	await expect(submit).toContainText("10 注 × ¥2");
	await submit.click();
	const result = page.getByTestId("pool-submit-result");
	await expect(result).toContainText("已建纸面池票");
	await expect(result).toContainText("10 注 × ¥2，合计 ¥20");

	// 历史回读（票 07 案例 4）：刷新后池票仍显示 10 注 ¥20（组合口径），
	// 奖金引擎未实现 → 待结算，默认零不当实绩
	await page.goto("/bets");
	const poolRow = page.getByTestId("slip-row").filter({ hasText: "待结算" });
	await expect(poolRow).toContainText("10");
	await expect(poolRow).toContainText("¥20.00");
	expect(Number(dbRows("SELECT COUNT(*) AS n FROM combinations WHERE quarantine_reason IS NULL")[0]?.["n"])).toBe(10);
});

test("票 06：选注草稿全站持久 + 一成一败重试同键不落双行", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("pick-1-h").click();
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六001");
	// Fixture 2 HAD is parlay-only. Use its single-eligible TTG price to exercise partial success.
	await page.goto("/markets/goals");
	await page.getByTestId("goals-pick-2-ttg-2").click();
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");
	await page.goto("/fixtures/1");
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");
	await page.reload();
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");

	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	const betPosts: Array<Record<string, unknown>> = [];
	page.on("request", (request) => {
		if (request.method() === "POST" && request.url().endsWith("/api/v1/bets")) {
			betPosts.push(request.postDataJSON() as Record<string, unknown>);
		}
	});

	await page.route("**/api/v1/bets", async (route) => {
		const body = route.request().postDataJSON() as { legs?: Array<{ fixture_id: number }> };
		if (body.legs?.[0]?.fixture_id === 2) {
			await route.fulfill({
				status: 400,
				contentType: "application/json",
				body: JSON.stringify({ detail: "fixture 2 不可投: 瞬时拒绝" }),
			});
			return;
		}
		await route.continue();
	});
	await page.getByTestId("dock-tab-slip").click();
	await page.getByTestId("slip-form-singles").click();
	await page.getByTestId("unified-slip-stake").fill("2");
	await page.getByTestId("unified-slip-submit").click();
	const message = page.getByTestId("unified-slip-notice");
	await expect(message).toContainText("成功 1 · 失败 1");
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");
	const failedKey = betPosts[1]?.["client_request_id"];
	expect(typeof failedKey).toBe("string");

	await page.goto("/bets");
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("dock-tab-slip").click();
	await expect(page.getByTestId("unified-slip-legs")).toContainText("周六002");

	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("建注失败");
	expect(betPosts).toHaveLength(3);
	expect(betPosts[2]?.["client_request_id"]).toBe(failedKey);
	const okRows = dbRows(
		`SELECT COUNT(*) AS n FROM bets WHERE client_request_id = '${betPosts[0]?.["client_request_id"]}'`,
	);
	expect(Number(okRows[0]?.["n"])).toBe(1);
	const failedRows = dbRows(`SELECT COUNT(*) AS n FROM bets WHERE client_request_id = '${failedKey}'`);
	expect(Number(failedRows[0]?.["n"])).toBe(0);
});

test("票 09：响应丢失改单重提 → 409 恢复原结果，新键另建无双注", async ({ page }) => {
	await page.goto("/desk?view=tape&venue=sporttery&hideClosed=false");
	await page.getByTestId("pick-1-h").click();
	await page.getByTestId("dock-tab-slip").click();

	const betPosts: Array<Record<string, unknown>> = [];
	let dropOnce = true;
	await page.route("**/api/v1/bets", async (route) => {
		if (route.request().method() !== "POST") {
			await route.continue();
			return;
		}
		betPosts.push(route.request().postDataJSON() as Record<string, unknown>);
		if (dropOnce) {
			dropOnce = false;
			await route.fetch();
			await route.abort("connectionreset");
			return;
		}
		await route.continue();
	});
	await page.getByTestId("unified-slip-stake").fill("2");
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("建注失败");
	const originalKey = betPosts[0]?.["client_request_id"];
	expect(typeof originalKey).toBe("string");

	await page.getByTestId("global-mode-toggle").click();
	await page.getByTestId("unified-slip-stake").fill("200");
	await page.getByTestId("unified-slip-submit").click();
	const message = page.getByTestId("unified-slip-notice");
	await expect(message).toContainText("原提交其实已成功");
	expect(betPosts[1]?.["client_request_id"]).toBe(originalKey);
	const conflictBet = dbRows(`SELECT id, mode, stake_cents FROM bets WHERE client_request_id = '${originalKey}'`);
	expect(conflictBet).toHaveLength(1);

	await page.getByTestId("unified-slip-rekey-conflict").click();
	await page.getByTestId("unified-slip-submit").click();
	await expect(message).toContainText("已建建议 #");
	const newKey = betPosts[2]?.["client_request_id"];
	expect(typeof newKey).toBe("string");
	expect(newKey).not.toBe(originalKey);
	const finalRows = dbRows(
		`SELECT client_request_id, mode, stake_cents FROM bets WHERE client_request_id IN ('${originalKey}', '${newKey}')`,
	);
	expect(finalRows).toHaveLength(2);
	const liveRow = finalRows.find((row) => row["client_request_id"] === newKey);
	expect(liveRow?.["mode"]).toBe("live");
	expect(Number(liveRow?.["stake_cents"])).toBe(20000);
});

test("浏览器、API 与 DB 最终状态一致", async ({ page }) => {
	const apiBetsRaw = (await (await page.request.get("/api/v1/bets")).json()) as Array<{
		id: number;
		mode: "paper" | "live";
	}>;
	const apiBets = apiBetsRaw.map((bet) => bet.id);
	const dbBets = dbRows("SELECT id FROM bets").map((row) => Number(row["id"]));
	expect(new Set(apiBets)).toEqual(new Set(dbBets));

	const paperCount = apiBetsRaw.filter((bet) => bet.mode === "paper").length;
	const liveCount = apiBetsRaw.filter((bet) => bet.mode === "live").length;
	expect(paperCount + liveCount).toBe(apiBets.length);

	await page.goto("/bets");
	await page.getByTestId("ledger-switch-paper").click();
	await expect(page.getByTestId("bet-row")).toHaveCount(paperCount);
	await page.getByTestId("ledger-switch-live").click();
	await expect(page.getByTestId("bet-row")).toHaveCount(liveCount);

	// paper 流程全程 0 真金流水：bankroll 只有 live 的一笔 stake 与一笔 payout
	const kinds = dbRows("SELECT kind, COUNT(*) AS n FROM bankroll_events GROUP BY kind ORDER BY kind");
	expect(kinds).toEqual([
		{ kind: "bet_payout", n: 1 },
		{ kind: "bet_stake", n: 1 },
	]);
	expect(dbRows("SELECT COUNT(*) AS n FROM settlements")[0]?.["n"]).toBeGreaterThanOrEqual(3);
});

test("跨页构票遇价变 409：研究页就地刷新按新价重提（报告审计票 06）", async ({ page }) => {
	await page.goto("/fixtures/1");
	await page.getByTestId("pick-1-h").click();
	await page.goto("/fixtures/2");
	await page.getByTestId("pick-2-a").click();
	await page.getByTestId("dock-tab-slip").click();
	await page.getByTestId("slip-form-parlay").click();

	const current = Number(
		dbRows(
			"SELECT odds AS o FROM odds_snapshots WHERE fixture_id=2 AND market_code='had'" +
				" AND source='sporttery' AND selection_code='a' ORDER BY captured_at DESC, id DESC LIMIT 1",
		)[0]?.["o"],
	);
	const newPrice = current + 0.25;
	insertJcSnapshot(2, "a", newPrice);

	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("报价已变");
	await expect(page.getByTestId("unified-slip-notice")).toContainText(newPrice.toFixed(2));
	await expect(page.getByTestId("pick-2-a")).toContainText(newPrice.toFixed(2));

	await page.getByTestId("unified-slip-retry-new-price").click();
	await expect(page.getByTestId("unified-slip-retry-new-price")).toBeHidden();
	await page.getByTestId("unified-slip-submit").click();
	await expect(page.getByTestId("unified-slip-notice")).toContainText("已建建议");
});
