import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { expect, test } from "vitest";
import type { StakeAdviceInput } from "../../api/types";
import type { PickableFixture } from "../../components/had-quote-ui";
import { basketStore } from "../../lib/basket-store";
import { invalidateBets } from "../../lib/query-keys";
import { server } from "../../mocks/server";
import { mockSelection } from "../../mocks/valuations";
import { useHadBasket } from "./had-basket";
import { bankrollForAdvice, parlayAdviceInput, StakeAdviceNote } from "./stake-advice";

/**
 * 票 wb-06 建议仓位组件测试：展示后端建议（注额+档位理由）与三类诚实降级
 * （资金池读取失败 / 缺 EV 数据 / 建议服务不可用）。规则本身的穷举见后端
 * betting/staking 单测——前端只测输入组装（串关联合口径）与展示。
 */

function renderNote(props: Parameters<typeof StakeAdviceNote>[0]) {
	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return render(
		<QueryClientProvider client={queryClient}>
			<StakeAdviceNote {...props} />
		</QueryClientProvider>,
	);
}

test("renders paper flat advice with tier reason from the backend", async () => {
	renderNote({
		mode: "paper",
		bankroll: 5_004.2,
		ev: 0.053,
		odds: 1.92,
		testid: "advice",
	});

	await screen.findByText("¥100.08");
	expect(screen.getByTestId("advice-reason")).toHaveTextContent("纸面期一律 flat（红线）");
	expect(screen.getByTestId("advice-reason")).toHaveTextContent("skill 过线前不启用");
	// 档位行：模式口径 + 词典锚点
	expect(screen.getByTestId("advice")).toHaveTextContent("纸面 flat");
});

test("renders live quarter-kelly advice including cap wording", async () => {
	renderNote({
		mode: "live",
		bankroll: 10_000,
		ev: 0.3,
		odds: 1.5,
		testid: "advice",
	});

	await screen.findByText("¥500.00");
	expect(screen.getByTestId("advice-reason")).toHaveTextContent("¼ fractional Kelly");
	expect(screen.getByTestId("advice-reason")).toHaveTextContent("截断");
	expect(screen.getByTestId("advice")).toHaveTextContent("真金 ¼Kelly");
});

test("renders zero advice with explicit wording when EV is non-positive", async () => {
	renderNote({
		mode: "live",
		bankroll: 10_000,
		ev: -0.02,
		odds: 2,
		testid: "advice",
	});

	await screen.findByText("¥0.00");
	expect(screen.getByTestId("advice-reason")).toHaveTextContent("建议不投");
});

test("degrades honestly when bankroll failed, EV missing, or advice API is down", async () => {
	// 资金池读取失败：不给数字，给降级说明
	renderNote({ mode: "paper", bankroll: null, ev: 0.05, odds: 2, testid: "no-bank" });
	expect(screen.getByTestId("no-bank-reason")).toHaveTextContent("资金池读取失败");
	expect(screen.getByText("—")).toBeInTheDocument();

	// 缺 EV 数据（如无欧赔共识的场）：无 EV 不伪造建议
	renderNote({ mode: "paper", bankroll: 100, ev: null, odds: 2, testid: "no-ev" });
	expect(screen.getByTestId("no-ev-reason")).toHaveTextContent("缺 EV/赔率数据");

	// 建议端点不可用（旧后端/服务掉线）：诚实占位可重试
	server.use(http.post("*/api/v1/stake-advice", () => HttpResponse.error()));
	renderNote({ mode: "paper", bankroll: 100, ev: 0.05, odds: 2, testid: "down" });
	await waitFor(() => expect(screen.getByTestId("down-reason")).toHaveTextContent("建议服务不可用"));
});

test("shows the caliber note verbatim (parlay whole-bet caliber etc.)", async () => {
	renderNote({
		mode: "paper",
		bankroll: 100,
		ev: 0.05,
		odds: 2,
		note: "串关注额=单关口径：联合 EV/联合赔率整注计算",
		testid: "with-note",
	});

	await screen.findByTestId("with-note");
	expect(screen.getByTestId("with-note")).toHaveTextContent("口径：串关注额=单关口径");
});

