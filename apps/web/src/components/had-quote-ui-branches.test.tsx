import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, expect, test, vi } from "vitest";
import type { TodayFixture } from "../api/types";
import { SlipFormChooser, useHadBasket } from "../features/betting/had-basket";
import { basketActions } from "../lib/basket-store";
import {
	EligibilityBadge,
	EligibleCard,
	euObservedAt,
	evClass,
	evText,
	isPickable,
	isTradableCrossLine,
	kickoffInfo,
	minutesAgo,
	oddsText,
	todayProbabilitySnapshot,
} from "./had-quote-ui";

function makeFixture(id: number, overrides: Partial<TodayFixture> = {}): TodayFixture {
	return {
		fixture_id: id,
		match_code: `周日00${id}`,
		business_date: "2027-01-01",
		competition: "E0",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		home_team: `主队${id}`,
		away_team: `客队${id}`,
		kickoff_utc: "2027-01-01T18:00:00Z",
		is_single: true,
		joined: true,
		jc_odds: { h: 2.1, d: 3.2, a: 3.4 },
		eu_prob: { h: 0.48, d: 0.28, a: 0.24 },
		books: 6,
		flags: [],
		lineup_confirmed: false,
		adverse_selection_trap: false,
		had_quote: {
			as_of: "2027-01-01T12:00:00Z",
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: true,
			eu_age_seconds: 120,
			eu_books: 6,
		},
		...overrides,
	};
}

const nowMs = Date.parse("2027-01-01T12:00:00Z");

beforeEach(() => {
	basketActions.clearUnifiedLegs();
});

test("had-quote-ui pure helpers cover all boundary branches", () => {
	expect(euObservedAt(null)).toBeNull();
	expect(euObservedAt({ as_of: "bad-date", status: "valid", reasons: [], eu_age_seconds: 60, eu_books: 4 })).toBeNull();
	expect(
		euObservedAt({ as_of: "2027-01-01T12:00:00Z", status: "valid", reasons: [], eu_age_seconds: 60, eu_books: 4 }),
	).toBe("2027-01-01T11:59:00.000Z");

	expect(oddsText(null)).toBe("—");
	expect(oddsText(2.1)).toBe("2.10");
	expect(evClass(0.05)).toBe("text-profit");
	expect(evClass(-0.05)).toBe("text-loss");
	expect(evClass(0)).toBe("text-muted-foreground");
	expect(evText(0.05)).toBe("+5.0%");
	expect(evText(-0.02)).toBe("-2.0%");

	expect(kickoffInfo("not-a-date", nowMs).text).toBe("—");
	expect(kickoffInfo("2027-01-01T11:00:00Z", nowMs)).toEqual({ passed: true, text: "已开赛", urgent: false });
	expect(kickoffInfo("2027-01-01T13:00:00Z", nowMs).urgent).toBe(true);
	expect(kickoffInfo("2027-01-01T18:00:00Z", nowMs).urgent).toBe(false);

	expect(minutesAgo(null, nowMs)).toBeNull();
	expect(minutesAgo("bad", nowMs)).toBeNull();
	expect(minutesAgo("2027-01-01T11:30:00Z", nowMs)).toBe(30);

	expect(isPickable(makeFixture(1, { match_code: null }), nowMs)).toBe(false);
	expect(isPickable(makeFixture(1, { adverse_selection_trap: true }), nowMs)).toBe(false);
	expect(
		isPickable(
			makeFixture(1, {
				had_quote: { as_of: "2027-01-01T12:00:00Z", status: "rejected", reasons: [], eu_books: 0 },
			}),
			nowMs,
		),
	).toBe(false);
	expect(isPickable(makeFixture(1), nowMs)).toBe(true);

	expect(isTradableCrossLine(makeFixture(1), nowMs)).toBe(false);
	expect(
		isTradableCrossLine(
			makeFixture(1, {
				hhad_cross_line: {
					goal_line: -1,
					jc_odds: { h: 2.0, d: 3.3, a: 3.5 },
					cross_line_window: true,
					best_selection: "invalid",
				},
			}),
			nowMs,
		),
	).toBe(false);
	expect(
		isTradableCrossLine(
			makeFixture(1, {
				hhad_cross_line: {
					goal_line: -1,
					jc_odds: { h: 2.0, d: 3.3, a: 3.5 },
					cross_line_window: true,
					best_selection: "h",
				},
			}),
			nowMs,
		),
	).toBe(false);

	expect(todayProbabilitySnapshot(makeFixture(1, { eu_prob: null }), "h")).toBeNull();
	expect(todayProbabilitySnapshot(makeFixture(1), "h")?.value).toBe(0.48);
});

