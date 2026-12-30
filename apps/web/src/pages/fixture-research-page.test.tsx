import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { beforeEach, expect, test, vi } from "vitest";
import { fixtureEvidenceFixture, researchFixture } from "../mocks/handlers";
import { server } from "../mocks/server";
import { mockSelection } from "../mocks/valuations";
import { router } from "../router";

const chartMock = { setOption: vi.fn(), dispose: vi.fn(), resize: vi.fn() };
const initMock = vi.fn(() => chartMock);
vi.mock("echarts/core", () => ({
	init: () => initMock(),
	use: vi.fn(),
}));
beforeEach(() => {
	initMock.mockClear();
	chartMock.setOption.mockClear();
});

async function renderAt(path: string) {
	await router.navigate({ to: path });
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<RouterProvider router={router} />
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
					stake: 100,
					actual_stake: null,
					strategy_version: null,
					placed_at: null,
					locked_at: null,
					created_at: "2026-09-12T10:00:00+00:00",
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

test("renders summary tab with consensus, model diagnostic without jargon, Polymarket section, and lossless back link", async () => {
	await renderAt("/fixtures/1");

	expect(await screen.findByText("GoalX · 单场深研", {}, { timeout: 5000 })).toBeInTheDocument();
	const header = await screen.findByTestId("research-header");
	expect(header).toHaveTextContent("阿森纳");
	expect(within(header).getByText(/周六001 · 英超/)).toBeInTheDocument();
	expect(within(header).getByTestId("had-quote-valid")).toHaveTextContent("可投");
	expect(header).toHaveTextContent(/开赛 \d{2}:\d{2}（北京）/);

	const consensus = screen.getByTestId("research-consensus");
	expect(consensus).toHaveTextContent("主胜 53.0%");
	expect(consensus).toHaveTextContent("3 家三向均价 → Shin 去水");
	expect(within(consensus).getByTestId("consensus-low-confidence")).toHaveTextContent("共识低置信");

	const model = screen.getByTestId("research-model");
	expect(within(model).getByTestId("model-diagnostic-badge")).toHaveTextContent("参考诊断（不驱动准入）");
	expect(model).not.toHaveTextContent("E-18");
	expect(model).toHaveTextContent("主胜 58.0%");
	for (const value of ["主胜 +11.4%", "客胜 -33.4%"]) {
		const diagnostic = within(model).getByText(value);
		expect(diagnostic).toHaveClass("text-muted-foreground");
		expect(diagnostic).not.toHaveClass("text-profit");
		expect(diagnostic).not.toHaveClass("text-loss");
	}

	expect(screen.getByTestId("cross-venue-hedge-calc")).toBeInTheDocument();
	expect(screen.getByRole("navigation", { name: "返回" })).toHaveTextContent("返回作战台");
}, 15_000);

test("odds tab renders books table with deviation highlight and 5-clock separation", async () => {
	await renderAt("/fixtures/1?tab=odds");

	const books = await screen.findByTestId("research-books");
	expect(within(books).getByText("竞彩（投注价）")).toBeInTheDocument();
	const bookRows = within(books).getAllByTestId("research-book-row");
	expect(bookRows).toHaveLength(4);
	expect(within(books).getByText("pinnacle")).toBeInTheDocument();
	expect(within(books).queryByText("odds_api:pinnacle")).not.toBeInTheDocument();
	expect(within(bookRows[3] as HTMLElement).getByText("—")).toBeInTheDocument();

	const pinnacleRow = bookRows.find((row) => row.textContent?.includes("pinnacle")) as HTMLElement;
	const flagged = within(pinnacleRow).getByTestId("book-odds-h");
	expect(flagged).toHaveTextContent("1.60");
	expect(within(flagged).getByText("↑")).toBeInTheDocument();

	const avgRow = bookRows.find((row) => row.textContent?.includes("avg")) as HTMLElement;
	expect(within(avgRow).getByTestId("book-odds-h")).not.toHaveTextContent("↑");

	const clocks = screen.getByTestId("research-clocks");
	expect(clocks).toHaveTextContent("确认观测 2分钟前");
	expect(clocks).toHaveTextContent("价格未变 8分钟前");
	expect(clocks).toHaveTextContent("销售确认 5分钟前");
	expect(clocks).toHaveTextContent("欧赔观测 4分钟前");
	expect(clocks).toHaveTextContent("两源时差 0s");
	expect(clocks).toHaveTextContent("判定口径=价格未变 300s");
});

test("evidence tab renders evidence chain, degrades on 404, and supports sparse data", async () => {
	await renderAt("/fixtures/1?tab=evidence");
	const chain = await screen.findByTestId("research-chain");
	expect(within(chain).getByTestId("chain-track-ml")).toHaveTextContent("ML 量化");
	expect(within(chain).getByTestId("chain-track-llm")).toHaveTextContent("复核");
	expect(within(chain).getByTestId("chain-track-fused")).toHaveTextContent("48.0%");
	expect(within(chain).getByTestId("chain-js")).toHaveTextContent("JS(ML,LLM)=0.072 → 已入复核");
	expect(within(chain).getAllByTestId("chain-intel")).toHaveLength(2);
	expect(within(chain).getByTestId("chain-verdict")).toHaveTextContent("未裁决");
});

test("evidence chain degrades honestly when the evidence endpoint is missing (票 14)", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/evidence", () => HttpResponse.json({ detail: "not found" }, { status: 404 })),
	);
	await renderAt("/fixtures/1?tab=evidence");

	const chain = await screen.findByTestId("research-chain");
	const empty = await within(chain).findByTestId("empty-state");
	expect(empty).toHaveAttribute("data-variant", "not-available");
	expect(empty).toHaveTextContent("证据链暂不可用");
});

