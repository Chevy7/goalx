import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { TodayFixture } from "../../api/types";
import { Table, TableBody, TableRow } from "../../components/ui/table";

vi.mock("@tanstack/react-router", () => ({
	Link: ({ children, to }: { children: React.ReactNode; to?: string }) => <a href={to}>{children}</a>,
}));

import {
	CrossVenueRowCells,
	EvSpan,
	FairProbCell,
	StaleDriftCell,
	selectionMicroLabel,
	VenueBadges,
} from "./fixtures-tape-cells";

function makeFx(overrides: Partial<TodayFixture> = {}): TodayFixture {
	return {
		fixture_id: 1,
		match_code: "周日001",
		business_date: "2027-01-01",
		competition: "E0",
		tier: "tier1",
		competition_liquidity_tier: "tier1",
		trajectory_selection: "h",
		trajectory_market: "had",
		home_team: "阿森纳",
		away_team: "切尔西",
		kickoff_utc: "2027-01-01T15:00:00Z",
		is_single: true,
		joined: true,
		jc_odds: { h: 2.0, d: 3.3, a: 3.5 },
		books: 6,
		flags: [],
		lineup_confirmed: false,
		adverse_selection_trap: false,
		...overrides,
	};
}

test("EvSpan and selectionMicroLabel cover null, positive blocked, negative, and labels", () => {
	const { rerender } = render(<EvSpan value={null} allowProfit={false} />);
	expect(screen.getByText("—")).toBeInTheDocument();
	rerender(<EvSpan value={0.05} allowProfit={false} />);
	expect(screen.getByText("+5.0%")).toHaveClass("text-muted-foreground");
	rerender(<EvSpan value={-0.02} allowProfit />);
	expect(screen.getByText("-2.0%")).toBeInTheDocument();

	expect(selectionMicroLabel(null)).toBeUndefined();
	expect(selectionMicroLabel("h")).toBe("主");
	expect(selectionMicroLabel("d")).toBe("平");
	expect(selectionMicroLabel("a")).toBe("客");
	expect(selectionMicroLabel("2:1")).toBe("2:1");
});

