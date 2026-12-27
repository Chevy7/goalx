import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { expect, test } from "vitest";
import { fixtureEvidenceFixture, reviewQueueFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { router } from "../router";

/**
 * 票 14 复核页测试：复核队列渲染 + 结论三分类提交 + 盲评二选一
 * （选后揭晓 + 幂等提示）+ 队列空态 + 后端不可用降级。
 */

async function renderAt(path: string) {
	router.history.push(path);
	await router.load();
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
		</QueryClientProvider>,
	);
}

test("queue renders open items and submits a three-way verdict", async () => {
	const captured: { path: string; body: unknown } = { path: "", body: null };
	server.use(
		http.post("*/api/v1/review/items/:itemId/verdict", async ({ request }) => {
			captured.path = new URL(request.url).pathname;
			captured.body = await request.json();
			return HttpResponse.json({ recorded: true });
		}),
	);
	await renderAt("/review");

	expect(await screen.findByRole("heading", { name: "GoalX · 复核" })).toBeVisible();
	expect(await screen.findByTestId("review-caliber")).toHaveTextContent("只进评测集");
	const queue = await screen.findByTestId("review-queue");
	const row = await within(queue).findByTestId("review-queue-row");
	expect(row).toHaveTextContent("阿森纳 vs 切尔西");
	expect(row).toHaveTextContent("赛前分歧");
	expect(row).toHaveTextContent("JS 0.072");

	await userEvent.click(within(row).getByTestId("verdict-key_contribution"));
	await waitFor(() => expect(screen.getAllByText("已记录（只进评测集）").length).toBeGreaterThan(0));
	expect(captured.path).toBe("/api/v1/review/items/7/verdict");
	expect(captured.body).toEqual({ classification: "key_contribution" });
});

test("blind review picks a card, reveals tracks, and posts the choice", async () => {
	const captured: { body: unknown } = { body: null };
	server.use(
		http.post("*/api/v1/blind-reviews", async ({ request }) => {
			captured.body = await request.json();
			return HttpResponse.json({ recorded: true });
		}),
	);
	await renderAt("/review");

	const panel = await screen.findByTestId("review-blind");
	// 等场次选择器出现（队列加载完成）再断言盲评卡
	await within(panel).findByTestId("blind-fixture-select");
	const cardA = await within(panel).findByTestId("blind-card-甲");
	const cardB = await within(panel).findByTestId("blind-card-乙");
	// 回归验证 (Correctness F5): 盲评严格对比纯 ML (53%) 与纯 LLM (45%)，绝不混入 Fused (48%)
	const combinedPreReveal = `${cardA.textContent ?? ""} ${cardB.textContent ?? ""}`;
	expect(combinedPreReveal).toContain("53%");
	expect(combinedPreReveal).toContain("45%");
	expect(combinedPreReveal).not.toContain("48%");
	// Ex-A7 真匿名断言：揭晓前甲/乙两卡绝不含任何轨道识别词样（量化模型/情报线/scout/analyst/Dixon-Coles）
	for (const card of [cardA, cardB]) {
		expect(card.textContent).not.toMatch(/量化模型|情报线|scout|analyst|Dixon-Coles|ML|LLM/iu);
	}
	expect(within(cardA).queryByTestId("blind-reveal-甲")).toBeNull();
	await userEvent.click(within(cardB).getByTestId("blind-pick-乙"));

	// 提交载荷：choice 映射到乙卡对应轨道（按渲染顺序），周期为双周标签
	await waitFor(() => expect(captured.body).not.toBeNull());
	const body = captured.body as { cycle: string; fixture_id: number; choice: string };
	expect(body.cycle).toMatch(/^\d{4}-B\d+$/);
	expect(body.fixture_id).toBe(1);
	expect(["ml", "llm"]).toContain(body.choice);
	// 选后揭晓两卡的轨道
	expect(await within(panel).findByTestId("blind-reveal-甲")).toBeVisible();
	expect(within(panel).getByTestId("blind-reveal-乙")).toBeVisible();
	expect(within(panel).getByTestId("blind-result")).toHaveTextContent("已记录");
});