test("evidence chain renders sparse data honestly: missing tracks, no intels, decided verdict", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/evidence", () =>
			HttpResponse.json({
				fixture_id: 1,
				generated_at: new Date().toISOString(),
				caliber: "证据链 = 已存证工件渲染。",
				tracks: {
					ml: {
						track: "ml",
						h: 0.53,
						d: 0.24,
						a: 0.23,
						issued_at: new Date().toISOString(),
						model_version: "dc-demo",
						rationale: null,
						analyst: false,
					},
					llm: null,
					fused: null,
				},
				divergence: { js: null, routed: false },
				intels: [],
				reviews: [
					{
						route: "post_settle",
						status: "done",
						verdict: "key_contribution",
						js_value: null,
						created_at: new Date().toISOString(),
						decided_at: new Date().toISOString(),
					},
				],
			}),
		),
	);
	await renderAt("/fixtures/1?tab=evidence");

	const chain = await screen.findByTestId("research-chain");
	await waitFor(() => expect(within(chain).getByTestId("chain-track-llm")).toHaveTextContent("无产出"));
	expect(within(chain).getByTestId("chain-track-fused")).toHaveTextContent("无产出");
	expect(within(chain).getByTestId("chain-track-ml")).toHaveTextContent("53.0%");
	expect(within(chain).getByTestId("chain-js")).toHaveTextContent("无分歧读数");
	expect(within(chain).getByTestId("chain-verdict")).toHaveTextContent("情报有关键贡献");
	expect(within(chain).getByTestId("chain-intels-empty")).toHaveTextContent("不装懂");
});

test("picks into the UnifiedSlipDock and creates a suggestion in place", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({ ...researchFixture, valuations: [mockSelection(1, "had", "h", 1.92, null, 0.053)] }),
		),
	);
	const user = userEvent.setup();
	const captured: { body: unknown } = { body: null };
	mockCreatedBet(88, captured);
	await renderAt("/fixtures/1");

	await user.click(await screen.findByTestId("pick-1-h"));
	expect(screen.queryByTestId("basket-open")).not.toBeInTheDocument();
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(await screen.findByTestId("unified-slip-legs")).toHaveTextContent("周六001");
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
	expect(screen.queryByTestId("unified-slip-legs")).not.toBeInTheDocument();
});

test("hides model block honestly when there is no forecast", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({ ...researchFixture, model: null, books: [], consensus: null }),
		),
	);
	await renderAt("/fixtures/1");
	expect(await screen.findByTestId("research-model-missing")).toHaveTextContent("暂无模型预测");
	expect(screen.getByTestId("research-consensus")).toHaveTextContent("共识不可得");

	await renderAt("/fixtures/1?tab=odds");
	expect(await screen.findByText(/暂无欧赔逐书报价/)).toBeInTheDocument();
	expect(screen.queryByTestId("research-book-row")).not.toBeInTheDocument();
});