test("parlayAdviceInput computes joint odds and joint EV (independence assumed)", () => {
	expect(
		parlayAdviceInput([
			{ ev: 0.1, odds: 2 },
			{ ev: 0.05, odds: 3 },
		]),
	).toEqual({
		ev: 1.1 * 1.05 - 1,
		odds: 6,
	});
	// 任一腿缺 EV → 联合 EV 置 null（无数据不伪造），联合赔率照常
	expect(
		parlayAdviceInput([
			{ ev: null, odds: 2 },
			{ ev: 0.05, odds: 3 },
		]),
	).toEqual({
		ev: null,
		odds: 6,
	});
});

// ---- 票 05 E16：pending 期不冒充 0（区别于 error→null）----

test("bankrollForAdvice 三态：pending=undefined / error=null / 成功缺余额=0", () => {
	expect(bankrollForAdvice({ isPending: true, isError: false, data: undefined })).toBeUndefined();
	expect(bankrollForAdvice({ isPending: false, isError: true, data: undefined })).toBeNull();
	expect(bankrollForAdvice({ isPending: false, isError: false, data: { balance: 123.4 } })).toBe(123.4);
	expect(bankrollForAdvice({ isPending: false, isError: false, data: { balance: null } })).toBe(0);
});

test("bankroll=undefined（读取中）禁用建议不发请求，文案非「未入金」（票 05 E16）", () => {
	const adviceCalls: number[] = [];
	const onRequestStart = ({ request }: { request: { url: string } }) => {
		if (request.url.includes("/api/v1/stake-advice")) {
			adviceCalls.push(1);
		}
	};
	server.events.on("request:start", onRequestStart);
	try {
		renderNote({ mode: "paper", bankroll: undefined, ev: 0.05, odds: 2, testid: "pending-bank" });
		expect(screen.getByTestId("pending-bank-reason")).toHaveTextContent("资金池读取中");
		expect(screen.getByText("—")).toBeInTheDocument();
		expect(adviceCalls).toHaveLength(0); // 冷缓存首访不触发 bankroll=0 假断言请求
	} finally {
		server.events.removeListener("request:start", onRequestStart); // 断言失败不外泄监听
	}
});

test("Ex-H3.2: StakeAdviceNote forwards taxGroup/pHat/sigmaP without hardcoded 0/1 and isolates query cache by taxGroup", async () => {
	const receivedBodies: StakeAdviceInput[] = [];
	server.use(
		http.post("*/api/v1/stake-advice", async ({ request }) => {
			const body = (await request.json()) as StakeAdviceInput;
			receivedBodies.push(body);
			const tg = body.tax_group;
			const inFlight = tg === "2027-01-02" ? 4_500 : 0;
			const capStake = tg === "2027-01-02" ? 1_100 : 2_000;
			return HttpResponse.json({
				stake: capStake,
				tier: "quarter_kelly",
				fraction: capStake / 100_000,
				full_kelly_fraction: 0.0875,
				capped: true,
				tax_free_cap: capStake,
				tax_zone: "tax_free",
				same_group_existing_prize: inFlight,
				shrinkage_factor: 0.9981,
				reason: `真金 ¼ fractional Kelly（经 Baker-McHale 收缩）；已受免税硬帽约束（同计税组在途潜在派彩 ¥${inFlight.toFixed(2)}，免税注额上限 ¥${capStake}）`,
			});
		}),
	);

	const sharedClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={sharedClient}>
			<StakeAdviceNote
				mode="live"
				bankroll={100_000}
				ev={0.35}
				odds={5.0}
				taxGroup="2027-01-02"
				pHat={0.3}
				sigmaP={0.02}
				testid="ex-h3-live-2"
			/>
			<StakeAdviceNote
				mode="live"
				bankroll={100_000}
				ev={0.35}
				odds={5.0}
				taxGroup="2027-01-03"
				pHat={0.3}
				sigmaP={0.02}
				testid="ex-h3-live-3"
			/>
			<StakeAdviceNote
				mode="live"
				bankroll={100_000}
				ev={null}
				odds={5.0}
				taxGroup="2027-01-02"
				pHat={0.3}
				sigmaP={0.02}
				testid="ex-h3-prob-only"
			/>
		</QueryClientProvider>,
	);

	await waitFor(() => expect(screen.getByTestId("ex-h3-live-2")).toHaveTextContent("¥1100.00"));
	await waitFor(() => expect(screen.getByTestId("ex-h3-live-3")).toHaveTextContent("¥2000.00"));
	await waitFor(() => expect(screen.getByTestId("ex-h3-prob-only")).toHaveTextContent("¥1100.00"));
	expect(screen.getByTestId("ex-h3-live-2-reason")).toHaveTextContent("¥4500.00");
	expect(screen.getByTestId("ex-h3-live-2-reason")).toHaveTextContent("¥1100");
	expect(screen.getByTestId("ex-h3-live-3-reason")).toHaveTextContent("¥0.00");

	expect(receivedBodies).toHaveLength(3);
	const firstReq = receivedBodies.find((b) => b.tax_group === "2027-01-02" && b.ev === 0.35);
	expect(firstReq).toBeDefined();
	expect(firstReq?.p_hat).toBe(0.3);
	expect(firstReq?.sigma_p).toBe(0.02);
	expect(firstReq?.same_group_existing_prize).toBeUndefined();
	expect(firstReq?.shrinkage_factor).toBeUndefined();
	const probOnlyReq = receivedBodies.find((b) => b.tax_group === "2027-01-02" && b.ev === undefined);
	expect(probOnlyReq).toBeDefined();
	expect(probOnlyReq?.p_hat).toBe(0.3);
	expect(probOnlyReq?.sigma_p).toBe(0.02);
});