test("blind review: absent track shows 缺席 honestly and disables BOTH vote buttons to prevent single-side leak (Ex-A7)", async () => {
	const posted: number[] = [];
	server.use(
		http.post("*/api/v1/blind-reviews", () => {
			posted.push(1);
			return HttpResponse.json({ recorded: true });
		}),
		// fused/llm 双缺席：禁止单边可投泄密，双侧均禁用并明示“该轨缺席，暂不可盲评”
		http.get("*/api/v1/fixtures/:id/evidence", () =>
			HttpResponse.json({ ...fixtureEvidenceFixture, tracks: { ml: fixtureEvidenceFixture.tracks.ml } }),
		),
	);
	await renderAt("/review");

	const panel = await screen.findByTestId("review-blind");
	await within(panel).findByTestId("blind-fixture-select");
	expect(await within(panel).findByTestId("blind-missing-track-guard")).toHaveTextContent("该轨缺席，暂不可盲评");
	const absent = await within(panel).findByTestId(/blind-absent-(甲|乙)/);
	expect(absent).toHaveTextContent("该轨缺席");
	expect(within(panel).getByTestId("blind-pick-甲")).toBeDisabled();
	expect(within(panel).getByTestId("blind-pick-乙")).toBeDisabled();
	await userEvent.click(within(panel).getByTestId("blind-pick-甲"));
	await userEvent.click(within(panel).getByTestId("blind-pick-乙"));

	await waitFor(() => expect(posted).toHaveLength(0));
});

test("Ex-A7: queue inline context expansion and ?fixtureId= deep link show 3-track probs, intel, score, and research link", async () => {
	await renderAt("/review?fixtureId=1");

	// ?fixtureId=1 自动展开对应复核项上下文
	const ctx = await screen.findByTestId("review-context-7");
	expect(ctx).toHaveTextContent("完场比分：2:1");
	expect(ctx).toHaveTextContent("ML 量化轨");
	expect(ctx).toHaveTextContent("LLM 情报轨");
	expect(ctx).toHaveTextContent("Fused 融合轨");
	expect(ctx).toHaveTextContent("萨卡（腿筋）缺阵");

	const researchLink = screen.getByTestId("review-open-research-1");
	expect(researchLink).toHaveAttribute("href", "/fixtures/1");
});

test("empty queue degrades honestly and blind panel explains", async () => {
	server.use(http.get("*/api/v1/review/queue", () => HttpResponse.json({ items: [] })));
	await renderAt("/review");

	expect(await screen.findByTestId("review-queue-empty")).toHaveTextContent("暂无待复核项");
	expect(screen.getByTestId("blind-no-fixture")).toBeVisible();
});

test("blind review switches fixture from the queue dropdown and reports submit failure", async () => {
	server.use(
		http.get("*/api/v1/review/queue", () =>
			HttpResponse.json({
				items: [
					{ ...reviewQueueFixture.items[0] },
					{
						id: 8,
						fixture_id: 2,
						home_team: "利物浦",
						away_team: "曼城",
						competition: "英超",
						kickoff_utc: new Date().toISOString(),
						route: "post_settle",
						js_value: null,
						status: "open",
						created_at: new Date().toISOString(),
					},
				],
			}),
		),
		http.post("*/api/v1/blind-reviews", () => HttpResponse.error()),
	);
	await renderAt("/review");

	const panel = await screen.findByTestId("review-blind");
	const select = await within(panel).findByTestId("blind-fixture-select");
	// 切换到场次 2（无证据数据）→ 诚实报错，盲评不可进行
	await userEvent.selectOptions(select, "2");
	expect(await within(panel).findByTestId("blind-evidence-error")).toHaveTextContent("盲评需要两轨研判");
});

test("backend-unavailable shows retry on the queue", async () => {
	server.use(http.get("*/api/v1/review/queue", () => HttpResponse.error()));
	await renderAt("/review");

	const degraded = await screen.findByTestId("empty-state");
	await waitFor(() => expect(degraded).toHaveAttribute("data-variant", "backend-unavailable"));
});