test("disables picking and shows the reason when the fixture is not pickable", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({
				...researchFixture,
				had_quote: {
					as_of: new Date().toISOString(),
					status: "rejected",
					reasons: ["sale_stopped"],
					sale_state: "stopped",
					single_eligible: true,
					jc_source_updated_at: null,
					eu_books: 4,
				},
			}),
		),
	);
	await renderAt("/fixtures/1");

	expect(await screen.findByTestId("pick-1-h")).toBeDisabled();
	expect(screen.getByText(/停售\/已开赛\/证据未知时不可选注/)).toBeInTheDocument();
	expect(screen.getByTestId("had-quote-rejected")).toHaveTextContent("已停售");
});

test("shows the 404 state with a way back for unknown fixtures", async () => {
	await renderAt("/fixtures/999");

	const state = await screen.findByTestId("empty-state");
	expect(state).toHaveAttribute("data-variant", "no-data");
	expect(state).toHaveTextContent("找不到这场研究视图");
	expect(within(state).getByRole("button", { name: "返回作战台" })).toBeInTheDocument();
});

test("shows the backend-unavailable state with retry", async () => {
	const user = userEvent.setup();
	server.use(http.get("*/api/v1/fixtures/:id/research", () => HttpResponse.json({ detail: "down" }, { status: 503 })));
	await renderAt("/fixtures/1");

	const state = await screen.findByTestId("empty-state");
	expect(state).toHaveAttribute("data-variant", "backend-unavailable");
	expect(state).not.toHaveTextContent("task server");

	server.use(http.get("*/api/v1/fixtures/:id/research", () => HttpResponse.json(researchFixture)));
	await user.click(within(state).getByRole("button", { name: "重试" }));
	expect(await screen.findByTestId("research-page")).toBeInTheDocument();
});

test("shows the loading skeleton before data arrives", async () => {
	server.use(http.get("*/api/v1/fixtures/:id/research", () => new Promise<Response>(() => {})));
	await renderAt("/fixtures/1");

	expect(await screen.findByTestId("research-loading")).toBeInTheDocument();
	expect(screen.queryByTestId("empty-state")).not.toBeInTheDocument();
});

test("fixtures list links into the research page", async () => {
	const user = userEvent.setup();
	await renderAt("/fixtures");

	await user.click(await screen.findByTestId("fixtures-link-1"));
	await waitFor(() => expect(router.state.location.pathname).toBe("/fixtures/1"));
	expect(await screen.findByTestId("research-page")).toBeInTheDocument();
	const primary = within(screen.getByRole("navigation", { name: "主导航" }));
	expect(primary.getByRole("link", { name: "单场深研" })).toHaveAttribute("aria-current", "page");
});

test("ask panel streams the AG-UI answer and shows citation badges (票 15)", async () => {
	const user = userEvent.setup();
	await renderAt("/fixtures/1?tab=evidence");
	const chain = await screen.findByTestId("research-chain");
	await user.click(await within(chain).findByTestId("chain-ask-toggle"));

	const panel = await within(chain).findByTestId("ask-panel");
	await user.type(within(panel).getByTestId("ask-input"), "主队能赢吗？");
	await user.click(within(panel).getByTestId("ask-submit"));

	const answer = await within(panel).findByTestId("ask-msg-assistant");
	await waitFor(() => expect(answer).toHaveTextContent("主队胜率承压"));
	expect(answer).toHaveTextContent("证据弱点：情报仅一条");
	expect(within(panel).getByTestId("ask-citations")).toHaveTextContent("okooo formation");
});

test("ask panel badges bounded by decision moment — future intel hidden (票 04)", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/:id/evidence", () =>
			HttpResponse.json({
				...fixtureEvidenceFixture,
				intels: [
					...fixtureEvidenceFixture.intels,
					{
						kind: "form",
						text: "开球前 30 分钟才采集的情报",
						source: "future src",
						collected_at: new Date(Date.now() + 30 * 60_000).toISOString(),
					},
				],
			}),
		),
	);
	await renderAt("/fixtures/1?tab=evidence");
	const chain = await screen.findByTestId("research-chain");
	await user.click(await within(chain).findByTestId("chain-ask-toggle"));
	const panel = await within(chain).findByTestId("ask-panel");
	await user.type(within(panel).getByTestId("ask-input"), "主队能赢吗？");
	await user.click(within(panel).getByTestId("ask-submit"));

	const answer = await within(panel).findByTestId("ask-msg-assistant");
	await waitFor(() => expect(answer).toHaveTextContent("主队胜率承压"));
	const citations = within(panel).getByTestId("ask-citations");
	expect(citations).toHaveTextContent("okooo formation");
	expect(citations).not.toHaveTextContent("future src");
});