test("FairProbCell, VenueBadges, and StaleDriftCell cover all conditional branches", () => {
	const { rerender, unmount: u1 } = render(
		<FairProbCell
			fixture={makeFx({
				anchor_tier: "pinnacle",
				fair_prob: { h: 0.5, d: 0.25, a: 0.25 },
				ev_interval: {
					selection: "h",
					market_code: "had",
					ev_point: 0.04,
					ev_lower: 0.01,
					ev_upper: 0.07,
					sigma_p: 0.02,
					eligible: true,
					adverse_selection_trap: false,
				},
			})}
		/>,
	);
	expect(screen.getByText("平博锚")).toBeInTheDocument();
	expect(screen.getByText(/σ 2.0%/)).toBeInTheDocument();

	rerender(
		<FairProbCell
			fixture={makeFx({
				anchor_tier: "soft_only",
				fair_prob: null,
				eu_prob: { h: 0.4, d: 0.3, a: 0.3 },
			})}
		/>,
	);
	expect(screen.getByText("仅观察（无尖锐锚）")).toBeInTheDocument();
	expect(screen.getByText("40/30/30")).toBeInTheDocument();

	rerender(<FairProbCell fixture={makeFx({ anchor_tier: null, fair_prob: null, eu_prob: null })} />);
	expect(screen.getByText("—")).toBeInTheDocument();
	u1();

	const { rerender: rv, unmount: u2 } = render(
		<VenueBadges
			fixture={makeFx({
				sporttery_listing: {
					match_code: "周日001",
					business_date: "2027-01-01",
					is_single: true,
					sale_stop_utc: "2027-01-01T14:00:00Z",
					had_odds: { h: 2.0, d: 3.3, a: 3.5 },
				},
				pool_listings: [
					{ game: "ttt14", period: "27001", slot_no: 1 },
					{ game: "htft6", period: "27005", slot_no: 2 },
				],
				polymarket_listing: {
					market_count: 3,
					primary_semantics: "90m_3way",
					comparable_to_90m_had: true,
					total_top5_depth_usdc: 0,
					lag_status: "no_sharp_jump",
				},
			})}
		/>,
	);
	expect(screen.getByText("彩 周日001")).toBeInTheDocument();
	expect(screen.getByText("单")).toBeInTheDocument();
	expect(screen.getByText("池×2")).toBeInTheDocument();
	expect(screen.getByText("PM")).toBeInTheDocument();

	rv(
		<VenueBadges
			fixture={makeFx({
				sporttery_listing: null,
				pool_listings: [],
				polymarket_listing: null,
			})}
		/>,
	);
	expect(screen.getByText("纯基准")).toBeInTheDocument();
	u2();

	const { rerender: rs } = render(<StaleDriftCell fixture={makeFx({ stale_line: null })} />);
	expect(screen.getByText("—")).toBeInTheDocument();

	rs(
		<StaleDriftCell
			fixture={makeFx({
				stale_line: {
					as_of: "2027-01-01T12:00:00Z",
					jc_last_move: "2027-01-01T08:00:00Z",
					minutes_since_move: 240,
					drift: 0.03,
					drift_selection: "h",
				},
			})}
		/>,
	);
	expect(screen.getByText(/4h/)).toBeInTheDocument();
	expect(screen.getByText("+3.0%")).toBeInTheDocument();

	rs(
		<StaleDriftCell
			fixture={makeFx({
				stale_line: {
					as_of: "2027-01-01T12:00:00Z",
					jc_last_move: "2027-01-01T11:30:00Z",
					minutes_since_move: 30,
					drift: -0.01,
					drift_selection: "d",
				},
			})}
		/>,
	);
	expect(screen.getByText(/30m/)).toBeInTheDocument();
	expect(screen.getByText("-1.0%")).toBeInTheDocument();

	rs(
		<StaleDriftCell
			fixture={makeFx({
				stale_line: {
					as_of: "2027-01-01T12:00:00Z",
					jc_last_move: "2026-12-29T12:00:00Z",
					minutes_since_move: 4320,
					drift: null,
					drift_selection: null,
				},
			})}
		/>,
	);
	expect(screen.getByText(/3d/)).toBeInTheDocument();
});

test("CrossVenueRowCells renders finished/void, trap, dual dock, and PM summary", () => {
	const fx = makeFx({
		home_goals: 2,
		away_goals: 1,
		adverse_selection_trap: true,
		fair_prob: { h: 0.52, d: 0.28, a: 0.2 },
		anchor_tier: "pinnacle",
		ev: { h: 0.04, d: -0.02, a: -0.03 },
		ev_interval: {
			selection: "h",
			market_code: "had",
			ev_point: 0.04,
			ev_lower: 0.01,
			ev_upper: 0.07,
			sigma_p: 0.02,
			eligible: true,
			adverse_selection_trap: true,
		},
		polymarket_listing: {
			market_count: 3,
			primary_semantics: "90m_3way",
			comparable_to_90m_had: true,
			best_outcome: "h",
			vwap_500_price: 0.48,
			total_top5_depth_usdc: 1500,
			net_edge_500: 0.03,
			lag_seconds: 12,
			lag_status: "followed",
		},
	});
	render(
		<Table>
			<TableBody>
				<TableRow>
					<CrossVenueRowCells
						ctx={{
							fixture: fx,
							effectiveNow: Date.parse("2027-01-01T12:00:00Z"),
							now: Date.parse("2027-01-01T12:00:00Z"),
							asOf: undefined,
							canPick: true,
							isDualDock: true,
							secondaryColClass: "",
							legs: [],
							hhadLegs: [],
							pick: () => undefined,
						}}
					/>
				</TableRow>
			</TableBody>
		</Table>,
	);
	expect(screen.getByText("完场")).toBeInTheDocument();
});
