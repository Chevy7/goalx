import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { Bet, CompanionLegCandidate, PortfolioKellyResponse } from "../../api/types";
import { SlipCompanionCard, SlipNoticeBanner } from "./slip-companion-card";
import { SlipKellyCard } from "./slip-kelly-card";

const baseKelly: PortfolioKellyResponse = {
	bankroll: 10000,
	total_stake: 200,
	expected_tax: 0,
	expected_after_tax_log_growth: 0.01,
	method: "exact_state_tree",
	allocations: [
		{
			ticket_id: "t1",
			tax_group: "g1",
			correlation_group: "c1",
			joint_odds: 2.5,
			p_conservative: 0.42,
			effective_ev_lower: 0.05,
			baker_mchale_shrink: 0.85,
			tax_free_stake_cap: 4000,
			recommended_stake: 200,
			merged_group_gross_prize: 500,
			dead_zone_blocked: false,
		},
	],
};

test("SlipKellyCard covers idle, empty, pending, error, unfunded, and all method branches", async () => {
	const onReq = vi.fn();
	const onApply = vi.fn();
	const common = {
		kellyRequested: true,
		kellyTicketsCount: 1,
		bankrollPending: false,
		bankrollError: false,
		bankrollBalance: 10000,
		kellyPending: false,
		kellyError: null,
		kellyData: undefined,
		effectiveParlay: true,
		legsCount: 2,
		isFrozen: false,
		onRequestKelly: onReq,
		onApplyKellyStakes: onApply,
	};

	const { rerender } = render(<SlipKellyCard {...common} kellyRequested={false} />);
	expect(screen.getByText(/同场同向 100% 合并扣帽/)).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} kellyTicketsCount={0} />);
	expect(screen.getByText(/请先重新估值/)).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} bankrollPending />);
	expect(screen.getByText("读取资金池…")).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} bankrollError />);
	expect(screen.getByTestId("unified-slip-kelly-error")).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} bankrollBalance={0} />);
	expect(screen.getByTestId("unified-slip-kelly-unfunded")).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} kellyError={{ detail: "求解失败" }} />);
	expect(screen.getByText("求解失败")).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} kellyPending />);
	expect(screen.getByText("求解中…")).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} kellyData={baseKelly} />);
	expect(screen.getByText(/精确赛果状态树/)).toBeInTheDocument();
	expect(screen.getByText(/2串1 @2.50/)).toBeInTheDocument();
	await userEvent.click(screen.getByTestId("unified-slip-kelly-apply"));
	expect(onApply).toHaveBeenCalledTimes(1);

	rerender(<SlipKellyCard {...common} effectiveParlay={false} kellyData={{ ...baseKelly, method: "stratified_mc" }} />);
	expect(screen.getByText(/分层蒙特卡洛/)).toBeInTheDocument();
	expect(screen.getByText(/票 1 @2.50/)).toBeInTheDocument();

	rerender(<SlipKellyCard {...common} kellyData={{ ...baseKelly, method: "exact_joint" }} />);
	expect(screen.getByText(/精确联合分布/)).toBeInTheDocument();

	rerender(
		<SlipKellyCard {...common} kellyData={{ ...baseKelly, method: "exact_top10_plus_individual", allocations: [] }} />,
	);
	expect(screen.getByText(/前10联合\+逐组封顶/)).toBeInTheDocument();
});

test("SlipCompanionCard and SlipNoticeBanner cover pending, empty, shifts-tax, and action branches", async () => {
	const onAdd = vi.fn();
	const { rerender } = render(
		<SlipCompanionCard isPending candidates={[]} emptyReason={null} isFrozen={false} onAddCandidate={onAdd} />,
	);
	expect(screen.getByText(/筛选低抽水伴侣腿/)).toBeInTheDocument();

	rerender(
		<SlipCompanionCard
			isPending={false}
			candidates={[]}
			emptyReason="no_positive_companion_leg"
			isFrozen={false}
			onAddCandidate={onAdd}
		/>,
	);
	expect(screen.getByText(/双正边/)).toBeInTheDocument();

	rerender(
		<SlipCompanionCard
			isPending={false}
			candidates={[]}
			emptyReason="custom_empty"
			isFrozen={false}
			onAddCandidate={onAdd}
		/>,
	);
	expect(screen.getByText("custom_empty")).toBeInTheDocument();

	const cand = {
		fixture_id: 7,
		match_code: "周日007",
		home_team: "阿森纳",
		away_team: "切尔西",
		market_code: "had",
		selection_code: "h",
		goal_line: null,
		odds: 2.1,
		leg_friction: 0.04,
		joint_after_tax_ev_lower: 0.03,
		shifts_tax_group: true,
	} as CompanionLegCandidate;
	rerender(
		<SlipCompanionCard
			isPending={false}
			candidates={[cand]}
			emptyReason={null}
			isFrozen={false}
			onAddCandidate={onAdd}
		/>,
	);
	expect(screen.getByTestId("companion-shifts-tax-7")).toBeInTheDocument();
	await userEvent.click(screen.getByTestId("companion-add-7"));
	expect(onAdd).toHaveBeenCalledTimes(1);

	const onRefresh = vi.fn();
	const onRestore = vi.fn();
	const onRekey = vi.fn();
	const onOpen = vi.fn();
	const onCopy = vi.fn();
	const fakeBet = { id: 99, mode: "live", stake: 20, status: "suggested" } as Bet;
	render(
		<SlipNoticeBanner
			notice="提示"
			pendingPriceQuotes={[
				{ fixture_id: 1, selection_code: "h", server_odds: 2.2, snapshot_id: 1, observed_at: "2027-01-01T00:00:00Z" },
			]}
			hasPendingConflict
			lastCreatedBets={[fakeBet]}
			copyFeedback="已复制"
			isFrozen={false}
			onRefreshNewPrice={onRefresh}
			onRestoreConflict={onRestore}
			onRekeyConflict={onRekey}
			onOpenShop={onOpen}
			onCopyCommand={onCopy}
		/>,
	);
	await userEvent.click(screen.getByTestId("unified-slip-retry-new-price"));
	await userEvent.click(screen.getByTestId("unified-slip-restore-conflict"));
	await userEvent.click(screen.getByTestId("unified-slip-rekey-conflict"));
	expect(onRefresh).toHaveBeenCalledTimes(1);
	expect(onRestore).toHaveBeenCalledTimes(1);
	expect(onRekey).toHaveBeenCalledTimes(1);
});