test("ask panel surfaces RUN_ERROR honestly (票 15)", async () => {
	const user = userEvent.setup();
	await renderAt("/fixtures/1?tab=evidence");
	const chain = await screen.findByTestId("research-chain");
	await user.click(await within(chain).findByTestId("chain-ask-toggle"));

	const panel = await within(chain).findByTestId("ask-panel");
	await user.type(within(panel).getByTestId("ask-input"), "触发错误");
	await user.click(within(panel).getByTestId("ask-submit"));

	expect(await within(panel).findByTestId("ask-error")).toHaveTextContent("GLM 不可达");
});

test("票 08 correctness：corpus 链两源时差按量级人类可读并注记出版时滞口径", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({
				...researchFixture,
				had_quote: {
					...researchFixture.had_quote,
					pair_gap_seconds: 172800,
				},
			}),
		),
	);
	await renderAt("/fixtures/1?tab=odds");
	const clocks = await screen.findByTestId("research-clocks");
	expect(clocks).toHaveTextContent("两源时差 2.0天");
	expect(clocks).toHaveTextContent("出版时滞口径可跨日");
});

test("research books prefer dictionary name, fall back to cid (票 13)", async () => {
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({
				...researchFixture,
				books: [
					{
						book: "srct:1x2:104",
						name: "Pinnacle",
						odds: { h: 1.9, d: 3.6, a: 3.8 },
						captured_at: "2026-11-06T10:00:00+00:00",
					},
					{
						book: "srct:1x2:281",
						odds: { h: 1.95, d: 3.5, a: 3.75 },
						captured_at: "2026-11-06T10:00:00+00:00",
					},
				],
			}),
		),
	);
	await renderAt("/fixtures/1?tab=odds");
	const books = await screen.findByTestId("research-books");
	expect(within(books).getByText("Pinnacle")).toBeInTheDocument();
	expect(within(books).getByText("281")).toBeInTheDocument();
	expect(within(books).queryByText("srct:1x2:281")).not.toBeInTheDocument();
	expect(within(books).getByText("Pinnacle").closest("td")).toHaveAttribute("title", "srct:1x2:104");
});