test("useHadBasket covers pick, replace, non-single warning, max legs, remove, and SlipFormChooser", async () => {
	const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	const wrapper = ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={qc}>{children}</QueryClientProvider>
	);
	const f1 = makeFixture(1, {
		had_quote: {
			as_of: "2027-01-01T12:00:00Z",
			status: "valid",
			reasons: [],
			sale_state: "on_sale",
			single_eligible: false,
			eu_books: 6,
		},
	});
	const f2 = makeFixture(2);
	const f3 = makeFixture(3);

	const { result } = renderHook(() => useHadBasket(nowMs, [f1, f2, f3]), { wrapper });
	act(() => result.current.pick(f1, "h", 2.1));
	expect(result.current.message).toMatch(/非单固/);
	act(() => result.current.pick(f1, "a", 3.4));
	expect(result.current.message).toMatch(/同场只能选一腿/);
	act(() => result.current.pick(f2, "h", 2.0));
	expect(result.current.legs).toHaveLength(2);
	act(() => result.current.pick(f3, "h", 2.0));
	expect(result.current.message).toMatch(/上限/);
	act(() => result.current.chooseSlipForm("parlay"));
	expect(result.current.slipForm).toBe("parlay");
	act(() => result.current.chooseSlipForm("singles"));
	expect(result.current.basketAdvice?.note).toMatch(/单关注额口径/);
	act(() => result.current.removeLeg(1));
	expect(result.current.legs).toHaveLength(1);
	act(() => result.current.pick(f2, "h", 2.0));
	expect(result.current.legs).toHaveLength(0);

	const onChoose = vi.fn();
	render(
		<SlipFormChooser
			form="singles"
			onChoose={onChoose}
			singlesPlan={null}
			parlayPlan={null}
			testidPrefix="slip-test"
			missingEvNote
		/>,
	);
	await userEvent.click(screen.getByTestId("slip-test-form-parlay"));
	expect(onChoose).toHaveBeenCalledWith("parlay");
});

test("EligibilityBadge and EligibleCard cover valid, rejected, unknown, stale_line, and flags branches", () => {
	const { rerender, unmount } = render(<EligibilityBadge quote={null} />);
	expect(screen.getByText("无判定")).toBeInTheDocument();
	rerender(
		<EligibilityBadge
			quote={{
				as_of: "2027-01-01T12:00:00Z",
				status: "valid",
				reasons: [],
				single_eligible: true,
				eu_books: 6,
			}}
		/>,
	);
	expect(screen.getByTestId("had-quote-valid")).toBeInTheDocument();
	rerender(
		<EligibilityBadge
			quote={{
				as_of: "2027-01-01T12:00:00Z",
				status: "rejected",
				reasons: ["sale_stopped"],
				eu_books: 0,
			}}
		/>,
	);
	expect(screen.getByText("已停售")).toBeInTheDocument();
	rerender(
		<EligibilityBadge
			quote={{
				as_of: "2027-01-01T12:00:00Z",
				status: "rejected",
				reasons: ["stale_source"],
				sale_state: "on_sale",
				jc_age_seconds: 2400,
				jc_observed_age_seconds: 49,
				eu_books: 0,
			}}
		/>,
	);
	expect(screen.getByTestId("had-quote-rejected")).toHaveTextContent("在售横盘");
	expect(screen.getByTestId("had-quote-rejected")).toHaveTextContent("未调盘 >5m · 已确认");
	expect(screen.queryByText("报价过期")).not.toBeInTheDocument();
	rerender(
		<EligibilityBadge
			quote={{
				as_of: "2027-01-01T12:00:00Z",
				status: "rejected",
				reasons: ["stale_source"],
				sale_state: "on_sale",
				jc_age_seconds: 2400,
				jc_observed_age_seconds: 361,
				eu_books: 0,
			}}
		/>,
	);
	expect(screen.getByTestId("had-quote-rejected")).toHaveTextContent("拒绝");
	expect(screen.getByText("报价过期")).toBeInTheDocument();
	rerender(
		<EligibilityBadge
			quote={{
				as_of: "2027-01-01T12:00:00Z",
				status: "unknown",
				reasons: ["custom_unknown"],
				eu_books: 0,
			}}
		/>,
	);
	expect(screen.getByTestId("had-quote-unknown")).toBeInTheDocument();
	unmount();

	const fx = makeFixture(42, {
		adverse_selection_trap: true,
		ev: { h: 0.04, d: -0.02, a: null },
		flags: ["low_confidence", "few_books", "price_band_2_0_2_6", "ev_deviation"],
		stale_line: {
			as_of: "2027-01-01T12:00:00Z",
			jc_last_move: "2027-01-01T08:00:00Z",
			minutes_since_move: 245,
			drift: 0.02,
			drift_selection: "h",
			sharp_ref: "pinnacle",
		},
	});
	const { rerender: rc } = render(
		<EligibleCard fixture={fx} now={nowMs} legs={[]} onPick={() => undefined} dayNote="明天" />,
	);
	expect(screen.getByText("明天")).toBeInTheDocument();
	expect(screen.getByText("逆向保护拒单")).toBeInTheDocument();
	expect(screen.getByTestId("stale-line-42")).toBeInTheDocument();
	expect(screen.getByTestId("flag-price_band_2_0_2_6")).toBeInTheDocument();
	expect(screen.queryByTestId("flag-few_books")).not.toBeInTheDocument();

	rc(
		<EligibleCard
			fixture={makeFixture(43, {
				ev: null,
				stale_line: {
					as_of: "2027-01-01T12:00:00Z",
					jc_last_move: "2026-12-29T12:00:00Z",
					minutes_since_move: 4320,
					drift: 0.0001,
					drift_selection: "d",
					sharp_ref: "consensus",
				},
			})}
			now={nowMs}
			legs={[]}
			onPick={() => undefined}
		/>,
	);
	expect(screen.getByTestId("stale-line-43")).toHaveTextContent("3 天");
	expect(screen.getByTestId("stale-line-43")).toHaveTextContent("0.0%");

	rc(
		<EligibleCard
			fixture={makeFixture(44, {
				ev: null,
				stale_line: {
					as_of: "2027-01-01T12:00:00Z",
					jc_last_move: "2027-01-01T11:30:00Z",
					minutes_since_move: 30,
					drift: null,
					drift_selection: null,
				},
			})}
			now={nowMs}
			legs={[]}
			onPick={() => undefined}
		/>,
	);
	expect(screen.getByTestId("stale-line-44")).toHaveTextContent("30 分钟");
});