test("Ex-H3.2: useHadBasket threads single-leg taxGroup, pHat, and sigmaP into basketAdvice", () => {
	basketStore.reset();
	const nowMs = Date.parse("2027-01-02T09:00:00Z");
	const valuation = {
		...mockSelection(77, "had", "h", 5.0, null, 0.35),
		p_hat: 0.3,
		sigma_p: 0.02,
		p_lower: 0.27,
		ev_lower: 0.35,
	};
	const fixture: PickableFixture = {
		fixture_id: 77,
		match_code: "周六002",
		business_date: "2027-01-02",
		home_team: "利物浦",
		away_team: "热刺",
		kickoff_utc: "2027-01-02T15:00:00Z",
		valuations: [valuation],
		had_quote: {
			as_of: "2027-01-02T09:00:00Z",
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			eu_books: 5,
		},
	};
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const wrapper = ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={qc}>{children}</QueryClientProvider>
	);
	const { result } = renderHook(() => useHadBasket(nowMs, []), { wrapper });
	act(() => result.current.pick(fixture, "h", 5.0));
	expect(result.current.basketAdvice).toMatchObject({
		ev: 0.35,
		odds: 5.0,
		taxGroup: "2027-01-02",
		pHat: 0.3,
		sigmaP: 0.02,
	});
	basketStore.reset();
});

test("F-3: mounted live StakeAdviceNote refetches and clamps from ¥2000 to <= ¥1100 on invalidateBets", async () => {
	let inFlightPrize = 0;
	let requestCount = 0;
	server.use(
		http.post("*/api/v1/stake-advice", async () => {
			requestCount += 1;
			const capStake = inFlightPrize >= 4_500 ? 1_100 : 2_000;
			return HttpResponse.json({
				stake: capStake,
				tier: "quarter_kelly",
				fraction: capStake / 100_000,
				full_kelly_fraction: 0.0875,
				capped: true,
				tax_free_cap: capStake,
				tax_zone: "tax_free",
				same_group_existing_prize: inFlightPrize,
				shrinkage_factor: 0.9981,
				reason: `同计税组在途潜在派彩 ¥${inFlightPrize.toFixed(2)}，免税注额上限 ¥${capStake}`,
			});
		}),
	);

	const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	render(
		<QueryClientProvider client={queryClient}>
			<StakeAdviceNote
				mode="live"
				bankroll={100_000}
				ev={0.35}
				odds={5.0}
				taxGroup="2027-01-02"
				pHat={0.3}
				sigmaP={0.02}
				testid="live-invalidation-advice"
			/>
		</QueryClientProvider>,
	);

	await waitFor(() => expect(screen.getByTestId("live-invalidation-advice")).toHaveTextContent("¥2000.00"));
	expect(requestCount).toBe(1);

	inFlightPrize = 4_500;
	act(() => {
		invalidateBets(queryClient);
	});

	await waitFor(() => expect(screen.getByTestId("live-invalidation-advice")).toHaveTextContent("¥1100.00"));
	expect(requestCount).toBe(2);
	expect(screen.getByTestId("live-invalidation-advice-reason")).toHaveTextContent("¥4500.00");
});