test("Ticket 16 + MD-03: keyboard 1..5 tab switching, timeline, ScoreMatrix, lineup, and append-only notes", async () => {
	const user = userEvent.setup();
	const storedNotes: {
		id: number;
		fixture_id: number;
		note_kind: "prematch" | "postmatch";
		body: string;
		created_at: string;
	}[] = [];
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({
				...researchFixture,
				timeline: [
					{
						captured_at: "2026-12-26T08:00:00Z",
						pinnacle_prob: 0.55,
						crown_prob: 0.54,
						jc_prob: 0.5,
						polymarket_prob: 0.56,
					},
					{
						captured_at: "2026-12-26T12:00:00Z",
						pinnacle_prob: 0.59,
						crown_prob: 0.57,
						jc_prob: 0.52,
						polymarket_prob: 0.58,
					},
				],
				timeline_anchors: [
					{ at: "2026-12-26T11:45:00Z", label: "-75m 官方首发", kind: "lineup_75m" },
					{ at: "2026-12-26T13:55:00Z", label: "SaleStop 停售锚", kind: "salestop" },
				],
				kernel_lab: {
					lam_home: 1.85,
					lam_away: 0.95,
					rho: -0.05,
					alpha_ht: 0.44,
					ht_source: "market",
					sigma_p: 0.014,
					hhad_goal_line: -1,
					grid_7x7: Array.from({ length: 7 }, () => Array.from({ length: 7 }, () => 0.02)),
					skellam_margins: {
						"-4": 0.01,
						"-3": 0.02,
						"-2": 0.05,
						"-1": 0.12,
						"0": 0.22,
						"1": 0.24,
						"2": 0.18,
						"3": 0.1,
						"4": 0.06,
					},
					waterfall: [{ label: "市场先验", delta_s: 0.9, delta_tau: 2.8, kind: "prior" }],
				},
				half_npxg_card: {
					home_h1_npxg: 0.95,
					home_h2_npxg: 1.15,
					away_h1_npxg: 0.4,
					away_h2_npxg: 0.55,
					home_red_minutes: 0,
					away_red_minutes: 25,
					lineup_status: "confirmed",
					injuries: ["萨卡（腿筋）"],
					weather_summary: "晴 12°C",
				},
			}),
		),
		http.get("*/api/v1/fixtures/:id/notes", () => HttpResponse.json(storedNotes)),
		http.post("*/api/v1/fixtures/:id/notes", async ({ request }) => {
			const body = (await request.json()) as { note_kind: "prematch" | "postmatch"; body: string };
			const rec = {
				id: storedNotes.length + 1,
				fixture_id: 1,
				note_kind: body.note_kind,
				body: body.body,
				created_at: "2026-12-27T08:00:00Z",
			};
			storedNotes.push(rec);
			return HttpResponse.json(rec, { status: 201 });
		}),
	);

	await renderAt("/fixtures/1");
	expect(await screen.findByTestId("research-panel-summary")).toBeInTheDocument();

	// 2 -> odds
	await user.keyboard("2");
	expect(await screen.findByTestId("research-panel-timeline")).toBeInTheDocument();
	await user.click(screen.getByTestId("timeline-window-2h"));
	expect(screen.getByTestId("timeline-window-2h")).toHaveAttribute("aria-pressed", "true");

	// 3 -> matrix
	await user.keyboard("3");
	expect(await screen.findByTestId("research-panel-matrix")).toBeInTheDocument();

	// 4 -> evidence
	await user.keyboard("4");
	expect(await screen.findByTestId("lineup-status-badge")).toHaveTextContent("官方首发已确认");
	expect(screen.getByTestId("research-panel-lineup")).toHaveTextContent("萨卡（腿筋）");
	expect(screen.getByTestId("research-panel-lineup")).toHaveTextContent("晴 12°C");

	// 5 -> notes (RPO=0 append-only)
	await user.keyboard("5");
	expect(await screen.findByTestId("research-panel-notes")).toBeInTheDocument();
	await user.type(screen.getByTestId("note-body-input"), "首发右路偏弱，谨慎追高");
	await user.click(screen.getByTestId("note-submit-btn"));
	expect(await screen.findByTestId("fixture-notes-list")).toHaveTextContent("首发右路偏弱，谨慎追高");
});

test("MD-10 / Ex-7: ?asOf= activates PIT banner and hard-disables picks and note submit", async () => {
	await renderAt("/fixtures/1?tab=notes&asOf=2026-12-27T08:00:00Z");
	expect(await screen.findByTestId("pit-replay-banner")).toBeInTheDocument();
	expect(await screen.findByTestId("pick-1-h")).toBeDisabled();
	expect(await screen.findByTestId("note-submit-btn")).toBeDisabled();
});

test("Ex-A2: de-vigs 90% soft book without false ↑ warning, marks incomplete book, and picks CRS 2:1 / HHAD / TTG from matrix tab", async () => {
	const user = userEvent.setup();
	server.use(
		http.get("*/api/v1/fixtures/:id/research", () =>
			HttpResponse.json({
				...researchFixture,
				consensus: { books: 3, low_confidence: true, probability: { h: 0.5, d: 0.25, a: 0.25 } },
				books: [
					{
						book: "odds_api:soft_90",
						name: "SoftBook90",
						tier_group: "other",
						odds: { h: 1.8, d: 3.6, a: 3.6 },
						open_odds: null,
						captured_at: "2026-12-27T08:00:00Z",
					},
					{
						book: "odds_api:pinnacle",
						name: "Pinnacle",
						tier_group: "sharp",
						odds: { h: 1.65, d: 3.9, a: 4.8 },
						open_odds: { h: 1.75, d: 3.8, a: 4.5 },
						captured_at: "2026-12-27T08:02:00Z",
					},
					{
						book: "odds_api:partial",
						name: "PartialBook",
						tier_group: "other",
						odds: { h: 1.5, d: null, a: 3.5 },
						open_odds: null,
						captured_at: "2026-12-27T08:01:00Z",
					},
				],
				valuations: [
					mockSelection(1, "hhad", "h", 2.25, -1, 0.0125),
					mockSelection(1, "ttg", "2", 3.4, null, 0.03),
					mockSelection(1, "crs", "2:1", 8.5, null, 0.02),
				],
				hhad_quote: {
					goal_line: -1,
					odds: { h: 2.25, d: 3.55, a: 1.82 },
					probability: { h: 0.48, d: 0.25, a: 0.27 },
					ev_lower: { h: 0.0125, d: -0.15, a: -0.28 },
					single_eligible: true,
					sale_state: "on_sale",
					pickable: true,
					updated_at: "2026-12-27T08:02:00Z",
				},
				ttg_quote: {
					selections: [
						{ code: "2", odds: 3.4, probability: 0.33, p_lower: 0.303, ev: 0.122, ev_lower: 0.03 },
						{ code: "3", odds: 3.8, probability: 0.24, p_lower: 0.215, ev: -0.088, ev_lower: -0.183 },
					],
					single_eligible: true,
					sale_state: "on_sale",
					pickable: true,
					updated_at: "2026-12-27T08:02:00Z",
				},
				crs_quote: {
					selections: [
						{ code: "2:1", odds: 8.5, probability: 0.14, p_lower: 0.12, ev: 0.19, ev_lower: 0.02 },
						{ code: "4:2", odds: 80.0, probability: 0.015, p_lower: 0.008, ev: 0.2, ev_lower: -0.36 },
						{ code: "h_other", odds: 28.0, probability: 0.04, p_lower: 0.03, ev: 0.12, ev_lower: -0.16 },
					],
					single_eligible: true,
					sale_state: "on_sale",
					pickable: true,
					updated_at: "2026-12-27T08:02:00Z",
				},
				kernel_lab: {
					lam_home: 1.85,
					lam_away: 0.95,
					rho: -0.05,
					alpha_ht: 0.44,
					ht_source: "market",
					sigma_p: 0.014,
					hhad_goal_line: -1,
					grid_7x7: Array.from({ length: 7 }, (_, h) =>
						Array.from({ length: 7 }, (_, a) => (h === 2 && a === 1 ? 0.14 : h === 4 && a === 2 ? 0.015 : 0.02)),
					),
					skellam_margins: {
						"-4": 0.01,
						"-3": 0.02,
						"-2": 0.05,
						"-1": 0.12,
						"0": 0.22,
						"1": 0.25,
						"2": 0.18,
						"3": 0.1,
						"4": 0.05,
					},
					waterfall: [],
				},
			}),
		),
	);

	await renderAt("/fixtures/1?tab=odds");
	const books = await screen.findByTestId("research-books");
	const rows = within(books).getAllByTestId("research-book-row");
	// Sharp Pinnacle sorted first
	expect(rows[0]).toHaveTextContent("Pinnacle");
	expect(within(rows[0]!).getByTestId("book-odds-h")).toHaveTextContent("↑");
	// SoftBook90 (90.0% return rate) has NO false ↑ warning!
	const softRow = rows.find((r) => r.textContent?.includes("SoftBook90"))!;
	expect(softRow).toHaveTextContent("90.0%");
	expect(within(softRow).getByTestId("book-odds-h")).not.toHaveTextContent("↑");
	// PartialBook marked 缺项不评
	const partialRow = rows.find((r) => r.textContent?.includes("PartialBook"))!;
	expect(partialRow).toHaveTextContent("缺项不评");

	// Switch to matrix tab and click 2:1 cell -> adds CRS 2:1 @8.50 leg directly to UnifiedSlipDock!
	await user.click(screen.getByTestId("research-tab-matrix"));
	const cell21 = await screen.findByTestId("matrix-cell-2-1");
	await user.click(screen.getByTestId("pick-hhad-h"));
	expect(screen.getByTestId("pick-hhad-h")).toHaveAttribute(
		"title",
		"点估 48.00% · σ 2.00pp · 下界 45.00% · EV下界 +1.25%",
	);
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(await screen.findByTestId("unified-slip-legs")).toHaveTextContent(
		"点估 48.00% · σ 2.00pp · 下界 45.00% · EV下界 +1.25%",
	);
	await user.click(screen.getByTestId("unified-slip-kelly-btn"));
	expect(await screen.findByTestId("unified-slip-kelly-result")).toHaveTextContent("¥100");
	await user.click(cell21);
	// Also test TTG and negative CRS abstention.
	await user.click(screen.getByTestId("pick-ttg-2"));
	expect(screen.getByTestId("pick-crs-h_other")).toBeDisabled();
	await user.click(screen.getByTestId("dock-tab-slip"));
	const dockLegs = await screen.findByTestId("unified-slip-legs");
	expect(dockLegs).toHaveTextContent("CRS");
	expect(dockLegs).toHaveTextContent("2:1");
	expect(dockLegs).toHaveTextContent("@8.50");
	expect(dockLegs).toHaveTextContent("总进球 2球");
	// Toggle off 2:1 cell and h_other
	await user.click(cell21);
	expect(screen.getByTestId("pick-crs-h_other")).toBeDisabled();
});

test("G5 Option A: research matrix strips display grayscale diagnostic reference and keep Unpriced disabled", async () => {
	const user = userEvent.setup();
	const clock = "2026-12-30T08:00:00Z";
	const unpriced = (
		market_code: "hhad" | "ttg" | "crs",
		selection_code: string,
		goal_line: number | null,
		code: string,
	) => ({
		status: "unpriced" as const,
		fixture_id: 1,
		market_code,
		selection_code,
		goal_line,
		valuation_id: `diag-${market_code}-${selection_code}`,
		quote_version: "q1",
		calibration_version: null,
		policy_version: "strict_change_5m",
		evidence_grade: "A_STRICT_LIVE_PIT" as const,
		model_version: "m1-joint-v1",
		data_version: "d1",
		decision_cutoff_utc: clock,
		quote_published_at_utc: clock,
		local_received_at_utc: clock,
		quote_confirmed_at_utc: clock,
		reference_anchor_at_utc: clock,
		effective_salestop_utc: "2099-12-30T10:00:00Z",
		reasons: [code],
		diagnostic_reference: {
			scope: "diagnostic_only_never_actionable" as const,
			consensus_prob_point: 0.41,
			raw_price_delta_pct: 0.06,
			anchor_book_count: 2,
			blocking_reason_code: code,
		},
	});
	server.use(
		http.get("*/api/v1/fixtures/1/research", () =>
			HttpResponse.json({
				...researchFixture,
				hhad_quote: {
					goal_line: -1,
					single_eligible: true,
					pickable: true,
					odds: { h: 2.25, d: 3.4, a: 2.6 },
					ev_lower: { h: 0.05, d: -0.02, a: -0.03 },
				},
				ttg_quote: {
					pickable: true,
					selections: [{ code: "2", odds: 3.5, ev_lower: 0.05 }],
				},
				crs_quote: {
					pickable: true,
					selections: [{ code: "h_other", odds: 15.0, ev_lower: 0.08 }],
				},
				valuations: [
					unpriced("hhad", "h", -1, "calibration_missing"),
					unpriced("ttg", "2", null, "missing_reference"),
					unpriced("crs", "h_other", null, "unidentifiable_for_market"),
				],
			}),
		),
	);
	await renderAt("/fixtures/1?tab=matrix");
	const hhadBtn = await screen.findByTestId("pick-hhad-h");
	expect(hhadBtn).toBeDisabled();
	expect(hhadBtn).toHaveAttribute("data-diagnostic-only", "true");
	expect(hhadBtn).toHaveTextContent("待校准认证");
	expect(hhadBtn).toHaveTextContent("+6.0%");
	expect(hhadBtn.className).not.toContain("profit");

	const ttgBtn = screen.getByTestId("pick-ttg-2");
	expect(ttgBtn).toBeDisabled();
	expect(ttgBtn).toHaveTextContent("缺尖锐锚");
	expect(ttgBtn.className).not.toContain("profit");

	const crsBtn = screen.getByTestId("pick-crs-h_other");
	expect(crsBtn).toBeDisabled();
	expect(crsBtn).toHaveTextContent("不可识别");
	expect(crsBtn.className).not.toContain("profit");

	await user.click(hhadBtn);
	await user.click(screen.getByTestId("dock-tab-slip"));
	expect(await screen.findByText(/统一选注坞为空/)).toBeInTheDocument();
});
